import errno
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from genesis_core import transfer
from genesis_core.store import Store


PROJECT = Path(__file__).resolve().parents[1]
ENV = {**os.environ, "PYTHONPATH": str(PROJECT), "PYTHONDONTWRITEBYTECODE": "1"}


class CoreRegressionTests(unittest.TestCase):
    def setUp(self):
        self.sandbox = tempfile.TemporaryDirectory()
        self.addCleanup(self.sandbox.cleanup)
        self.base = Path(self.sandbox.name)
        self.env = {**ENV, "HOME": str(self.base), "TMPDIR": str(self.base)}
        self.source = self.base / "source"
        self.target = self.base / "target"
        self.source.mkdir()
        self.target.mkdir()
        self.package = self.base / "package"

    def command(self, *args, cwd=None, succeeds=True):
        result = subprocess.run(
            [sys.executable, "-m", "genesis_core", *args, "--json"],
            env=self.env,
            cwd=cwd or self.source,
            text=True,
            capture_output=True,
            timeout=10,
        )
        self.assertEqual(result.returncode == 0, succeeds, result.stdout + result.stderr)
        self.assertEqual(result.stderr, "")
        payload = json.loads(result.stdout)
        self.assertEqual(payload["authority"], "none")
        if not succeeds:
            self.assertIsInstance(payload["error"], str)
        return payload

    def test_summary_skips_hashing_only_for_explicit_list(self):
        self.assertEqual(self.command("status", "--summary")["jobs"], [])
        self.make_package()
        (self.source / "extra.txt").unlink()
        summary = self.command("status", "--summary")
        self.assertEqual(summary["jobs"], [
            dict(id="A", revision=2, goal="Draft", evidence_count=2, evidence_checked=False)
        ])
        self.command("status", "A", "--summary", succeeds=False)
        self.command("resume", "A", "--summary", succeeds=False)
        for card in (self.command("status")["jobs"][0], self.command("resume", "A")):
            self.assertEqual([item["state"] for item in card["evidence"]], ["current", "missing"])

        from genesis_core.__main__ import _parser, _run
        with patch("genesis_core.__main__.Path.cwd", return_value=self.source), \
             patch("genesis_core.store.file_digest", side_effect=AssertionError("unexpected hash")):
            self.assertEqual(_run(_parser().parse_args(["status", "--summary"]))["jobs"], summary["jobs"])

    def make_package(self):
        (self.source / "docs").mkdir()
        (self.source / "docs" / "note.txt").write_text("hello", encoding="utf-8")
        (self.source / "other.txt").write_text("selected", encoding="utf-8")
        (self.source / "extra.txt").write_text("unselected", encoding="utf-8")
        self.command("start", "A", "--goal", "Draft", "--next", "Read the note")
        self.command(
            "checkpoint", "A", "--expect", "1",
            "--evidence", "docs/note.txt", "--evidence", "extra.txt",
        )
        self.command(
            "export", "A", "--to", str(self.package),
            "--include", "docs/note.txt", "--include", "other.txt",
        )

    def test_abandoned_writer_is_recovered_only_when_needed(self):
        self.command("start", "A", "--goal", "Draft")
        self.command("checkpoint", "A", "--expect", "1", "--last", "committed")
        database = self.source / ".genesis" / "state.db"
        journal = database.with_name("state.db-journal")
        stable = database.read_bytes()
        interrupted = subprocess.run(
            [
                sys.executable, "-c",
                """
import json, os, signal, sqlite3, sys
db = sqlite3.connect(sys.argv[1])
db.execute("PRAGMA cache_size = 8")
db.execute("BEGIN IMMEDIATE")
card = json.loads(db.execute("SELECT card FROM jobs WHERE id = 'A'").fetchone()[0])
card.update(revision=3, last="X" * (256 * 1024))
db.execute("UPDATE jobs SET revision = 3, card = ? WHERE id = 'A'", (json.dumps(card),))
os.kill(os.getpid(), signal.SIGKILL)
""",
                str(database),
            ],
            env=self.env,
            cwd=self.source,
            capture_output=True,
            timeout=10,
        )
        self.assertEqual(interrupted.returncode, -9, interrupted.stderr)
        self.assertNotEqual(journal.read_bytes()[:8], b"\x00" * 8)
        self.assertNotEqual(database.read_bytes(), stable)

        card = self.command("resume", "A")
        self.assertEqual((card["revision"], card["last"]), (2, "committed"))
        self.assertEqual(database.read_bytes(), stable)
        self.assertFalse(journal.exists())
        self.assertEqual(self.command("status", "A"), card)
        self.assertEqual(database.read_bytes(), stable)
        self.assertEqual(self.command("checkpoint", "A", "--expect", "2")["revision"], 3)

    def test_orphan_and_linked_database_paths_are_never_opened(self):
        private = self.source / ".genesis"
        private.mkdir()
        neighbor = self.base / "neighbor.txt"
        neighbor.write_bytes(b"sentinel")
        journal = private / "state.db-journal"
        journal.symlink_to(neighbor)
        for args in (
            ("status",),
            ("start", "A", "--goal", "Draft"),
        ):
            response = self.command(*args, succeeds=False)
            self.assertIn("links", response["error"])
        self.assertEqual(neighbor.read_bytes(), b"sentinel")
        self.assertFalse((private / "state.db").exists())

        journal.unlink()
        journal.write_bytes(b"orphan")
        self.assertIn("missing", self.command("start", "A", "--goal", "Draft", succeeds=False)["error"])
        self.assertEqual(journal.read_bytes(), b"orphan")
        self.assertFalse((private / "state.db").exists())

    def test_stale_authority_fields_are_rejected_in_existing_records(self):
        self.command("start", "A", "--goal", "Draft")
        database = self.source / ".genesis" / "state.db"
        with sqlite3.connect(database) as connection:
            saved = json.loads(connection.execute("SELECT card FROM jobs").fetchone()[0])
            saved["authority"] = "allowed"
            connection.execute("UPDATE jobs SET card = ?", (json.dumps(saved),))
        before = database.read_bytes()
        for args in (
            ("resume", "A"),
            ("checkpoint", "A", "--expect", "1", "--last", "new"),
        ):
            self.assertIn("fields", self.command(*args, succeeds=False)["error"])
        self.assertEqual(database.read_bytes(), before)

    def test_package_metadata_changes_and_unlisted_files_are_rejected(self):
        self.make_package()
        manifest = self.package / "manifest.json"
        original = manifest.read_bytes()
        changed = json.loads(original)
        changed["job"]["goal"] = "Same files, different job goal"
        manifest.write_text(json.dumps(changed), encoding="utf-8")
        response = self.command("import", str(self.package), cwd=self.target, succeeds=False)
        self.assertIn("checksum", response["error"])
        self.assertEqual(list(self.target.iterdir()), [])

        manifest.write_bytes(original)
        payload = self.package / "files" / "new.txt"
        payload.write_bytes(b"unlisted")
        response = self.command("import", str(self.package), cwd=self.target, succeeds=False)
        self.assertIn("unexpected", response["error"])
        self.assertEqual(list(self.target.iterdir()), [])

    def test_file_publish_failure_rolls_back_all_paths_and_allows_retry(self):
        self.make_package()
        original_publish = transfer._publish

        def publish(root, path, snapshot, folders, published):
            if path == ("other.txt",):
                self.assertEqual((self.target / "docs" / "note.txt").read_bytes(), b"hello")
                raise OSError(errno.ENOSPC, "Synthetic full disk")
            original_publish(root, path, snapshot, folders, published)

        with patch.object(transfer, "_publish", side_effect=publish):
            with self.assertRaises(OSError) as failure:
                transfer.import_job(Store(self.target), str(self.package))
        self.assertEqual(failure.exception.errno, errno.ENOSPC)
        self.assertEqual(list(self.target.iterdir()), [])

        # The target remains independent of the source, even after an aborted import.
        self.source.rename(self.base / "unavailable")
        card = self.command("import", str(self.package), cwd=self.target)
        self.assertEqual(card["revision"], 2)
        self.assertEqual(
            [(entry["path"], entry["state"]) for entry in card["evidence"]],
            [("docs/note.txt", "current"), ("extra.txt", "missing")],
        )
        self.assertEqual((self.target / "docs" / "note.txt").read_bytes(), b"hello")
        self.assertEqual((self.target / "other.txt").read_bytes(), b"selected")
        self.assertFalse((self.target / "extra.txt").exists())

    def test_refuses_linked_target_directory_and_preserves_neighbor(self):
        self.make_package()
        neighbor = self.base / "neighbor"
        neighbor.mkdir()
        (self.target / "docs").symlink_to(neighbor, target_is_directory=True)
        self.command("import", str(self.package), cwd=self.target, succeeds=False)
        self.assertTrue((self.target / "docs").is_symlink())
        self.assertEqual(list(neighbor.iterdir()), [])
        self.assertFalse((self.target / ".genesis").exists())

    def test_evidence_cannot_read_hidden_or_linked_files(self):
        self.command("start", "A", "--goal", "Draft")
        note = self.base / "note.txt"
        note.write_bytes(b"sentinel")
        (self.source / "linked.txt").symlink_to(note)
        os.link(note, self.source / "hardlink.txt")
        private = self.source / ".private"
        private.mkdir()
        (private / "note.txt").write_bytes(b"private")
        for path in ("../note.txt", "linked.txt", "hardlink.txt", ".private/note.txt", ".genesis/state.db"):
            self.command("checkpoint", "A", "--expect", "1", "--evidence", path, succeeds=False)
        self.assertEqual(self.command("resume", "A")["revision"], 1)

    def test_concurrent_provisioning_preserves_both_distinct_jobs(self):
        writers = [
            subprocess.Popen(
                [sys.executable, "-m", "genesis_core", "start", identifier, "--goal", "Draft", "--json"],
                cwd=self.source,
                env=self.env,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
            )
            for identifier in ("A", "B")
        ]
        for writer in writers:
            stdout, stderr = writer.communicate(timeout=10)
            self.assertEqual(writer.returncode, 0, stdout + stderr)
        self.assertEqual([card["id"] for card in self.command("status")["jobs"]], ["A", "B"])

    def test_schema_covers_noncard_responses(self):
        self.assertEqual(self.command("status")["schema"], 1)
        self.assertEqual(self.command("resume", "missing", succeeds=False)["schema"], 1)

    def test_repeated_expected_revision_is_rejected(self):
        self.command("start", "A", "--goal", "Draft")
        self.command("checkpoint", "A", "--expect", "1")
        self.command("checkpoint", "A", "--expect", "1", "--expect", "2", succeeds=False)
        self.assertEqual(self.command("resume", "A")["revision"], 2)

    def test_malformed_relative_package_path_cannot_become_absolute(self):
        self.command("start", "A", "--goal", "Draft")
        (self.source / "note.txt").write_bytes(b"hello")
        ambiguous = ".//" + str(self.package).lstrip("/")
        (self.source / ambiguous).parent.mkdir(parents=True)
        self.command("export", "A", "--to", ambiguous, "--include", "note.txt", succeeds=False)
        self.assertFalse(self.package.exists())
        self.assertFalse((self.source / ambiguous).exists())

    def test_unicode_cli_output_works_with_an_ascii_stream(self):
        for identifier, mode in (("A", ["--json"]), ("B", [])):
            with self.subTest(mode=mode):
                process = subprocess.run(
                    [sys.executable, "-m", "genesis_core", "start", identifier, "--goal", "Örnek", *mode],
                    cwd=self.source,
                    env={**self.env, "PYTHONIOENCODING": "ascii"},
                    capture_output=True,
                    text=True,
                    timeout=10,
                )
                self.assertEqual(process.returncode, 0, process.stderr)
                self.assertEqual(process.stderr, "")
                if mode:
                    self.assertEqual(json.loads(process.stdout)["goal"], "Örnek")
                else:
                    self.assertIn("Goal: \\xd6rnek", process.stdout)
                self.assertEqual(self.command("resume", identifier)["goal"], "Örnek")
