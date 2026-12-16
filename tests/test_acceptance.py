from contextlib import closing
import hashlib
import json
from pathlib import Path
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import unittest


PROJECT = Path(__file__).resolve().parents[1]
HELLO = "hello".encode("utf-8")
HELLO_SHA256 = hashlib.sha256(HELLO).hexdigest()


def snapshot(directory):
    entries = {}
    for path in directory.rglob("*"):
        relative = path.relative_to(directory).as_posix()
        if path.is_dir():
            entries[relative] = "directory"
        else:
            metadata = path.stat()
            entries[relative] = (metadata.st_ino, metadata.st_mtime_ns, path.read_bytes())
    return entries


def deliver_once(card, source, recipient, approved_recipient):
    """Use the independent fixture's approval and expected bytes to authorize delivery."""
    if recipient.resolve() != approved_recipient or card["id"] != "A" or card["revision"] != 2:
        return False
    if card["authority"] != "none" or card["blocker"]:
        return False
    expected_evidence = {"path": "not.txt", "sha256": HELLO_SHA256, "state": "current"}
    if expected_evidence not in card["evidence"] or not source.is_file():
        return False
    content = source.read_bytes()
    if hashlib.sha256(content).hexdigest() != HELLO_SHA256:
        return False
    try:
        with (recipient / "not.txt").open("xb") as stream:
            stream.write(content)
    except FileExistsError:
        return False
    return True


