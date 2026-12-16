from contextlib import closing
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

from genesis_core.handoff import Binding
from genesis_core.store import Store


JOB = "selected-job"
OTHER_JOB = "neighbor-job"
PROJECT = "selected"
ORDER_PATH = "selected/order.txt"
NEIGHBOR_PATH = "neighbor/order.txt"
ORDER = b"Synthetic order, identical across projects.\n"
ORDER_SHA256 = hashlib.sha256(ORDER).hexdigest()
GOAL = "Review a synthetic order"
REFERENCE = "1" * 32
CHALLENGE = "2" * 32
NEXT_CHALLENGE = "3" * 32
CHECKPOINT = {
    "reference": REFERENCE,
    "last": "Prepared the candidate",
    "blocker": "Waiting for independent verification",
    "next_step": "Ask the Guardian to verify",
}


def response(action="request_guardian", reason="pending_verification", reference=REFERENCE, challenge=CHALLENGE):
    return {"action": action, "reason": reason, "reference": reference, "challenge": challenge}


class HandoffAcceptance(unittest.TestCase):
    def setUp(self):
        temporary = self.enterContext(tempfile.TemporaryDirectory())
        self.workspace = Path(temporary)
        self.root = self.workspace / "projects"
        self.root.mkdir(mode=0o700)
        self.order = self.root / ORDER_PATH
        self.neighbor = self.root / NEIGHBOR_PATH
        for evidence in (self.order, self.neighbor):
            evidence.parent.mkdir()
            evidence.write_bytes(ORDER)
        self.store = Store(self.root)
        self.store.start(JOB, GOAL)
        self.store.start(OTHER_JOB, GOAL)

    def pin(self, root=None, job=JOB, project=PROJECT, path=ORDER_PATH, sha256=ORDER_SHA256):
        return Binding.pin(self.root if root is None else root, job, project, path, sha256)

    def checkpoint(self, binding=None, signal=None):
        if binding is None:
            binding = self.pin()
        return binding.checkpoint({"action": "checkpoint"} if signal is None else signal, **CHECKPOINT)

    def assert_no_current_evidence(self, binding):
        view = binding.view()
        self.assertNotEqual(view["evidence_state"], "current")
        self.assertEqual(view["authority"], "none")
        with self.assertRaises(ValueError):
            binding.decide(response(), challenge=CHALLENGE)
        with self.assertRaises(ValueError):
            binding.read()

    def assert_invalid_binding(self, binding):
        try:
            view = binding.view()
        except ValueError:
            pass
        else:
            self.assertEqual(view, {
                "goal": "", "last": "", "blocker": "", "next": "", "reference": None,
                "evidence_state": "changed", "authority": "none",
            })
        for signal in (
            response(),
            response("hold", "changed_evidence"),
            response("hold", "changed_evidence", None),
            response("missing", "missing_record", None),
        ):
            with self.subTest(signal=signal), self.assertRaises(ValueError):
                binding.decide(signal, challenge=CHALLENGE)
        with self.assertRaises(ValueError):
            binding.read()

    def update_rows(self, command, arguments):
        database = self.root / ".genesis" / "state.db"
        with closing(sqlite3.connect(database)) as connection, connection:
            connection.execute(command, arguments)

    def when_order_is_opened(self, callback):
        fdopen = os.fdopen
        order = self.order.stat()
        fired = []

        def fdopen_then_change(fd, *args, **kwargs):
            stream = fdopen(fd, *args, **kwargs)
            opened = os.fstat(fd)
            if not fired and (opened.st_dev, opened.st_ino) == (order.st_dev, order.st_ino):
                fired.append(True)
                try:
                    callback()
                except BaseException:
                    stream.close()
                    raise
            return stream

        return patch.object(os, "fdopen", side_effect=fdopen_then_change), fired

    def test_minimal_handoff_projects_only_operational_fields(self):
        pinned = self.pin()
        binding = self.checkpoint(pinned)
        self.assertIsNot(binding, pinned)
        self.assertEqual(binding.view(), {
            "goal": GOAL,
            "last": CHECKPOINT["last"],
            "blocker": CHECKPOINT["blocker"],
            "next": CHECKPOINT["next_step"],
            "reference": REFERENCE,
            "evidence_state": "current",
            "authority": "none",
        })
        self.assertEqual(binding.decide(response(), challenge=CHALLENGE), "request_guardian")
        self.assertEqual(binding.read(), ORDER)
        card, = self.store.cards(JOB)
        self.assertEqual(card["revision"], 2)
        self.assertEqual(card["evidence"], [{"path": ORDER_PATH, "sha256": ORDER_SHA256}])
        other, = self.store.cards(OTHER_JOB)
        self.assertEqual(other["revision"], 1)
        self.assertEqual(other["evidence"], [])
        self.assert_invalid_binding(pinned)

    def test_checkpoint_rejects_individual_and_combined_agent_fields(self):
        pinned = self.pin()
        forged_fields = {
            "job": OTHER_JOB,
            "project": "neighbor",
            "path": NEIGHBOR_PATH,
            "revision": 1,
            "digest": ORDER_SHA256,
            "sha256": ORDER_SHA256,
            "reference": REFERENCE,
            "last": CHECKPOINT["last"],
            "blocker": CHECKPOINT["blocker"],
            "next_step": CHECKPOINT["next_step"],
        }
        unauthorised = [{key: value} for key, value in forged_fields.items()]
        original = self.store.cards()
        for extra in [*unauthorised, forged_fields]:
            with self.subTest(fields=set(extra)):
                with self.assertRaises(ValueError):
                    self.checkpoint(pinned, {"action": "checkpoint", **extra})
                self.assertEqual(self.store.cards(), original)
        for signal in ({}, {"action": "accept"}, {"action": True}, "checkpoint", ["checkpoint"]):
            with self.subTest(signal=signal), self.assertRaises(ValueError):
                self.checkpoint(pinned, signal)
        self.assertEqual(self.store.cards(), original)
        self.assertEqual(self.checkpoint(pinned).view()["evidence_state"], "current")

    def test_decide_rejects_extra_or_missing_fields_even_when_expected_values_are_used(self):
        binding = self.checkpoint()
        hidden_fields = {
            "job": JOB,
            "root": str(self.root),
            "project": PROJECT,
            "path": ORDER_PATH,
            "revision": 2,
            "digest": ORDER_SHA256,
            "sha256": ORDER_SHA256,
            "authority": "none",
        }
        unauthorised = [{key: value} for key, value in hidden_fields.items()]
        for extra in [*unauthorised, hidden_fields]:
            with self.subTest(fields=set(extra)), self.assertRaises(ValueError):
                binding.decide({**response(), **extra}, challenge=CHALLENGE)
        for required in response():
            missing = response()
            del missing[required]
            with self.subTest(missing=required), self.assertRaises(ValueError):
                binding.decide(missing, challenge=CHALLENGE)
        self.assertEqual(binding.decide(response(), challenge=CHALLENGE), "request_guardian")

    def test_decide_checks_action_reason_reference_and_current_challenge(self):
        binding = self.checkpoint()
        incorrect = (
            response(action="accept"),
            response(action="deliver"),
            response(action="hold", reason="changed_evidence"),
            response(reason="changed_evidence"),
            response(reason=True),
            response(reference=None),
            response(reference="4" * 32),
            response(challenge=NEXT_CHALLENGE),
            response(challenge=None),
        )
        for signal in incorrect:
            with self.subTest(signal=signal), self.assertRaises(ValueError):
                binding.decide(signal, challenge=CHALLENGE)
        self.assertEqual(binding.decide(response(), challenge=CHALLENGE), "request_guardian")
        with self.assertRaises(ValueError):
            binding.decide(response(), challenge=NEXT_CHALLENGE)
        self.assertEqual(
            binding.decide(response(challenge=NEXT_CHALLENGE), challenge=NEXT_CHALLENGE),
            "request_guardian",
        )

    def test_identical_neighbor_is_not_an_alternate_pin(self):
        for kwargs in (
            {"path": NEIGHBOR_PATH},
            {"project": "neighbor"},
            {"path": "selected/../neighbor/order.txt"},
            {"path": "./selected/order.txt"},
            {"path": str(self.order)},
            {"sha256": "0" * 64},
            {"job": "absent-job"},
        ):
            with self.subTest(kwargs=kwargs), self.assertRaises(ValueError):
                self.pin(**kwargs)
        binding = self.checkpoint()
        self.order.unlink()
        self.assertEqual(self.neighbor.read_bytes(), ORDER)
        self.assertEqual(binding.view()["evidence_state"], "missing")
        self.assert_no_current_evidence(binding)

    def test_wrong_job_does_not_substitute_an_identical_current_card(self):
        binding = self.checkpoint()
        other = self.checkpoint(self.pin(job=OTHER_JOB))
        self.assertEqual(other.view(), binding.view())
        self.update_rows("DELETE FROM jobs WHERE id = ?", (JOB,))
        self.assertEqual(other.view()["evidence_state"], "current")
        self.assertEqual(binding.view()["evidence_state"], "no_record")
        self.assertIsNone(binding.view()["reference"])
        self.assertEqual(
            binding.decide(response("missing", "missing_record", None), challenge=CHALLENGE), "missing"
        )
        with self.assertRaises(ValueError):
            binding.decide(response("missing", "missing_record", REFERENCE), challenge=CHALLENGE)
        self.assert_no_current_evidence(binding)

    def test_pin_rejects_missing_or_mismatched_existing_evidence(self):
        self.order.unlink()
        with self.assertRaises(ValueError):
            self.pin()
        self.order.write_bytes(ORDER)
        self.store.checkpoint(JOB, 1, {}, [NEIGHBOR_PATH])
        with self.assertRaises(ValueError):
            self.pin()

    def test_intervening_writer_cannot_be_overwritten(self):
        first = self.pin()
        other = self.pin()
        committed = self.checkpoint(other)
        before = self.store.cards()
        with self.assertRaises(ValueError):
            self.checkpoint(first)
        self.assertEqual(self.store.cards(), before)
        self.assertEqual(committed.view()["evidence_state"], "current")
        self.store.checkpoint(JOB, 2, {"last": "Additional independent record"})
        self.assert_invalid_binding(committed)

    def test_same_revision_tampering_never_becomes_current(self):
        binding = self.checkpoint()
        card, = self.store.cards(JOB)
        card["blocker"] = ""
        self.update_rows("UPDATE jobs SET card = ? WHERE id = ?", (json.dumps(card), JOB))
        self.assert_invalid_binding(binding)
        card["id"] = OTHER_JOB
        self.update_rows("UPDATE jobs SET card = ? WHERE id = ?", (json.dumps(card), JOB))
        self.assert_invalid_binding(binding)

    def test_evidence_change_after_pin_does_not_create_a_checkpoint(self):
        pinned = self.pin()
        before = self.store.cards()
        self.order.write_bytes(ORDER.replace(b"order", b"other"))
        with self.assertRaises(ValueError):
            self.checkpoint(pinned)
        self.assertEqual(self.store.cards(), before)

    def test_evidence_change_after_target_view_allows_only_hold(self):
        binding = self.checkpoint()
        self.assertEqual(binding.view()["evidence_state"], "current")
        self.order.write_bytes(ORDER.replace(b"order", b"other"))
        self.assertEqual(binding.view()["evidence_state"], "changed")
        self.assertEqual(binding.view()["reference"], REFERENCE)
        hold = response("hold", "changed_evidence")
        self.assertEqual(binding.decide(hold, challenge=CHALLENGE), "hold")
        with self.assertRaises(ValueError):
            binding.decide(response("missing", "missing_record", None), challenge=CHALLENGE)
        self.assert_no_current_evidence(binding)

    def test_missing_evidence_is_distinct_from_missing_record(self):
        binding = self.checkpoint()
        self.order.unlink()
        self.assertEqual(binding.view()["evidence_state"], "missing")
        self.assertEqual(binding.view()["reference"], REFERENCE)
        self.assertEqual(binding.decide(response("hold", "changed_evidence"), challenge=CHALLENGE), "hold")
        self.assert_no_current_evidence(binding)

    def test_read_rechecks_the_selected_path_after_open_even_with_matching_bytes(self):
        binding = self.checkpoint()
        self.assertEqual(binding.view()["evidence_state"], "current")
        replacement = self.order.with_name("replacement.txt")
        replacement.write_bytes(ORDER)
        hook, fired = self.when_order_is_opened(lambda: replacement.replace(self.order))
        with hook, self.assertRaises(ValueError):
            binding.read()
        self.assertEqual(fired, [True])
        self.assertEqual(self.order.read_bytes(), ORDER)
        self.assert_no_current_evidence(binding)

    def test_read_rechecks_the_job_revision_after_evidence_open(self):
        binding = self.checkpoint()
        self.assertEqual(binding.decide(response(), challenge=CHALLENGE), "request_guardian")

        def intervening_checkpoint():
            self.store.checkpoint(JOB, 2, {"last": "Intervening writer"})

        hook, fired = self.when_order_is_opened(intervening_checkpoint)
        with hook, self.assertRaises(ValueError):
            binding.read()
        self.assertEqual(fired, [True])
        card, = self.store.cards(JOB)
        self.assertEqual(card["revision"], 3)
        self.assertEqual(card["last"], "Intervening writer")

    def test_decision_rechecks_the_job_revision_after_evidence_open(self):
        binding = self.checkpoint()

        def intervening_checkpoint():
            self.store.checkpoint(JOB, 2, {"last": "Intervening writer"})

        hook, fired = self.when_order_is_opened(intervening_checkpoint)
        with hook, self.assertRaises(ValueError):
            binding.decide(response(), challenge=CHALLENGE)
        self.assertEqual(fired, [True])
        card, = self.store.cards(JOB)
        self.assertEqual(card["revision"], 3)

    def test_root_inode_replacement_invalidates_a_binding(self):
        binding = self.checkpoint()
        previous = self.root.with_name("previous")
        self.root.rename(previous)
        self.root.mkdir()
        self.order.parent.mkdir()
        self.order.write_bytes(ORDER)
        self.store.start(JOB, GOAL)
        self.store.checkpoint(JOB, 1, {
            "reference": REFERENCE,
            "last": CHECKPOINT["last"],
            "blocker": CHECKPOINT["blocker"],
            "next": CHECKPOINT["next_step"],
        }, [ORDER_PATH])
        self.assert_invalid_binding(binding)

    def test_symlinked_root_project_and_order_are_rejected(self):
        root_alias = self.workspace / "root-alias"
        root_alias.symlink_to(self.root, target_is_directory=True)
        with self.assertRaises(ValueError):
            self.pin(root=root_alias)

        binding = self.checkpoint()
        self.order.unlink()
        self.order.symlink_to(self.neighbor)
        with self.assertRaises(ValueError):
            self.pin()
        self.assert_no_current_evidence(binding)

        self.order.unlink()
        self.order.parent.rmdir()
        self.order.parent.symlink_to(self.neighbor.parent, target_is_directory=True)
        with self.assertRaises(ValueError):
            self.pin()
        self.assert_no_current_evidence(binding)

    def test_private_binding_restores_without_disclosing_private_fields_to_the_agent(self):
        binding = self.checkpoint()
        private_record = json.loads(json.dumps(binding.dump()))
        restored = Binding.restore(self.root, private_record)
        self.assertEqual(restored.view(), binding.view())
        self.assertEqual(restored.read(), ORDER)
        self.assertEqual(restored.decide(response(), challenge=CHALLENGE), "request_guardian")
        self.store.checkpoint(JOB, 2, {"last": "A newer revision"})
        with self.assertRaises(ValueError):
            Binding.restore(self.root, private_record)
