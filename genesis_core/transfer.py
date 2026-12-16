"""Export and import explicit, checksummed file selections."""

from contextlib import contextmanager
import hashlib
import hmac
import os
from pathlib import Path
import secrets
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


def _publish(root, path, snapshot, folders, published):
    with directory(root, path[:-1], create=folders) as parent:
        temporary = ".genesis-import-" + secrets.token_hex(16)
        with _new_file(parent, temporary) as output:
            try:
                with snapshot.open("rb") as source:
                    shutil.copyfileobj(source, output)
                output.flush()
                os.fsync(output.fileno())
                details = os.fstat(output.fileno())
                os.link(temporary, path[-1], src_dir_fd=parent, dst_dir_fd=parent, follow_symlinks=False)
                published.append((path, details))
            finally:
                os.unlink(temporary, dir_fd=parent)


def _undo(root, entries, remove):
    for path, details in reversed(entries):
        with directory(root, path[:-1]) as parent:
            if _same_entry(parent, path[-1], details):
                remove(path[-1], dir_fd=parent)


def import_job(store, source):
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
            _preflight(target, selected)
            folders, published = [], []

            def undo_import():
                _undo(target, published, os.unlink)
                _undo(target, folders, os.rmdir)

            with store.transaction(on_rollback=undo_import) as connection:
                store.insert(connection, card)
                for path, snapshot in snapshots.items():
                    _publish(target, path, snapshot, folders, published)
    return card
