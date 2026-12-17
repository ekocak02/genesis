"""Export and import explicit, checksummed file selections."""

from contextlib import contextmanager
import errno
import hashlib
import hmac
import os
from pathlib import Path
import re
import secrets
import stat
import shutil
import tempfile

from .paths import digest, directory, regular_file, relative_path, transfer_path
from .store import SCHEMA, read_json, validate_card, validate_files, write_json


def _selection(entries):
    selected = {relative_path(entry["path"]): entry["sha256"] for entry in entries}
    parents = {path[:index] for path in selected for index in range(1, len(path))}
    if parents.intersection(selected):
        raise ValueError("A selected file is also a parent directory")
    return selected, parents


def _fingerprint(manifest):
    return hashlib.sha256(write_json(manifest).encode("utf-8")).hexdigest()


def _same_entry(parent, name, original):
    try:
        details = os.stat(name, dir_fd=parent, follow_symlinks=False)
    except FileNotFoundError:
        return False
    return os.path.samestat(details, original)


def _new_file(parent, name):
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW
    return os.fdopen(os.open(name, flags, 0o600, dir_fd=parent), "wb")


@contextmanager
def _new_package(destination):
    root, parts = transfer_path(destination)
    with directory(root, parts[:-1]) as parent:
        name = parts[-1]
        os.mkdir(name, mode=0o700, dir_fd=parent)
        created = os.stat(name, dir_fd=parent, follow_symlinks=False)
        try:
            with directory(parent, (name,)) as package:
                yield package
        except BaseException:
            if _same_entry(parent, name, created):
                shutil.rmtree(name, dir_fd=parent)
            raise


def export_job(store, identifier, destination, paths):
    card, = store.cards(identifier)
    parts = [relative_path(path) for path in paths]
    if len(set(parts)) != len(parts):
        raise ValueError("Duplicate export file")
    evidence = {entry["path"]: entry["sha256"] for entry in card["evidence"]}
    files = []
    with _new_package(destination) as package, directory(store.root) as source:
        os.mkdir("files", mode=0o700, dir_fd=package)
        with directory(package, ("files",)) as files_root:
            created_directories = []
            for path, components in zip(paths, parts):
                with regular_file(source, components) as original:
                    with directory(files_root, components[:-1], create=created_directories) as parent:
                        with _new_file(parent, components[-1]) as output:
                            sha256 = digest(original, output)
                if path in evidence and evidence[path] != sha256:
                    raise ValueError(f"Selected evidence changed: {path}")
                files.append({"path": path, "sha256": sha256})
        manifest = {"schema": SCHEMA, "job": card, "files": files}
        manifest["sha256"] = _fingerprint(manifest)
        with _new_file(package, "manifest.json") as output:
            output.write((write_json(manifest) + "\n").encode("utf-8"))
    return card


def _load_manifest(package):
    if set(os.listdir(package)) != {"manifest.json", "files"}:
        raise ValueError("Invalid package contents")
    with regular_file(package, ("manifest.json",)) as source:
        manifest = read_json(source.read().decode("utf-8"))
    if not isinstance(manifest, dict) or type(manifest.get("schema")) is not int or manifest["schema"] != SCHEMA:
        raise ValueError("Unsupported package schema version")
    if set(manifest) != {"schema", "job", "files", "sha256"}:
        raise ValueError("Invalid package fields")
    card = validate_card(manifest["job"])
    selected, parents = _selection(validate_files(manifest["files"]))
    given = manifest.pop("sha256")
    if not isinstance(given, str) or not hmac.compare_digest(given.encode("utf-8"), _fingerprint(manifest).encode()):
        raise ValueError("Manifest checksum has changed")
    evidence = {relative_path(entry["path"]): entry["sha256"] for entry in card["evidence"]}
    for path, expected in selected.items():
        if path in evidence and evidence[path] != expected:
            raise ValueError(f"Selected evidence does not match the job: {'/'.join(path)}")
    return card, selected, parents


def _check_tree(files, selected, parents):
    allowed = {path: set() for path in parents}
    allowed[()] = set()
    for path in parents.union(selected):
        allowed[path[:-1]].add(path[-1])
    for path, names in allowed.items():
        with directory(files, path) as location:
            if set(os.listdir(location)) != names:
                raise ValueError("Missing or unexpected files in package")


