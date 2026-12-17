"""Command-line interface for GENESIS."""

import argparse
import json
from pathlib import Path
import sqlite3
import sys

from . import __version__
from .store import SCHEMA, Store
from .transfer import export_job, import_job


class Parser(argparse.ArgumentParser):
    def error(self, message):
        raise ValueError(message)


class Once(argparse.Action):
    def __call__(self, parser, namespace, values, option_string=None):
        seen = getattr(namespace, "_seen_options", None)
        if seen is None:
            seen = namespace._seen_options = set()
        if self.dest in seen:
            raise argparse.ArgumentError(self, "may only be supplied once")
        seen.add(self.dest)
        setattr(namespace, self.dest, values)


def _parser():
    json_help = "Add --json as the final option for a single JSON object."
    parser = Parser(prog="genesis", description="Record and resume local work.",
                    epilog=json_help, allow_abbrev=False)
    parser.add_argument("--version", action="version", version=f"GENESIS {__version__}")
    commands = parser.add_subparsers(dest="command", required=True)

    def command(name, help_text):
        return commands.add_parser(name, help=help_text, epilog=json_help, allow_abbrev=False)

    start = command("start", "Create a job.")
    start.add_argument("id")
    start.add_argument("--goal", required=True, action=Once)
    start.add_argument("--reference", default="", action=Once)
    start.add_argument("--next", default="", action=Once)

    checkpoint = command("checkpoint", "Update a job at an expected revision.")
    checkpoint.add_argument("id")
    checkpoint.add_argument("--expect", required=True, type=int, action=Once)
    for field in ("last", "blocker", "next", "reference"):
        checkpoint.add_argument("--" + field, action=Once)
    checkpoint.add_argument("--evidence", action="append", metavar="PATH")

    status = command("status", "Read a job or list jobs.")
    status.add_argument("id", nargs="?")
    status.add_argument("--summary", action="store_true", help="List jobs without checking evidence.")
    command("resume", "Read a job and check its evidence.").add_argument("id")

    export = command("export", "Create a package with explicitly selected files.")
    export.add_argument("id")
    export.add_argument("--to", required=True, metavar="DIR", action=Once)
    export.add_argument("--include", required=True, action="append", metavar="PATH")
    command("import", "Import a new job from a checked package.").add_argument("directory", metavar="DIR")

    command("recover", "Finish an interrupted import from the same package.").add_argument("directory", metavar="DIR")

    command("doctor", "Inspect GENESIS and available modules.")
    command("modules", "List the optional modules.")
    skills = command("skills", "Write the GENESIS skill into this project.")
    skills.add_argument("--target", required=True, choices=("agy", "claude", "both"), action=Once)
    return parser


def _run(args):
    command = args.command
    if command in {"doctor", "modules", "skills"}:
        from . import catalog

        if command == "skills":
            return catalog.skills(args.target)
        check = catalog.doctor if command == "doctor" else catalog.modules
        return check()

    store = Store(Path.cwd())
    if command == "start":
        return store.present(store.start(args.id, args.goal, args.reference, args.next))
    if command == "checkpoint":
        fields = {
            field: getattr(args, field)
            for field in ("last", "blocker", "next", "reference")
            if getattr(args, field) is not None
        }
        return store.present(store.checkpoint(args.id, args.expect, fields, args.evidence))
    if command == "export":
        return store.present(export_job(store, args.id, args.to, args.include))
    if command in {"import", "recover"}:
        return store.present(import_job(store, args.directory, recover=command == "recover"))

    if command == "status" and args.summary:
        if args.id is not None:
            raise ValueError("--summary is only available when listing jobs")
        jobs = [
            {"id": card["id"], "revision": card["revision"], "goal": card["goal"],
             "evidence_count": len(card["evidence"]), "evidence_checked": False}
            for card in store.cards()
        ]
        return {"jobs": jobs, "authority": "none"}

    cards = [store.present(card) for card in store.cards(args.id)]
    if args.id is not None:
        return cards[0]
    return {"jobs": cards, "authority": "none"}


def _print_text(message, stream=None):
    stream = sys.stdout if stream is None else stream
    encoding = stream.encoding or "utf-8"
    print(message.encode(encoding, errors="backslashreplace").decode(encoding), file=stream)


def _human(result):
    if "jobs" in result:
        if not result["jobs"]:
            print("No jobs.")
            print("Authority: none")
        for card in result["jobs"]:
            _human(card)
            print()
        return
    if "revision" not in result:
        _print_text(json.dumps(result, ensure_ascii=False, indent=2))
        return
    print(f"{result['id']} (revision {result['revision']})")
    if result.get("evidence_checked") is False:
        _print_text(f"Goal: {result['goal']}")
        print(f"Evidence: {result['evidence_count']} (not checked)")
        print("Authority: none")
        return
    for name in ("goal", "last", "blocker", "next", "reference"):
        _print_text(f"{name.capitalize()}: {result[name]}")
    for evidence in result["evidence"]:
        _print_text(f"Evidence: {evidence['path']} ({evidence['state']}, SHA-256 {evidence['sha256']})")
    print(f"Authority: {result['authority']}")


def main(argv=None):
    arguments = list(sys.argv[1:] if argv is None else argv)
    json_output = bool(arguments and arguments[-1] == "--json")
    if json_output:
        arguments.pop()
    parser = _parser()
    try:
        result = _run(parser.parse_args(arguments))
    except (ValueError, OSError, sqlite3.Error, RecursionError) as error:
        if json_output:
            print(json.dumps({"schema": SCHEMA, "error": str(error), "authority": "none"}))
        else:
            _print_text(f"Error: {error}", stream=sys.stderr)
        return 1
    result.update(schema=SCHEMA, authority="none")
    if json_output:
        print(json.dumps(result, sort_keys=True))
    else:
        _human(result)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
