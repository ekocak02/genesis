"""One host-selected evidence file. Only view() and action signals cross the agent boundary."""

from dataclasses import dataclass, replace
import hashlib
import io
import os
import sqlite3
from pathlib import Path

from .paths import digest, directory, regular_file, relative_path
from .store import Store, TEXT_FIELDS, job_id, read_json, validate_card, validate_files, write_json


def _identity(fd):
    info = os.fstat(fd)
    return info.st_dev, info.st_ino


def _source_id(folder, file):
    info = os.fstat(file.fileno())
    return _identity(folder) + (info.st_dev, info.st_ino, info.st_ctime_ns)


def _root_id(root):
    if not isinstance(root, Path) or not root.is_absolute() or root.resolve() != root:
        raise ValueError("Expected an absolute workspace without links")
    with directory(root) as fd:
        return _identity(fd)


def _selection(project, path, sha256):
    validate_files([{"path": path, "sha256": sha256}])
    parts = relative_path(path)
    if len(parts) < 2 or parts[0] != project:
        raise ValueError("Evidence must belong to the selected project")


def _signal(signal, expected):
    if (type(signal) is not dict or any(type(k) is not str for k in signal)
            or any(v is not None and type(v) is not str for v in signal.values())
            or signal != expected):
        raise ValueError("Invalid handoff signal")


def _required(value):
    if type(value) is not str or not value.strip():
        raise ValueError("Expected nonempty text")
    return value


@dataclass(frozen=True, slots=True, repr=False)
class Binding:
    """Private host state. Keep the dump protected against both edits and replay."""

    _root: Path
    _workspace: tuple
    _source: tuple
    _project: str
    _path: str
    _sha256: str
    _snapshot: str

    @classmethod
    def pin(cls, root, job, project, path, sha256):
        _selection(project, path, sha256)
        try:
            workspace = _root_id(root)
            card, = Store(root).cards(job_id(job))
            parts = relative_path(path)
            with directory(root, (project,)) as folder, regular_file(root, parts) as file:
                source = _source_id(folder, file)
            binding = cls(root, workspace, source, project, path, sha256, write_json(card))
            binding._verify(card)
            if binding._card() is None:
                raise ValueError("Missing selected job")
            return binding
        except (OSError, sqlite3.Error, RuntimeError) as error:
            raise ValueError("Cannot pin selection") from error

    def dump(self):
        """JSON-compatible trusted storage only. The checksum detects accidental edits."""
        data = dict(schema=1, root=str(self._root), workspace=list(self._workspace), source=list(self._source),
                    project=self._project, path=self._path, sha256=self._sha256,
                    card=read_json(self._snapshot))
        return {**data, "checksum": hashlib.sha256(write_json(data).encode()).hexdigest()}

    @classmethod
    def restore(cls, root, trusted_dict):
        """Never supply an agent response or an imported package here."""
        try:
            d = trusted_dict
            if type(d) is not dict:
                raise ValueError("Invalid binding")
            _selection(d["project"], d["path"], d["sha256"])
            card = validate_card(d["card"])
            b = cls(root, tuple(d["workspace"]), tuple(d["source"]), d["project"],
                    d["path"], d["sha256"], write_json(card))
            if (len(b._source) != 5 or len(b._workspace) != 2
                    or any(type(n) is not int for n in b._source + b._workspace)
                    or b.dump() != d or type(d["schema"]) is not int):
                raise ValueError("Invalid binding")
            b.view()
            return b
        except (KeyError, TypeError) as error:
            raise ValueError("Invalid binding") from error

    def _check_root(self):
        try:
            if _root_id(self._root) != self._workspace:
                raise ValueError("Workspace changed")
        except (OSError, RuntimeError) as error:
            raise ValueError("Workspace unavailable") from error

    def _card(self):
        self._check_root()
        try:
            rows = Store(self._root)._cards(read_json(self._snapshot)["id"])
        except (OSError, sqlite3.Error) as error:
            raise ValueError("Cannot read selected job") from error
        self._check_root()
        if not rows:
            return None
        if write_json(rows[0]) != self._snapshot:
            raise ValueError("Selected job changed")
        return rows[0]

    def _verify(self, card, output=None):
        self._check_root()
        if card["evidence"]:
            if card["evidence"] != [{"path": self._path, "sha256": self._sha256}]:
                raise ValueError("Wrong evidence selection")
            _required(card["reference"])
        parts = relative_path(self._path)
        with directory(self._root, (self._project,)) as folder, regular_file(self._root, parts) as file:
            if (_source_id(folder, file) != self._source
                    or digest(file, output) != self._sha256):
                raise ValueError("Evidence changed")
        # Re-open the name after reading to detect replacement of the open file.
        with directory(self._root, (self._project,)) as folder, regular_file(self._root, parts) as file:
            if _source_id(folder, file) != self._source:
                raise ValueError("Evidence replaced")
        self._check_root()

    def checkpoint(self, signal, *, reference, last, blocker, next_step):
        _signal(signal, {"action": "checkpoint"})
        fields = dict(reference=_required(reference), last=last, blocker=blocker, next=next_step)
        card = self._card()
        if card is None:
            raise ValueError("Missing selected job")
        try:
            self._verify(card)
            updated = Store(self._root).checkpoint(
                card["id"], card["revision"], fields, [self._path],
                expected_card=card, verify=self._verify,
            )
        except (OSError, sqlite3.Error, RuntimeError) as error:
            raise ValueError("Evidence unavailable") from error
        return replace(self, _snapshot=write_json(updated))

    def _inspect(self, output=None):
        card = self._card()
        if not card or not card["evidence"]:
            return dict(goal="", last="", blocker="", next="", reference=None,
                        evidence_state="no_record", authority="none")
        try:
            self._verify(card, output)
        except FileNotFoundError:
            state = "missing"
        except (OSError, ValueError):
            state = "changed"
        else:
            state = "current"
        if self._card() is None:
            raise ValueError("Job disappeared while reading")
        return {**{key: card[key] for key in TEXT_FIELDS}, "evidence_state": state, "authority": "none"}

    def view(self):
        return self._inspect()

    def read(self):
        output = io.BytesIO()
        if self._inspect(output)["evidence_state"] != "current":
            raise ValueError("Evidence unavailable or changed")
        return output.getvalue()

    def decide(self, signal, *, challenge):
        view = self.view()
        state = view["evidence_state"]
        if state == "current":
            action, reason = "request_guardian", "pending_verification"
        elif state == "no_record":
            action, reason = "missing", "missing_record"
        else:
            action, reason = "hold", "changed_evidence"
        _signal(signal, dict(action=action, reason=reason, reference=view["reference"],
                             challenge=_required(challenge)))
        return action
