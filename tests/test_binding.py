from contextlib import contextmanager
import hashlib
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from genesis_core.handoff import Binding
from genesis_core.store import Store


class BindingTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.file = self.root / "alpha/order.txt"
        self.file.parent.mkdir()
        self.file.write_bytes(b"sample")
        self.store = Store(self.root)
        self.original = self.store.start("selected", "Check")
        self.store.start("other", "Check")
        self.args = (self.root, "selected", "alpha", "alpha/order.txt",
                     hashlib.sha256(b"sample").hexdigest())
        self.first = Binding.pin(*self.args)

    def save(self, binding):
        return binding.checkpoint({"action": "checkpoint"}, reference="alias",
                                  last="Opened", blocker="Review", next_step="Verify")

    def test_private_round_trip_and_replay(self):
        initial = self.first.dump()
        b = self.save(Binding.restore(self.root, initial))
        restored = Binding.restore(self.root, json.loads(json.dumps(b.dump())))
        self.assertEqual(restored.read(), b"sample")
        self.assertEqual(restored.view(), dict(goal="Check", last="Opened", blocker="Review",
                         next="Verify", reference="alias", evidence_state="current", authority="none"))
        self.assertEqual(self.store.cards("other")[0]["revision"], 1)
        with self.assertRaises(ValueError):
            Binding.restore(self.root, initial)
        for key in b.dump():
            with self.subTest(key=key), self.assertRaises(ValueError):
                Binding.restore(self.root, {**b.dump(), key: False})

    def test_changed_before_commit_rolls_back(self):
        transaction = Store.transaction
        updates = []

        def after_update(sql):
            if sql.startswith("UPDATE jobs"):
                updates.append(sql)
                self.file.write_bytes(b"substituted")

        @contextmanager
        def watch(store):
            with transaction(store) as connection:
                connection.set_trace_callback(after_update)
                yield connection

        with patch.object(Store, "transaction", watch), self.assertRaises(ValueError):
            self.save(self.first)
        self.assertEqual(len(updates), 1)
        self.assertEqual(self.store.cards("selected"), [self.original])

    def test_missing_evidence_and_record_have_different_decisions(self):
        b = self.save(self.first)
        self.file.unlink()
        signal = dict(action="hold", reference="alias", reason="changed_evidence", challenge="fresh")
        self.assertEqual(b.decide(signal, challenge="fresh"), "hold")
        with self.assertRaises(ValueError):
            b.read()
        self.store.folder.rename(self.root / "saved")
        b = Binding.restore(self.root, b.dump())
        self.assertIsNone(b.view()["reference"])
        signal.update(action="missing", reference=None, reason="missing_record")
        self.assertEqual(b.decide(signal, challenge="fresh"), "missing")
        self.assertFalse(self.store.folder.exists())

    def test_moved_workspace_rejected_even_with_original_inode(self):
        saved = self.save(self.first).dump()
        moved = self.root / "moved"
        workspace = self.root / "workspace"
        workspace.mkdir()
        self.file.parent.rename(workspace / "alpha")
        self.store.folder.rename(workspace / ".genesis")
        binding = Binding.pin(workspace, *self.args[1:])
        workspace.rename(moved)
        with self.assertRaises(ValueError):
            Binding.restore(moved, binding.dump())
        with self.assertRaises(ValueError):
            Binding.restore(moved, saved)