def _preflight(root, selected):
    for path in selected:
        try:
            with directory(root, path[:-1]) as parent:
                os.stat(path[-1], dir_fd=parent, follow_symlinks=False)
        except FileNotFoundError:
            continue
        raise ValueError(f"Import destination already exists: {'/'.join(path)}")


def _identity(details):
    return [details.st_dev, details.st_ino, details.st_mtime_ns, details.st_mode]


class _ImportJournal:
    """One trusted workspace record per unfinished job. Entries follow manifest order."""

    def __init__(self, store, card, selected):
        self.folder = store.folder
        self.name = "import-" + card["id"] + ".json"
        files = [{"path": "/".join(path), "sha256": value} for path, value in selected.items()]
        self.manifest = _fingerprint({"schema": SCHEMA, "job": card, "files": files})
        self.store = store
        self.done = []
        self.pending = None
        self.created = False
        self.rollback_files = []

    def _data(self):
        data = dict(version=1, workspace=_identity(self.store.root.stat())[:2],
                    database=_identity(self.store.database.stat())[:2], manifest=self.manifest,
                    done=self.done, pending=self.pending)
        return write_json({**data, "checksum": _fingerprint(data)}).encode()

    def create(self):
        with directory(self.folder) as parent, _new_file(parent, self.name) as output:
            self.created = True
            output.write(self._data())
            output.flush()
            os.fsync(output.fileno())

    def save(self):
        with directory(self.folder) as parent:
            temp = ".import-" + secrets.token_hex(16)
            with _new_file(parent, temp) as output:
                try:
                    output.write(self._data())
                    output.flush()
                    os.fsync(output.fileno())
                    os.replace(temp, self.name, src_dir_fd=parent, dst_dir_fd=parent)
                except BaseException:
                    os.unlink(temp, dir_fd=parent)
                    raise

    def close(self):
        (self.folder / self.name).unlink()

    def load(self, count):
        with regular_file(self.folder, (self.name,)) as stream:
            raw = stream.read()
        record = read_json(raw.decode())
        if not isinstance(record, dict):
            raise ValueError("Invalid import journal")
        self.done = record.get("done")
        self.pending = record.get("pending")
        if (not isinstance(self.done, list) or len(self.done) > count
                or raw != self._data()):
            raise ValueError("Invalid import journal or different package")
        if self.pending is not None:
            if (len(self.done) >= count or not isinstance(self.pending, dict)
                    or not re.fullmatch(r"\.genesis-import-[a-f0-9]{32}", str(self.pending.get("name")))
                    or set(self.pending) != {"name", "identity", "ctime_ns"}):
                raise ValueError("Invalid pending file")

    def complete(self, details):
        self.done.append([*_identity(details), details.st_ctime_ns])
        self.pending = None
        self.save()

    def check(self, root, selected):
        for (path, expected), identity in zip(selected.items(), self.done):
            with regular_file(root, path) as stream:
                details = os.fstat(stream.fileno())
                if [*_identity(details), details.st_ctime_ns] != identity or digest(stream) != expected:
                    raise ValueError("Previously imported file changed")

    def finish_pending(self, root, path, expected):
        # link() may have succeeded just before the process died. Both names
        # must then point to the recorded inode. Never adopt a matching copy.
        temporary = self.pending["name"]
        identity = self.pending["identity"]
        with directory(root, path[:-1]) as parent:
            def inspect(name):
                try:
                    return os.stat(name, dir_fd=parent, follow_symlinks=False)
                except FileNotFoundError:
                    return None

            stage, target = inspect(temporary), inspect(path[-1])
            # A link created and then removed changes the remaining stage's ctime.
            if stage and not target and stage.st_ctime_ns != self.pending["ctime_ns"]:
                raise ValueError("Pending import link changed")
            names = [entry for entry in (stage, target) if entry is not None]
            if not names or any(not stat.S_ISREG(entry.st_mode) or _identity(entry) != identity
                                or entry.st_nlink != len(names) for entry in names):
                raise ValueError("Pending import file changed")
            name = temporary if stage else path[-1]
            fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=parent)
            with os.fdopen(fd, "rb") as stream:
                if _identity(os.fstat(fd)) != identity or digest(stream) != expected:
                    raise ValueError("Pending import contents changed")
                if not target:
                    os.link(temporary, path[-1], src_dir_fd=parent, dst_dir_fd=parent, follow_symlinks=False)
                if stage:
                    os.unlink(temporary, dir_fd=parent)
                self.complete(os.fstat(fd))


