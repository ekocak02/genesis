"""Two-process example of an application-owned GENESIS handoff."""

import argparse
from contextlib import suppress
import os
from pathlib import Path
import secrets
import sqlite3
import stat
import sys

from genesis_core.handoff import Binding
from genesis_core.paths import directory, regular_file
from genesis_core.store import read_json, write_json


_STATE_FILE = "binding.json"


def _read_signal():
    line = sys.stdin.readline(4097)
    if len(line) > 4096:
        raise ValueError("The signal exceeds the example's input limit")
    return read_json(line)


def _emit(**fields):
    print(write_json(fields), flush=True)


def _require_private(details):
    if details.st_uid != os.geteuid() or stat.S_IMODE(details.st_mode) & 0o077:
        raise ValueError("Application state must be accessible only to its owner")


def checkpoint(args, state_directory):
    binding = Binding.pin(args.root, args.job, args.project, args.evidence, args.sha256)
    signal = _read_signal()
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW
    fd = os.open(_STATE_FILE, flags, 0o600, dir_fd=state_directory)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as private_state:
            binding = binding.checkpoint(
                signal, reference=args.reference, last=args.last, blocker=args.blocker, next_step=args.next_step,
            )
            private_state.write(write_json(binding.dump()) + "\n")
            private_state.flush()
            os.fsync(private_state.fileno())
    except BaseException:
        with suppress(OSError):
            os.unlink(_STATE_FILE, dir_fd=state_directory)
        raise
    _emit(checkpointed=True, authority="none")


def resume(args, state_directory):
    with regular_file(state_directory, (_STATE_FILE,)) as private_state:
        _require_private(os.fstat(private_state.fileno()))
        binding = Binding.restore(args.root, read_json(private_state.read()))
    challenge = secrets.token_urlsafe(24)
    _emit(view=binding.view(), challenge=challenge)
    decision = binding.decide(_read_signal(), challenge=challenge)
    result = {"decision": decision, "authority": "none"}
    if decision == "request_guardian":
        result["verified_bytes"] = len(binding.read())
    _emit(**result)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", required=True, type=Path)
    parser.add_argument("--private-state", required=True, type=Path, help="Existing owner-only directory")
    operations = parser.add_subparsers(dest="operation", required=True)
    save = operations.add_parser("checkpoint", help="Pin the operator's selection and checkpoint it")
    for argument in ("job", "project", "evidence", "sha256", "reference", "last", "blocker"):
        save.add_argument(f"--{argument}", required=True)
    save.add_argument("--next", dest="next_step", required=True)
    operations.add_parser("resume", help="Restore application state and ask for one action")
    args = parser.parse_args()
    operation = checkpoint if args.operation == "checkpoint" else resume
    try:
        if args.private_state.resolve().is_relative_to(args.root.resolve()):
            raise ValueError("Application state must be outside the project workspace")
        with directory(args.private_state) as state_directory:
            _require_private(os.fstat(state_directory))
            operation(args, state_directory)
    except (OSError, RecursionError, ValueError, sqlite3.Error):
        _emit(error="Handoff refused. Ask the application operator to review the selected job.", authority="none")
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