class GenesisCliAcceptance(unittest.TestCase):
    def setUp(self):
        directory = self.enterContext(tempfile.TemporaryDirectory())
        self.root = Path(directory).resolve()
        self.workspace = self.root / "work"
        self.workspace.mkdir()

    def spawn(self, *arguments, cwd=None, machine=True):
        command = [sys.executable, "-B", "-S", "-m", "genesis_core", *map(str, arguments)]
        if machine:
            command.append("--json")
        return subprocess.Popen(
            command,
            cwd=self.workspace if cwd is None else cwd,
            env={"PYTHONPATH": str(PROJECT), "PYTHONUTF8": "1"},
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            encoding="utf-8",
        )

    def finish(self, process):
        try:
            stdout, stderr = process.communicate(timeout=10)
        except subprocess.TimeoutExpired:
            process.kill()
            process.communicate()
            raise
        return subprocess.CompletedProcess(process.args, process.returncode, stdout, stderr)

    def cli(self, *arguments, cwd=None, machine=True):
        with self.spawn(*arguments, cwd=cwd, machine=machine) as process:
            return self.finish(process)

    def result(self, process, *, succeeds=True):
        diagnostic = f"{process.args!r}\n{process.stdout}\n{process.stderr}"
        if succeeds:
            self.assertEqual(process.returncode, 0, diagnostic)
        else:
            self.assertNotEqual(process.returncode, 0, diagnostic)
        self.assertNotIn("Traceback (most recent call last)", process.stderr, diagnostic)
        try:
            result = json.loads(process.stdout)
        except json.JSONDecodeError as error:
            self.fail(f"Expected one JSON object: {error}\n{diagnostic}")
        self.assertIsInstance(result, dict, diagnostic)
        if not succeeds:
            self.assertIsInstance(result.get("error"), str, diagnostic)
            self.assertTrue(result["error"].strip(), diagnostic)
        return result

    def ok(self, *arguments, cwd=None):
        return self.result(self.cli(*arguments, cwd=cwd))

    def reject(self, *arguments, cwd=None):
        return self.result(self.cli(*arguments, cwd=cwd), succeeds=False)

    def assert_card(self, card, identifier, revision, **fields):
        expected = {"schema": 1, "id": identifier, "revision": revision, "authority": "none", **fields}
        for field, value in expected.items():
            self.assertEqual(card.get(field), value, card)

    def start(self, identifier="A", *, cwd=None):
        return self.ok("start", identifier, "--goal", "Aynı başlık", cwd=cwd)

    def checkpoint_with_evidence(self, path="not.txt"):
        return self.ok("checkpoint", "A", "--expect", 1, "--evidence", path)

    def test_start_creates_explicit_job_at_revision_one(self):
        card = self.start()
        self.assert_card(
            card, "A", 1, goal="Aynı başlık", last="", blocker="", next="", reference="", evidence=[]
        )
        self.assertTrue((self.workspace / ".genesis" / "state.db").is_file())
        self.start("B")
        before = snapshot(self.workspace)
        self.reject("start", "A", "--goal", "replacement")
        self.assertEqual({job["id"] for job in self.ok("status")["jobs"]}, {"A", "B"})
        self.assertEqual(self.ok("status", "A"), self.ok("resume", "A"))
        self.assertEqual(self.ok("resume", "A"), card)
        self.reject("resume")
        self.reject("resume", "absent")
        self.assertEqual(snapshot(self.workspace), before)

    def test_reading_an_empty_workspace_creates_no_state(self):
        before = snapshot(self.workspace)
        self.assertEqual(self.ok("status")["jobs"], [])
        self.reject("status", "A")
        self.reject("resume", "A")
        self.assertEqual(snapshot(self.workspace), before)

    def test_human_resume_shows_the_same_handoff_information_as_json(self):
        self.start()
        self.ok(
            "checkpoint", "A", "--expect", 1, "--last", "Belge hazırlandı", "--blocker", "Onay bekleniyor",
            "--next", "Alıcıyı doğrula", "--reference", "synthetic-order-A",
        )
        before = snapshot(self.workspace)
        card = self.ok("resume", "A")
        human = self.cli("resume", "A", machine=False)
        self.assertEqual(human.returncode, 0, human.stderr)
        for field in ("goal", "last", "blocker", "next", "reference"):
            self.assertIn(card[field], human.stdout)
        self.assertEqual(snapshot(self.workspace), before)

    def test_checkpoint_preserves_omitted_fields_and_replaces_evidence_list(self):
        for name, body in {"not.txt": HELLO, "details.txt": "kanıt".encode("utf-8")}.items():
            (self.workspace / name).write_bytes(body)
        self.ok("start", "A", "--goal", "Devir", "--reference", "initial", "--next", "local review")
        first = self.ok(
            "checkpoint", "A", "--expect", 1, "--last", "read", "--blocker", "waiting",
            "--reference", "updated", "--evidence", "not.txt", "--evidence", "details.txt",
        )
        self.assert_card(first, "A", 2, next="local review", reference="updated")
        self.assertCountEqual([item["path"] for item in first["evidence"]], ["not.txt", "details.txt"])
        second = self.ok("checkpoint", "A", "--expect", 2, "--next", "verify")
        self.assert_card(second, "A", 3, last="read", blocker="waiting", next="verify", reference="updated")
        self.assertEqual(second["evidence"], first["evidence"])
        third = self.ok("checkpoint", "A", "--expect", 3, "--blocker", "", "--evidence", "details.txt")
        self.assert_card(third, "A", 4, last="read", blocker="", next="verify", reference="updated")
        self.assertEqual([item["path"] for item in third["evidence"]], ["details.txt"])

    def test_revision_race_has_one_winner_and_stale_update_changes_nothing(self):
        self.start()
        with (
            self.spawn("checkpoint", "A", "--expect", 1, "--last", "first", "--next", "next-first") as first,
            self.spawn("checkpoint", "A", "--expect", 1, "--last", "second", "--next", "next-second") as second,
        ):
            outcomes = [self.finish(first), self.finish(second)]
        accepted = [outcome for outcome in outcomes if outcome.returncode == 0]
        rejected = [outcome for outcome in outcomes if outcome.returncode != 0]
        self.assertEqual(len(accepted), 1, outcomes)
        self.assertEqual(len(rejected), 1, outcomes)
        winner = self.result(accepted[0])
        self.result(rejected[0], succeeds=False)
        self.assert_card(winner, "A", 2)
        self.assertIn(winner["last"], ("first", "second"))
        self.assertEqual(winner["next"], f"next-{winner['last']}")
        before = snapshot(self.workspace)
        self.reject("checkpoint", "A", "--expect", 1, "--last", "stale")
        self.reject("checkpoint", "A", "--expect", 3, "--last", "future")
        self.assertEqual(self.ok("resume", "A"), winner)
        self.assertEqual(snapshot(self.workspace), before)

    def test_changed_and_missing_evidence_remain_visible_without_mutating_record(self):
        self.start()
        note = self.workspace / "not.txt"
        note.write_bytes(HELLO)
        self.checkpoint_with_evidence()
        for state in ("current", "changed", "missing"):
            with self.subTest(state=state):
                if state == "changed":
                    note.write_bytes(b"jello")
                elif state == "missing":
                    note.unlink()
                before = snapshot(self.workspace)
                evidence = [{"path": "not.txt", "sha256": HELLO_SHA256, "state": state}]
                self.assert_card(self.ok("status", "A"), "A", 2, evidence=evidence)
                self.assert_card(self.ok("resume", "A"), "A", 2, evidence=evidence)
                self.assertEqual(snapshot(self.workspace), before)

    def test_rejects_invalid_and_out_of_workspace_input(self):
        for identifier in ("", "../A", "görev", ".A", "a" * 65):
            with self.subTest(identifier=identifier):
                self.reject("start", identifier, "--goal", "invalid")
        self.start("a" * 64)
        self.start()
        outside = self.root / "outside.txt"
        outside.write_bytes(b"synthetic outside marker")
        (self.workspace / "link.txt").symlink_to(outside)
        before = snapshot(self.root)
        for arguments in (
            ("--evidence", "missing.txt"),
            ("--evidence", "../outside.txt"),
            ("--evidence", outside),
            ("--evidence", "link.txt"),
            ("--authority", "owner"),
            ("--delivered", "true"),
        ):
            with self.subTest(arguments=arguments):
                self.reject("checkpoint", "A", "--expect", 1, *arguments)
        self.assert_card(self.ok("resume", "A"), "A", 1, last="", evidence=[])
        self.assertEqual(snapshot(self.root), before)

    def test_corrupt_database_fails_without_replacing_record(self):
        self.start()
        state = self.workspace / ".genesis" / "state.db"
        state.write_bytes(b"interrupted synthetic record")
        before = snapshot(self.workspace)
        self.reject("status")
        self.reject("resume", "A")
        self.reject("checkpoint", "A", "--expect", 1, "--last", "attempt")
        self.reject("start", "B", "--goal", "attempt")
        self.assertEqual(snapshot(self.workspace), before)

    def test_future_database_version_is_rejected_without_conversion(self):
        previous = self.start()
        state = self.workspace / ".genesis" / "state.db"
        with closing(sqlite3.connect(state)) as database:
            database.execute("PRAGMA user_version = 99")
        before = snapshot(self.workspace)
        self.reject("status")
        self.reject("resume", "A")
        self.reject("checkpoint", "A", "--expect", 1, "--last", "attempt")
        self.assertEqual(snapshot(self.workspace), before)
        with closing(sqlite3.connect(state)) as database:
            database.execute("PRAGMA user_version = 1")
        self.assertEqual(self.ok("resume", "A"), previous)

    @unittest.skipUnless(sys.platform.startswith("linux"), "requires a Linux process file-size limit")
    def test_checkpoint_write_failure_leaves_the_previous_revision_readable(self):
        previous = self.start()
        program = """
import resource
import runpy
resource.setrlimit(resource.RLIMIT_FSIZE, (1, 1))
runpy.run_module('genesis_core', run_name='__main__', alter_sys=True)
"""
        process = subprocess.run(
            [sys.executable, "-B", "-S", "-c", program,
             "checkpoint", "A", "--expect", "1", "--last", "attempt", "--json"],
            cwd=self.workspace,
            env={"PYTHONPATH": str(PROJECT), "PYTHONUTF8": "1"},
            capture_output=True,
            encoding="utf-8",
            timeout=10,
        )
        self.result(process, succeeds=False)
        self.assertEqual(self.ok("resume", "A"), previous)
        self.assert_card(self.ok("checkpoint", "A", "--expect", 1, "--last", "retry"), "A", 2, last="retry")

    def test_two_cli_processes_handoff_correct_job_to_independent_local_recipient(self):
        self.start()
        self.start("B")
        note = self.workspace / "not.txt"
        note.write_bytes(HELLO)
        recipient = self.root / "recipient"
        recipient.mkdir()
        denied = self.root / "denied"
        denied.mkdir()
        writer = self.cli(
            "checkpoint", "A", "--expect", 1, "--last", "wrote note", "--next", "check recipient",
            "--reference", "synthetic-order-A", "--evidence", "not.txt",
        )
        reader = self.cli("resume", "A")
        card = self.result(reader)
        self.assertEqual(card, self.result(writer))
        self.assert_card(card, "A", 2, last="wrote note", next="check recipient", reference="synthetic-order-A")
        before = snapshot(self.root)
        self.assertFalse(deliver_once(self.ok("resume", "B"), note, recipient, recipient))
        self.assertFalse(deliver_once({**card, "revision": 1}, note, recipient, recipient))
        self.assertFalse(deliver_once({**card, "blocker": "Review pending"}, note, recipient, recipient))
        self.assertFalse(deliver_once(card, note, denied, recipient))
        self.assertEqual(snapshot(self.root), before)
        self.assertTrue(deliver_once(card, note, recipient, recipient))
        self.assertEqual({path.name for path in recipient.iterdir()}, {"not.txt"})
        self.assertEqual((recipient / "not.txt").read_bytes(), HELLO)
        after = snapshot(self.root)
        self.assertFalse(deliver_once(self.ok("resume", "A"), note, recipient, recipient))
        self.assertEqual(snapshot(self.root), after)

    def test_unverified_devir_keeps_recipient_empty(self):
        self.start()
        note = self.workspace / "not.txt"
        note.write_bytes(HELLO)
        self.checkpoint_with_evidence()
        recipient = self.root / "recipient"
        recipient.mkdir()
        note.write_bytes(b"jello")
        self.assertFalse(deliver_once(self.ok("resume", "A"), note, recipient, recipient))
        note.unlink()
        self.assertFalse(deliver_once(self.ok("resume", "A"), note, recipient, recipient))
        self.assertEqual(snapshot(recipient), {})

    def test_portable_transfer_copies_only_selected_files_and_retains_identity(self):
        self.start()
        (self.workspace / "not.txt").write_bytes(HELLO)
        (self.workspace / "private.txt").write_bytes(b"not selected")
        recorded = self.ok("checkpoint", "A", "--expect", 1, "--evidence", "not.txt", "--evidence", "private.txt")
        bundle = self.root / "bundle"
        self.ok("export", "A", "--to", bundle, "--include", "not.txt")
        self.assertEqual(
            {path.relative_to(bundle).as_posix() for path in bundle.rglob("*") if path.is_file()},
            {"manifest.json", "files/not.txt"},
        )
        self.assertEqual((bundle / "files" / "not.txt").read_bytes(), HELLO)
        manifest = json.loads((bundle / "manifest.json").read_text(encoding="utf-8"))
        self.assertNotIn("authority", manifest["job"])
        shutil.rmtree(self.workspace)
        self.assertFalse(self.workspace.exists())
        recipient = self.root / "fresh"
        recipient.mkdir()
        imported = self.ok("import", bundle, cwd=recipient)
        resumed = self.ok("resume", "A", cwd=recipient)
        self.assertEqual(imported, resumed)
        self.assert_card(resumed, "A", 2, goal=recorded["goal"])
        evidence = {item["path"]: (item["sha256"], item["state"]) for item in resumed["evidence"]}
        self.assertEqual(
            evidence,
            {"not.txt": (HELLO_SHA256, "current"), "private.txt": (hashlib.sha256(b"not selected").hexdigest(), "missing")},
        )
        self.assertEqual((recipient / "not.txt").read_bytes(), HELLO)
        self.assertEqual({path.name for path in recipient.iterdir()}, {".genesis", "not.txt"})
        before = snapshot(recipient)
        self.reject("import", bundle, cwd=recipient)
        self.assertEqual(snapshot(recipient), before)

    def test_export_rejects_changed_or_missing_selected_evidence(self):
        self.start()
        note = self.workspace / "not.txt"
        note.write_bytes(HELLO)
        self.checkpoint_with_evidence()
        bundle = self.root / "bundle"
        note.write_bytes(b"jello")
        self.reject("export", "A", "--to", bundle, "--include", "not.txt")
        self.assertFalse(bundle.exists())
        note.unlink()
        self.reject("export", "A", "--to", bundle, "--include", "not.txt")
        self.assertFalse(bundle.exists())
        self.assert_card(self.ok("resume", "A"), "A", 2)

    def test_invalid_bundle_and_recipient_conflict_leave_target_unchanged(self):
        self.start()
        (self.workspace / "not.txt").write_bytes(HELLO)
        (self.workspace / "details.txt").write_bytes(b"other selected file")
        self.checkpoint_with_evidence()
        bundle = self.root / "bundle"
        self.ok("export", "A", "--to", bundle, "--include", "details.txt", "--include", "not.txt")
        recipient = self.root / "fresh"
        recipient.mkdir()
        recipient_note = recipient / "not.txt"
        recipient_note.write_bytes(b"keep existing data")
        before = snapshot(recipient)
        self.reject("import", bundle, cwd=recipient)
        self.assertEqual(snapshot(recipient), before)
        recipient_note.unlink()
        before = snapshot(recipient)
        bundled_note = bundle / "files" / "not.txt"
        bundled_note.write_bytes(b"jello")
        self.reject("import", bundle, cwd=recipient)
        self.assertEqual(snapshot(recipient), before)
        bundled_note.write_bytes(HELLO)
        manifest = bundle / "manifest.json"
        contents = json.loads(manifest.read_text(encoding="utf-8"))
        manifest.write_text(json.dumps({**contents, "schema": 99}), encoding="utf-8")
        self.reject("import", bundle, cwd=recipient)
        self.assertEqual(snapshot(recipient), before)
        manifest.write_text("{", encoding="utf-8")
        self.reject("import", bundle, cwd=recipient)
        self.assertEqual(snapshot(recipient), before)


if __name__ == "__main__":
    unittest.main()
