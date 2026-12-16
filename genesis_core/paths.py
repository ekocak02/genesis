"""Open ordinary project files without following links."""

from contextlib import contextmanager
import hashlib
import os
from pathlib import Path
import stat


_DIRECTORY = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
_FILE = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
_PRIVATE_NAMES = {"credentials", "credentials.json", "secrets", "secrets.json", "sessions", "id_rsa", "id_ed25519"}


def _check_parts(parts):
    for part in parts:
        if (
            not part
            or part.startswith(".")
            or part.endswith((" ", "."))
            or part.casefold() in _PRIVATE_NAMES
            or any(char in part for char in "\\:")
            or any(ord(char) < 32 or ord(char) == 127 for char in part)
        ):
            raise ValueError(f"Unsafe or private path component: {part!r}")


def relative_path(value):
    if not isinstance(value, str):
        raise ValueError("A project path must be text")
    parts = tuple(value.split("/"))
    _check_parts(parts)
    return parts


def transfer_path(value):
    if not value:
        raise ValueError("A package directory is required")
    absolute = value.startswith("/")
    # A common explicit spelling for a local destination is ./package.
    if value.startswith("./"):
        value = value[2:]
    if absolute:
        value = value[1:]
    parts = tuple(value.rstrip("/").split("/"))
    _check_parts(parts)
    return Path("/") if absolute else Path.cwd(), parts


@contextmanager
def directory(root, parts=(), create=None):
    """Walk a path using directory descriptors, optionally recording new directories."""
    current = os.open(root, _DIRECTORY) if isinstance(root, Path) else os.dup(root)
    try:
        for index, part in enumerate(parts, 1):
            try:
                child = os.open(part, _DIRECTORY, dir_fd=current)
            except FileNotFoundError:
                if create is None:
                    raise
                os.mkdir(part, 0o700, dir_fd=current)
                created = os.stat(part, dir_fd=current, follow_symlinks=False)
                create.append((parts[:index], created))
                child = os.open(part, _DIRECTORY, dir_fd=current)
            os.close(current)
            current = child
        yield current
    finally:
        os.close(current)


@contextmanager
def regular_file(root, parts):
    with directory(root, parts[:-1]) as parent:
        details = os.stat(parts[-1], dir_fd=parent, follow_symlinks=False)
        if not stat.S_ISREG(details.st_mode) or details.st_nlink != 1:
            raise ValueError(f"Expected an ordinary file: {'/'.join(parts)}")
        fd = os.open(parts[-1], _FILE, dir_fd=parent)
        with os.fdopen(fd, "rb") as stream:
            opened = os.fstat(stream.fileno())
            if not stat.S_ISREG(opened.st_mode) or opened.st_nlink != 1:
                raise ValueError(f"Expected an ordinary file: {'/'.join(parts)}")
            yield stream


def digest(stream, output=None):
    before = os.fstat(stream.fileno())
    hasher = hashlib.sha256()
    for chunk in iter(lambda: stream.read(128 * 1024), b""):
        hasher.update(chunk)
        if output is not None:
            output.write(chunk)
    after = os.fstat(stream.fileno())
    if (before.st_size, before.st_mtime_ns, before.st_ctime_ns) != (
        after.st_size, after.st_mtime_ns, after.st_ctime_ns
    ):
        raise ValueError("File changed while it was being read")
    return hasher.hexdigest()


def file_digest(root, path):
    with regular_file(root, relative_path(path)) as stream:
        return digest(stream)
