import hashlib
import json
import os
from pathlib import Path
import select
import stat
import subprocess
import sys
import tempfile
import unittest

from genesis_core.store import Store


SOURCE = Path(__file__).resolve().parents[1]
DEMO = SOURCE / "examples/handoff/handoff.py"
ORDER = b"synthetic evidence\n"


class HandoffDemoTests(unittest.TestCase):
    def setUp(self):
        self.run_dir = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.work = self.run_dir / "work"
        self.private = self.run_dir / "private"
        self.profile = self.run_dir / "profile"
        self.work.mkdir()
        self.private.mkdir(mode=0o700)
        self.profile.mkdir(mode=0o700)
        self.evidence = self.work / "project/order.txt"
        self.evidence.parent.mkdir()
        self.evidence.write_bytes(ORDER)
        self.store = Store(self.work)
        self.store.start("order-17", "Verify the sample order", "", "Read the order")
        self.store.start("order-18", "Verify the sample order", "", "Read the order")
        self.command = [
            sys.executable, "-P", str(DEMO), "--root", str(self.work), "--private-state", str(self.private),
        ]
        self.env = {"HOME": str(self.profile), "PATH": os.defpath, "PYTHONPATH": str(SOURCE), "PYTHONDONTWRITEBYTECODE": "1"}
        self.binding_file = self.private / "binding.json"

    def checkpoint(self, signal, succeeds=True):
        result = subprocess.run(
            [*self.command, "checkpoint", "--job", "order-17", "--project", "project",
             "--evidence", "project/order.txt", "--sha256", hashlib.sha256(ORDER).hexdigest(),
             "--reference", "sample-17", "--last", "Read the sample order",
             "--blocker", "Waiting for evidence verification", "--next", "Request Guardian verification"],
            cwd=self.run_dir, env=self.env, input=json.dumps(signal) + "\n", text=True, capture_output=True, timeout=10,
        )
        self.assertEqual(result.returncode == 0, succeeds, result.stdout + result.stderr)
        self.assertEqual(result.stderr, "")
        return json.loads(result.stdout)

    def resume(self):
        process = subprocess.Popen(
            [*self.command, "resume"], cwd=self.run_dir, env=self.env,
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
        )
        self.addCleanup(process.stderr.close)
        self.addCleanup(process.stdout.close)
        self.addCleanup(process.stdin.close)
        self.addCleanup(self.stop, process)
        self.assertTrue(select.select([process.stdout], [], [], 10)[0], "Resume did not emit its first JSON object")
        output = process.stdout.readline()
        self.assertTrue(output, process.stderr.read() if process.poll() is not None else "No JSON reply")
        return process, json.loads(output)

    @staticmethod
    def stop(process):
        if process.poll() is None:
            process.kill()
        process.wait(timeout=10)

    def reply(self, process, signal, succeeds=True):
        stdout, stderr = process.communicate(json.dumps(signal) + "\n", timeout=10)
        self.assertEqual(process.returncode == 0, succeeds, stdout + stderr)
        self.assertEqual(stderr, "")
        return json.loads(stdout)

    def test_two_processes_expose_only_view_and_challenge_and_verify_exact_evidence(self):
        self.assertEqual(self.checkpoint({"action": "checkpoint"}), {"checkpointed": True, "authority": "none"})
        self.assertEqual(stat.S_IMODE(self.binding_file.stat().st_mode), 0o600)
        self.assertEqual(self.store.cards("order-17")[0]["revision"], 2)
        self.assertEqual(self.store.cards("order-18")[0]["revision"], 1)
        pinned_bytes = self.binding_file.read_bytes()
        process, envelope = self.resume()
        self.assertEqual(set(envelope), {"view", "challenge"})
        self.assertEqual(envelope["view"], {
            "goal": "Verify the sample order", "last": "Read the sample order",
            "blocker": "Waiting for evidence verification", "next": "Request Guardian verification",
            "reference": "sample-17", "evidence_state": "current", "authority": "none",
        })
        self.assertEqual(self.reply(process, {
            "action": "request_guardian", "reason": "pending_verification", "reference": "sample-17",
            "challenge": envelope["challenge"],
        }), {"decision": "request_guardian", "verified_bytes": len(ORDER), "authority": "none"})
        self.assertEqual(self.binding_file.read_bytes(), pinned_bytes)

    def test_agent_cannot_supply_checkpoint_binding_fields_or_replace_private_state(self):
        result = self.checkpoint({"action": "checkpoint", "job": "order-18"}, succeeds=False)
        self.assertEqual(set(result), {"error", "authority"})
        self.assertFalse(self.binding_file.exists())
        self.assertEqual(self.store.cards("order-17")[0]["revision"], 1)
        self.assertEqual(self.store.cards("order-18")[0]["revision"], 1)

        self.checkpoint({"action": "checkpoint"})
        before = self.binding_file.read_bytes()
        self.checkpoint({"action": "checkpoint"}, succeeds=False)
        self.assertEqual(self.store.cards("order-17")[0]["revision"], 2)
        self.assertEqual(self.binding_file.read_bytes(), before)

    def test_changed_evidence_is_presented_as_hold_and_never_read_for_verification(self):
        self.checkpoint({"action": "checkpoint"})
        self.evidence.write_bytes(b"changed")
        process, envelope = self.resume()
        self.assertEqual(envelope["view"]["evidence_state"], "changed")
        self.assertEqual(self.reply(process, {
            "action": "hold", "reason": "changed_evidence", "reference": "sample-17", "challenge": envelope["challenge"],
        }), {"decision": "hold", "authority": "none"})

    def test_evidence_changed_after_rendering_stops_a_guardian_request(self):
        self.checkpoint({"action": "checkpoint"})
        process, envelope = self.resume()
        self.evidence.write_bytes(b"changed after view")
        result = self.reply(process, {
            "action": "request_guardian", "reason": "pending_verification", "reference": "sample-17",
            "challenge": envelope["challenge"],
        }, succeeds=False)
        self.assertEqual(set(result), {"error", "authority"})
        self.assertEqual(result["authority"], "none")

    def test_private_handoff_state_requires_owner_only_access(self):
        self.private.chmod(0o755)
        result = self.checkpoint({"action": "checkpoint"}, succeeds=False)
        self.assertEqual(result["authority"], "none")
        self.assertFalse(self.binding_file.exists())
        self.assertEqual(self.store.cards("order-17")[0]["revision"], 1)

    def test_owner_state_cannot_be_placed_in_the_agent_workspace(self):
        in_project = self.work / "in-project"
        in_project.mkdir(mode=0o700)
        self.command[self.command.index("--private-state") + 1] = str(in_project)
        result = self.checkpoint({"action": "checkpoint"}, succeeds=False)
        self.assertEqual(result["authority"], "none")
        self.assertEqual(list(in_project.iterdir()), [])
        self.assertEqual(self.store.cards("order-17")[0]["revision"], 1)


if __name__ == "__main__":
    unittest.main()