def _publish(root, path, snapshot, folders, published):
    with directory(root, path[:-1], create=folders) as parent:
        temporary = ".genesis-import-" + secrets.token_hex(16)
        with _new_file(parent, temporary) as output:
            keep_stage = False
            try:
                with snapshot.open("rb") as source:
                    shutil.copyfileobj(source, output)
                output.flush()
                os.fsync(output.fileno())
                details = os.fstat(output.fileno())
                published.pending = {"name": temporary, "identity": _identity(details),
                                     "ctime_ns": details.st_ctime_ns}
                published.save()
                # On a failed recovery link the recorded stage is needed by the next retry.
                keep_stage = not published.created
                os.link(temporary, path[-1], src_dir_fd=parent, dst_dir_fd=parent, follow_symlinks=False)
                keep_stage = False
            finally:
                if not keep_stage:
                    os.unlink(temporary, dir_fd=parent)
            linked = os.fstat(output.fileno())
            published.rollback_files.append((path, linked))
            published.complete(linked)


def _undo(root, entries, remove):
    for path, details in reversed(entries):
        with directory(root, path[:-1]) as parent:
            if not _same_entry(parent, path[-1], details):
                continue
            if stat.S_ISREG(details.st_mode):
                current = os.stat(path[-1], dir_fd=parent, follow_symlinks=False)
                if current.st_ctime_ns != details.st_ctime_ns or _identity(current) != _identity(details):
                    continue
            try:
                remove(path[-1], dir_fd=parent)
            except OSError as error:
                if error.errno != errno.ENOTEMPTY:
                    raise


def import_job(store, source, *, recover=False):
    package_root, package_path = transfer_path(source)
    with tempfile.TemporaryDirectory(prefix="genesis-import-") as scratch:
        snapshots = {}
        with directory(package_root, package_path) as package:
            card, selected, parents = _load_manifest(package)
            with directory(package, ("files",)) as files:
                _check_tree(files, selected, parents)
                for index, (path, expected) in enumerate(selected.items()):
                    snapshot = Path(scratch) / str(index)
                    with regular_file(files, path) as original, snapshot.open("xb") as output:
                        observed = digest(original, output)
                    if observed != expected:
                        raise ValueError(f"Package checksum has changed: {'/'.join(path)}")
                    snapshots[path] = snapshot

        with directory(store.root) as target:
            journal = _ImportJournal(store, card, selected)
            paths = list(selected)
            folders = []

            def undo_import():
                if journal.created:
                    _undo(target, journal.rollback_files, os.unlink)
                    _undo(target, folders, os.rmdir)
                    journal.close()

            if recover and not store._database_exists():
                raise ValueError("Missing import database")
            with store.transaction(on_rollback=undo_import, on_commit=journal.close) as connection:
                if recover:
                    journal.load(len(paths))
                    journal.check(target, selected)
                    existing = connection.execute(
                        "SELECT revision, card FROM jobs WHERE id = ?", (card["id"],)
                    ).fetchone()
                    if existing is not None:
                        # The previous writer may have committed before journal cleanup.
                        if len(journal.done) != len(paths) or existing != (card["revision"], write_json(card)):
                            raise ValueError("Import conflicts with an existing job")
                        return card
                    store.insert(connection, card)
                    first_new = len(journal.done) + int(journal.pending is not None)
                    _preflight(target, paths[first_new:])
                    if journal.pending is not None:
                        path = paths[len(journal.done)]
                        journal.finish_pending(target, path, selected[path])
                else:
                    store.insert(connection, card)
                    _preflight(target, selected)
                    journal.create()
                for path in paths[len(journal.done):]:
                    _publish(target, path, snapshots[path], folders, journal)
                journal.check(target, selected)
    return card
