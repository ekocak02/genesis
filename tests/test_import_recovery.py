"""A killed importer must never turn an unrelated file into accepted evidence."""

import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import tempfile
import unittest

from genesis_core.store import Store
from genesis_core.transfer import export_job


class ImportRecovery(unittest.TestCase):
    def setUp(self):
        sandbox = tempfile.TemporaryDirectory()
        self.addCleanup(sandbox.cleanup)
        base = Path(sandbox.name)
        self.env = dict(os.environ, PYTHONPATH=str(Path(__file__).resolve().parents[1]),
                        TMPDIR=str(base), HOME=str(base), PYTHONDONTWRITEBYTECODE="1")
        self.target = base / "target"
        self.target.mkdir()
        self.store = Store(self.target)
        self.bundle = base / "bundle"
        self.first = self.target / "dir" / "first"
        self.last = self.target / "last"
        self.journal = self.store.folder / "import-A.json"
        self.src = Store(base)
        (base / "dir").mkdir()
        (base / "dir/first").write_bytes(b"one")
        (base / "last").write_bytes(b"two")
        self.paths = ["dir/first", "last"]
        self.src.start("A", "draft")
        self.card = self.src.checkpoint("A", 1, {}, self.paths)
        export_job(self.src, "A", str(self.bundle), self.paths)

    def interrupt(self, boundary="publish", command="import"):
        result = subprocess.run([sys.executable, "-B", "-c", """
import os, signal, sys
from genesis_core import transfer
from genesis_core.__main__ import main
obj, name = (os, "link") if sys.argv[1]=="link" else (transfer, "_publish")
original = getattr(obj, name)
def kill(*args, **kwargs):
    original(*args, **kwargs)
    os.kill(os.getpid(), signal.SIGKILL)
setattr(obj, name, kill)
sys.exit(main(sys.argv[2:]))
""", boundary, command, str(self.bundle)], cwd=self.target, env=self.env,
                                text=True, capture_output=True, timeout=10)
        self.assertEqual(result.returncode, -signal.SIGKILL, result.stderr)
        self.assertEqual(self.first.read_bytes(), b"one")

    def cli(self, command="recover", success=True, bundle=None):
        result = subprocess.run([sys.executable, "-B", "-m", "genesis_core", command,
                                 str(bundle or self.bundle), "--json"], cwd=self.target,
                                env=self.env, text=True, capture_output=True, timeout=10)
        self.assertEqual(result.returncode, 0 if success else 1, result.stdout + result.stderr)
        data = json.loads(result.stdout)
        self.assertEqual(data["authority"], "none")
        return data

    def verify_recovery(self):
        before = self.first.stat()
        response = self.cli()
        self.assertEqual([e["state"] for e in response["evidence"]], ["current", "current"])
        self.assertEqual(self.store.cards("A"), [self.card])
        self.assertEqual(self.last.read_bytes(), b"two")
        self.assertTrue(os.path.samestat(self.first.stat(), before))
        self.assertEqual(self.first.stat().st_mtime_ns, before.st_mtime_ns)
        self.assertEqual(self.first.stat().st_nlink, 1)
        self.assertFalse(self.journal.exists())
        self.cli(success=False)
        self.assertEqual(self.store.cards("A"), [self.card])

    def test_empty_database_after_first_link(self):
        self.interrupt("link")
        self.assertEqual(self.first.stat().st_nlink, 2)
        self.assertFalse(self.last.exists())
        self.verify_recovery()

    def test_existing_database_and_interrupted_recovery(self):
        old = self.store.start("Z", "preserve")
        self.interrupt()
        self.assertEqual(self.store.cards(), [old])
        self.cli("import", success=False)
        self.interrupt("publish", "recover")
        self.assertEqual(self.store.cards(), [old])
        self.verify_recovery()
        self.assertEqual(self.store.cards(), [self.card, old])

    def test_changed_and_replaced_files_block(self):
        self.interrupt()
        self.first.write_bytes(b"modified")
        self.cli(success=False)
        self.assertEqual(self.first.read_bytes(), b"modified")
        self.first.rename(self.target / "old")
        self.first.write_bytes(b"one")
        self.cli(success=False)
        self.assertFalse(self.last.exists())

    def test_missing_or_damaged_journal_blocks(self):
        self.interrupt()
        self.journal.write_bytes(b"{}")
        self.cli(success=False)
        self.assertEqual(self.journal.read_bytes(), b"{}")
        self.journal.unlink()
        self.cli(success=False)
        self.assertFalse(self.last.exists())

    def test_same_bytes_in_unpublished_target_block(self):
        self.interrupt("link")
        self.last.write_bytes(b"two")
        before = self.last.stat()
        self.cli(success=False)
        self.assertTrue(os.path.samestat(self.last.stat(), before))
        self.assertEqual(self.first.stat().st_nlink, 2)

    def test_different_valid_bundle_or_altered_payload_block(self):
        self.interrupt()
        self.src.checkpoint("A", 2, {"last": "different"})
        other = self.target.parent / "other"
        export_job(self.src, "A", str(other), self.paths)
        self.cli(bundle=other, success=False)
        (self.bundle / "files/last").write_bytes(b"changed")
        self.cli(success=False)
        self.assertFalse(self.last.exists())

    def test_existing_card_blocks(self):
        self.interrupt()
        old = self.store.start("A", "preserve")
        self.cli(success=False)
        self.assertEqual(self.store.cards(), [old])
        self.assertFalse(self.last.exists())

    def test_after_commit_recovery_confirms_without_rewriting(self):
        result = subprocess.run([sys.executable, "-B", "-c", """
import os, signal, sqlite3, sys
from genesis_core.__main__ import main
class ExitOnCommit(sqlite3.Connection):
    def commit(self):
        super().commit()
        os.kill(os.getpid(), signal.SIGKILL)
connect = sqlite3.connect
sqlite3.connect = lambda *args, **kwargs: connect(*args, factory=ExitOnCommit, **kwargs)
sys.exit(main(sys.argv[1:]))
""", "import", str(self.bundle)], cwd=self.target, env=self.env,
                                text=True, capture_output=True, timeout=10)
        self.assertEqual(result.returncode, -signal.SIGKILL, result.stderr)
        self.assertTrue(self.journal.is_file())
        self.assertEqual(self.store.cards(), [self.card])
        db = self.store.database.read_bytes()
        self.verify_recovery()
        self.assertEqual(db, self.store.database.read_bytes())

    def test_recovery_retries_after_failed_link(self):
        from unittest.mock import patch
        from genesis_core.transfer import import_job

        self.interrupt()
        with patch("os.link", side_effect=OSError("full disk")):
            with self.assertRaisesRegex(OSError, "full disk"):
                import_job(self.store, str(self.bundle), recover=True)
        self.assertFalse(self.last.exists())
        self.verify_recovery()

    def test_normal_rollback_preserves_external_edits(self):
        from unittest.mock import patch
        from genesis_core import transfer

        publish = transfer._publish

        def edit_then_fail(root, path, *args):
            if path == ("last",):
                self.first.write_bytes(b"external edit")
                raise OSError("disk full")
            publish(root, path, *args)

        with patch.object(transfer, "_publish", edit_then_fail):
            with self.assertRaises(OSError):
                transfer.import_job(self.store, str(self.bundle))
        self.assertEqual(self.first.read_bytes(), b"external edit")
        self.assertFalse(self.last.exists())

    def test_link_removed_after_interrupt_is_not_recreated(self):
        self.interrupt("link")
        self.first.unlink()
        self.cli(success=False)
        self.assertFalse(self.first.exists())
        self.assertFalse(self.last.exists())
