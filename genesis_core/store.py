"""Versioned job records in the workspace SQLite database."""

from contextlib import closing, contextmanager
import errno
import fcntl
import json
import os
import re
import sqlite3
import stat
import time

from .paths import directory, file_digest, regular_file, relative_path


SCHEMA = 1
TEXT_FIELDS = ("goal", "last", "blocker", "next", "reference")
_CARD_FIELDS = {"schema", "id", "revision", "evidence", *TEXT_FIELDS}
_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,63}")
_DIGEST = re.compile(r"[0-9a-f]{64}")
_APPLICATION_ID = 0x47454E31
_TABLE_SQL = (
    "CREATE TABLE jobs (id TEXT PRIMARY KEY, revision INTEGER NOT NULL, "
    "card TEXT NOT NULL) WITHOUT ROWID"
)
_MAX_REVISION = (1 << 63) - 1
_LOCK_TIMEOUT = 5


def _unique_keys(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"Duplicate field: {key}")
        result[key] = value
    return result


def _invalid_constant(value):
    raise ValueError(f"Invalid JSON value: {value}")


def read_json(value):
    return json.loads(value, object_pairs_hook=_unique_keys, parse_constant=_invalid_constant)


def write_json(value):
    return json.dumps(value, ensure_ascii=False, allow_nan=False, sort_keys=True, separators=(",", ":"))


def job_id(value):
    if not isinstance(value, str) or not _ID.fullmatch(value):
        raise ValueError("Invalid job ID")
    return value


def _text(value):
    if not isinstance(value, str):
        raise ValueError("Job fields must be text")
    value.encode("utf-8")
    return value


def validate_files(entries):
    if not isinstance(entries, list):
        raise ValueError("File entries must be a list")
    seen = set()
    for entry in entries:
        if not isinstance(entry, dict) or set(entry) != {"path", "sha256"}:
            raise ValueError("Invalid file fields")
        path = entry["path"]
        relative_path(path)
        if path in seen:
            raise ValueError(f"Duplicate file path: {path}")
        seen.add(path)
        if not isinstance(entry["sha256"], str) or not _DIGEST.fullmatch(entry["sha256"]):
            raise ValueError(f"Invalid SHA-256 value for {path}")
    return entries


def validate_card(card):
    if not isinstance(card, dict):
        raise ValueError("Invalid job record")
    if type(card.get("schema")) is not int or card["schema"] != SCHEMA:
        raise ValueError("Unsupported job schema version")
    if set(card) != _CARD_FIELDS:
        raise ValueError("Invalid job fields")
    job_id(card["id"])
    if type(card["revision"]) is not int or not 1 <= card["revision"] <= _MAX_REVISION:
        raise ValueError("Invalid job revision")
    for field in TEXT_FIELDS:
        _text(card[field])
    validate_files(card["evidence"])
    return card


def _record(row):
    identifier, revision, payload = row
    card = validate_card(read_json(payload))
    if identifier != card["id"] or revision != card["revision"]:
        raise ValueError("Job record does not match its stored ID or revision")
    return card


@contextmanager
def _writer_lock(root):
    # The same workspace descriptor also serializes provisioning and import cleanup.
    with directory(root) as workspace:
        deadline = time.monotonic() + _LOCK_TIMEOUT
        while True:
            try:
                fcntl.flock(workspace, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                if time.monotonic() >= deadline:
                    raise ValueError("Workspace writer is busy") from None
                time.sleep(0.05)
        yield


class Store:
    def __init__(self, root):
        self.root = root
        self.folder = root / ".genesis"
        self.database = self.folder / "state.db"

    def _database_exists(self):
        try:
            folder = self.folder.lstat()
        except FileNotFoundError:
            return False
        if not stat.S_ISDIR(folder.st_mode):
            raise ValueError("The private state path must be a directory without symlinks")
        names = set()
        for name in ("state.db", "state.db-journal", "state.db-wal", "state.db-shm"):
            try:
                details = (self.folder / name).lstat()
            except FileNotFoundError:
                continue
            if not stat.S_ISREG(details.st_mode) or details.st_nlink != 1:
                raise ValueError("Private state files must be ordinary files without links")
            names.add(name)
        if "state.db" not in names:
            if names:
                raise ValueError("State database is missing while auxiliary files remain")
            return False
        if names.intersection({"state.db-wal", "state.db-shm"}):
            raise ValueError("State database must use the SQLite rollback journal")
        with regular_file(self.folder, ("state.db",)) as source:
            header = source.read(20)
        if header.startswith(b"SQLite format 3\x00") and 2 in header[18:20]:
            raise ValueError("State database must use the SQLite rollback journal")
        return True

    def _connect(self, mode):
        return sqlite3.connect(
            self.database.as_uri() + "?mode=" + mode,
            uri=True,
            timeout=_LOCK_TIMEOUT,
            isolation_level=None,
        )

    @staticmethod
    def _schema(connection, initialize=False):
        version = connection.execute("PRAGMA user_version").fetchone()[0]
        application = connection.execute("PRAGMA application_id").fetchone()[0]
        definitions = connection.execute("SELECT type, name, sql FROM sqlite_schema").fetchall()
        if initialize and version == application == 0 and not definitions:
            connection.execute(_TABLE_SQL)
            connection.execute(f"PRAGMA application_id = {_APPLICATION_ID}")
            connection.execute(f"PRAGMA user_version = {SCHEMA}")
            return
        if version != SCHEMA:
            raise ValueError("Unsupported state database schema version")
        if application != _APPLICATION_ID or definitions != [("table", "jobs", _TABLE_SQL)]:
            raise ValueError("Invalid state database schema")

    @contextmanager
    def transaction(self, on_rollback=None, *, on_commit=None):
        with _writer_lock(self.root):
            existed = self._database_exists()
            created_folder = False
            created_database = False
            try:
                if not existed:
                    try:
                        self.folder.mkdir(mode=0o700)
                        created_folder = True
                    except FileExistsError:
                        pass
                    fd = os.open(self.database, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
                    created_database = True
                    os.close(fd)
                with closing(self._connect("rw")) as connection:
                    connection.execute("PRAGMA trusted_schema = OFF")
                    connection.execute("BEGIN IMMEDIATE")
                    # A killed first writer can leave a zero-byte database behind.
                    initialize = self.database.stat().st_size == 0
                    self._schema(connection, initialize)
                    yield connection
                    connection.commit()
            except BaseException:
                try:
                    if on_rollback is not None:
                        on_rollback()
                finally:
                    if created_database:
                        self.database.unlink(missing_ok=True)
                    if created_folder:
                        try:
                            self.folder.rmdir()
                        except OSError as error:
                            if error.errno != errno.ENOTEMPTY:
                                raise
                raise
            # Keep cleanup serialized, but never roll back a committed operation.
            if on_commit is not None:
                on_commit()

    def _read_rows(self, identifier, mode="ro"):
        with closing(self._connect(mode)) as connection:
            connection.execute("PRAGMA trusted_schema = OFF")
            connection.execute("PRAGMA query_only = ON")
            connection.execute("BEGIN")
            self._schema(connection)
            columns = "SELECT id, revision, card FROM jobs"
            if identifier is None:
                return connection.execute(columns + " ORDER BY id").fetchall()
            return connection.execute(columns + " WHERE id = ?", (identifier,)).fetchall()

    def _cards(self, identifier):
        if identifier is not None:
            job_id(identifier)
        if not self._database_exists():
            rows = []
        else:
            try:
                rows = self._read_rows(identifier)
            except sqlite3.OperationalError as error:
                if error.sqlite_errorcode != sqlite3.SQLITE_READONLY_ROLLBACK:
                    raise
                # SQLite must roll back an interrupted writer before it can read the old card.
                # The connection remains query-only at the application level.
                with _writer_lock(self.root):
                    if not self._database_exists():
                        raise ValueError("State database disappeared during recovery") from error
                    rows = self._read_rows(identifier, "rw")
        return [_record(row) for row in rows]

    def cards(self, identifier=None):
        rows = self._cards(identifier)
        if identifier is not None and not rows:
            raise ValueError(f"Job not found: {identifier}")
        return rows

    @staticmethod
    def insert(connection, card):
        validate_card(card)
        try:
            connection.execute(
                "INSERT INTO jobs (id, revision, card) VALUES (?, ?, ?)",
                (card["id"], card["revision"], write_json(card)),
            )
        except sqlite3.IntegrityError:
            raise ValueError(f"Job already exists: {card['id']}") from None

    def start(self, identifier, goal, reference="", next_step=""):
        card = {
            "schema": SCHEMA,
            "id": job_id(identifier),
            "revision": 1,
            "goal": _text(goal),
            "last": "",
            "blocker": "",
            "next": _text(next_step),
            "reference": _text(reference),
            "evidence": [],
        }
        with self.transaction() as connection:
            self.insert(connection, card)
        return card

    def checkpoint(self, identifier, expect, fields, paths=None, *, expected_card=None, verify=None):
        job_id(identifier)
        if type(expect) is not int or not 1 <= expect < _MAX_REVISION:
            raise ValueError("Invalid expected revision")
        if set(fields) - (set(TEXT_FIELDS) - {"goal"}):
            raise ValueError("Unknown checkpoint fields")
        for value in fields.values():
            _text(value)
        entries = None
        if paths is not None:
            if len(set(paths)) != len(paths):
                raise ValueError("Duplicate evidence path")
            entries = [{"path": path, "sha256": file_digest(self.root, path)} for path in paths]
        if not self._database_exists():
            raise ValueError(f"Job not found: {identifier}")
        with self.transaction() as connection:
            row = connection.execute(
                "SELECT id, revision, card FROM jobs WHERE id = ?", (identifier,)
            ).fetchone()
            if row is None:
                raise ValueError(f"Job not found: {identifier}")
            card = _record(row)
            if card["revision"] != expect:
                raise ValueError(f"Stale revision: expected {expect}, current {card['revision']}")
            if expected_card is not None and card != expected_card:
                raise ValueError("Job changed at the expected revision")
            card.update(fields)
            if entries is not None:
                card["evidence"] = entries
            card["revision"] += 1
            update = connection.execute(
                "UPDATE jobs SET revision = ?, card = ? WHERE id = ? AND revision = ?",
                (card["revision"], write_json(card), identifier, expect),
            )
            if update.rowcount != 1:
                raise ValueError("Stale revision")
            if verify is not None:
                # A failed host check rolls back the update before commit.
                verify(card)
        return card

    def present(self, card):
        evidence = []
        for entry in card["evidence"]:
            try:
                current = file_digest(self.root, entry["path"])
            except FileNotFoundError:
                state = "missing"
            except (OSError, ValueError):
                state = "changed"
            else:
                state = "current" if current == entry["sha256"] else "changed"
            evidence.append({**entry, "state": state})
        return {**card, "evidence": evidence, "authority": "none"}
