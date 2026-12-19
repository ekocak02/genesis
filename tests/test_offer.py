"""Opt-in Linux acceptance tests using the real sibling packages and version metadata fixtures."""
import hashlib
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
import zipfile

CORE = Path(__file__).resolve().parents[1]
APP = CORE / "examples" / "offer" / "offer.py"
PYTHON = os.getenv("GENESIS_OFFER_PYTHON")
MODULES = ["cortex", "senses", "hands", "guardian"]
FILES = {"teklif.pdf", "teklif.docx"}


def fingerprint(path):
    info = path.stat()
    return info.st_ino, info.st_ctime_ns, hashlib.sha256(path.read_bytes()).hexdigest()


def snapshot(folder):
    return {p.name: fingerprint(p) for p in folder.iterdir()}


@unittest.skipUnless(PYTHON, "set GENESIS_OFFER_PYTHON to a Python with HANDS document dependencies")
class Offer(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.home = Path(temp.name)
        self.root = self.home / "job"
        self.root.mkdir(mode=0o700)
        self.receiver = self.root / "recipient"
        self.candidate = self.root / "candidate"

    def call(self, *args, code=0, omit=None, core=False, hands_version=None, cortex_version=None):
        roots = [CORE] + [CORE.parent / ("genesis-" + n) for n in MODULES if n != omit]
        if hands_version is not None:
            metadata_root = self.home / ("hands-" + hands_version)
            info = metadata_root / f"genesis_hands-{hands_version}.dist-info"
            info.mkdir(parents=True, exist_ok=True)
            (info / "METADATA").write_text(f"Name: genesis-hands\nVersion: {hands_version}\n")
            roots.insert(0, metadata_root)
        if cortex_version is not None:
            # The stub exposes only the alternate version. A failed grant check
            # must precede any attempt to query Cortex or publish output.
            metadata_root = self.home / ("cortex-" + cortex_version)
            package = metadata_root / "genesis_cortex"
            package.mkdir(parents=True, exist_ok=True)
            (package / "__init__.py").write_text(f"__version__ = {cortex_version!r}\n")
            roots.insert(0, metadata_root)
        env = dict(HOME=str(self.home), TMPDIR=str(self.home), PATH=os.defpath,
                   PYTHONPATH=os.pathsep.join(map(str, roots)), PYTHONNOUSERSITE="1",
                   PYTHONDONTWRITEBYTECODE="1")
        cmd = [PYTHON, "-B", *(["-m", "genesis_core"] if core else [APP]), *args]
        run = subprocess.run(cmd, cwd=self.root, env=env, capture_output=True, text=True, timeout=30)
        self.assertEqual(run.returncode, code, (args, run.stdout, run.stderr))
        return json.loads(run.stdout)

    def pause(self, point="guardian", *options):
        self.call("init", "valid", *options)
        self.call("resume", "valid", "--interrupt", point, code=75)

    def check_receiver(self):
        files = snapshot(self.receiver)
        self.assertEqual(set(files), FILES)
        self.assertEqual({k: item[-1] for k, item in files.items()},
                         {k: item[-1] for k, item in snapshot(self.candidate).items()})
        pdf = subprocess.check_output(["pdftotext", self.receiver / "teklif.pdf", "-"])
        self.assertIn(b"24,00 USD", b" ".join(pdf.split()))
        with zipfile.ZipFile(self.receiver / "teklif.docx") as doc:
            self.assertIn(b"24,00 USD", doc.read("word/document.xml"))
        return files

    def block(self, reason, job="valid", **kwargs):
        reply = self.call("resume", job, code=1, **kwargs)
        self.assertEqual(reply["reason"], reason, reply)
        self.assertTrue(reply["next"])
        self.assertFalse(self.receiver.exists())
        return reply

    def restart(self, point):
        self.pause(point)
        original = snapshot(self.candidate)
        before = self.check_receiver() if point in ("delivery", "receipt") else None
        if before is None:
            self.assertFalse(self.receiver.exists())
        result = self.call("resume", "valid")
        self.assertEqual(result["state"], "delivered")
        self.assertEqual(result["writes"], 1)
        self.assertEqual(result["deliveries"], 1)
        self.assertGreaterEqual(result["checks"], 2 if point == "guardian" else 1)
        files = self.check_receiver()
        if before:
            self.assertEqual(files, before)
        self.assertEqual(self.call("resume", "valid")["deliveries"], 1)
        self.assertEqual(files, self.check_receiver())
        self.assertEqual(original, snapshot(self.candidate))
        self.assertEqual(len(list((self.root / ".hands").glob("work-*"))), 1)

    def test_after_hands(self):
        self.restart("hands")

    def test_after_guardian(self):
        self.restart("guardian")

    def test_after_delivery(self):
        self.restart("delivery")

    def test_existing_receipt(self):
        self.pause("delivery")
        receipt = self.root / "delivery.receipt"
        receipt.write_bytes((self.root / "delivery.intent").read_bytes())
        before = self.check_receiver(), fingerprint(receipt)
        card = self.call("resume", "valid", "--json", core=True)
        for _ in range(2):
            result = self.call("resume", "valid")
            self.assertEqual((result["state"], result["deliveries"]), ("delivered", 1))
            self.assertEqual((self.check_receiver(), fingerprint(receipt)), before)
            current = self.call("resume", "valid", "--json", core=True)
            self.assertEqual(current["revision"], card["revision"] + 1)
            proof = {item["path"]: item["sha256"] for item in current["evidence"]}
            self.assertEqual(proof[receipt.name], hashlib.sha256(receipt.read_bytes()).hexdigest())

    def test_stale_pending(self):
        self.pause("delivery")
        pending = self.root / "host.pending"
        pending.write_bytes(b"{")
        before = self.check_receiver()
        self.assertEqual(self.call("resume", "valid")["deliveries"], 1)
        self.assertEqual(self.check_receiver(), before)
        self.assertEqual(pending.read_bytes(), b"{")

    def test_after_receipt(self):
        self.restart("receipt")

    def test_after_final_checkpoint(self):
        self.pause("checkpoint", "--transport", "padding")
        journal = self.root / "host.json"
        old = json.loads(journal.read_bytes())
        card = self.call("resume", "valid", "--json", core=True)
        self.assertEqual(old["deliveries"], 0)
        self.assertEqual(card["revision"], old["card"]["revision"] + 1)
        before = self.check_receiver(), fingerprint(self.root / "delivery.receipt"), snapshot(self.candidate)
        for _ in range(2):
            result = self.call("resume", "valid")
            self.assertEqual((result["state"], result["deliveries"], result["writes"]), ("delivered", 1, 1))
            self.assertEqual(self.call("resume", "valid", "--json", core=True), card)
            self.assertEqual((self.check_receiver(), fingerprint(self.root / "delivery.receipt"),
                              snapshot(self.candidate)), before)
            current = json.loads(journal.read_bytes())
            self.assertEqual(current["deliveries"], 1)
            self.assertEqual(current["card"], {k: card[k] for k in old["card"]})
            self.assertEqual(current["proof"], {v["path"]: v["sha256"] for v in card["evidence"]})

    def check_final_block(self, reason):
        before = snapshot(self.receiver), fingerprint(self.root / "host.json")
        card = self.call("resume", "valid", "--json", core=True)
        result = self.call("resume", "valid", code=1)
        self.assertEqual((result["reason"], result["deliveries"]), (reason, 0))
        self.assertEqual((snapshot(self.receiver), fingerprint(self.root / "host.json")), before)
        self.assertEqual(self.call("resume", "valid", "--json", core=True), card)

    def alternate_checkpoint(self, *, wrong_reference=False):
        self.pause("receipt")
        old = json.loads((self.root / "host.json").read_bytes())
        paths = set(old["proof"]) | {"delivery.receipt"}
        options = []
        if wrong_reference:
            options += ["--reference", "other-operation"]
        else:
            paths.remove("hands.json")
        for path in sorted(paths):
            options += ["--evidence", path]
        self.call("checkpoint", "valid", "--expect", str(old["card"]["revision"]),
                  "--last", "Recipient files matched the local manifest",
                  "--next", "Inspect recipient. Do not resend.", *options, "--json", core=True)
        self.check_final_block("card mismatch")

    def test_final_checkpoint_changed_reference(self):
        self.alternate_checkpoint(wrong_reference=True)

    def test_final_checkpoint_missing_proof(self):
        self.alternate_checkpoint()

    def test_final_checkpoint_extra_revision(self):
        self.pause("checkpoint")
        card = self.call("resume", "valid", "--json", core=True)
        self.call("checkpoint", "valid", "--expect", str(card["revision"]), "--last", card["last"],
                  "--json", core=True)
        self.check_final_block("card mismatch")

    def test_final_checkpoint_changed_recipient(self):
        self.pause("checkpoint")
        (self.receiver / "teklif.pdf").write_bytes(b"other")
        self.check_final_block("delivery uncertain")

    def test_abandoned_dispatch_update(self):
        self.pause("pending")
        pending, = self.root.glob("host.*.pending")
        self.assertIsNone(json.loads((self.root / "host.json").read_bytes())["dispatch"])
        self.assertTrue(json.loads(pending.read_bytes())["dispatch"])
        self.assertFalse((self.root / "delivery.intent").exists())
        self.assertFalse(self.receiver.exists())
        self.assertEqual(self.call("resume", "valid")["deliveries"], 1)
        self.check_receiver()

    def check_unpublished(self, point):
        self.pause(point)
        for _ in range(2):
            self.assertEqual(self.block("delivery uncertain")["deliveries"], 0)
            self.assertEqual((self.root / "delivery.intent").exists(), point == "intent")
            self.assertFalse((self.root / "delivery.receipt").exists())

    def test_after_dispatch(self):
        self.check_unpublished("dispatch")

    def test_after_intent(self):
        self.check_unpublished("intent")

    def test_conflicting_receipt(self):
        self.pause("receipt")
        receipt = self.root / "delivery.receipt"
        intent = json.loads(receipt.read_bytes())
        report = json.loads((self.root / "verification-1.json").read_bytes())["report"]
        self.assertEqual(intent["destination"], "recipient")
        for name in ("run_id", "binding", "contract_hash"):
            self.assertEqual(intent[name], report[name])
        intent["run_id"] = "another-run"
        wrong = json.dumps(intent, sort_keys=True, separators=(",", ":")).encode()
        receipt.write_bytes(wrong)
        before = self.check_receiver()
        card = self.call("resume", "valid", "--json", core=True)
        result = self.call("resume", "valid", code=1)
        self.assertEqual((result["reason"], result["deliveries"]), ("delivery uncertain", 0))
        self.assertEqual(self.check_receiver(), before)
        self.assertEqual(receipt.read_bytes(), wrong)
        self.assertEqual(self.call("resume", "valid", "--json", core=True), card)

    def test_receipt_with_changed_recipient(self):
        self.pause("receipt")
        (self.receiver / "teklif.pdf").write_bytes(b"changed")
        before = snapshot(self.receiver)
        result = self.call("resume", "valid", code=1)
        self.assertEqual((result["reason"], result["deliveries"]), ("delivery uncertain", 0))
        self.assertEqual(snapshot(self.receiver), before)

    def test_no_replay_on_ambiguous_delivery(self):
        self.pause("delivery")
        self.receiver.rename(self.home / "moved")
        self.block("delivery uncertain")

    def test_rejected_price_stays_rejected(self):
        self.call("init", "low")
        for _ in range(2):
            self.assertEqual(self.block("margin below 30%", "low")["state"], "rejected")
        self.assertIn("21.00", (self.root / "prices.csv").read_text())
        self.assertFalse((self.root / "repair.used").exists())

    def test_revoked(self):
        self.pause()
        (self.root / "grant.json").unlink()
        self.block("permission missing or stale")

    def test_source(self):
        self.pause()
        (self.root / "prices.csv").write_text("different")
        self.block("source changed")

    def test_generation(self):
        self.pause()
        path = self.root / "prices.csv"
        path.write_bytes(path.read_bytes())
        self.block("source changed")

    def test_checks_on_new_process(self):
        self.pause()
        self.block("module unavailable", omit="guardian")
        self.block("wrong job", job="low")
        self.assertEqual(self.call("resume", "valid")["state"], "delivered")

    def test_unsupported_hands_version(self):
        result = self.call("init", "valid", code=1, hands_version="0.1.2")
        self.assertEqual(result["reason"], "module version mismatch")
        self.assertFalse((self.root / "grant.json").exists())

    def test_grant_binds_exact_supported_hands_version(self):
        result = self.call("init", "valid", hands_version="0.1.0")
        self.assertEqual(result["versions"]["hands"], "0.1.0")
        grant = json.loads((self.root / "grant.json").read_bytes())
        self.assertEqual(grant["versions"], result["versions"])
        self.block("permission missing or stale", hands_version="0.1.1")
        self.assertEqual(self.call("resume", "valid", hands_version="0.1.0")["state"], "delivered")
        self.check_receiver()

    def test_unsupported_cortex_version(self):
        result = self.call("init", "valid", code=1, cortex_version="0.3.1")
        self.assertEqual(result["reason"], "module version mismatch")
        self.assertFalse((self.root / "grant.json").exists())
        self.assertFalse(self.receiver.exists())

    def test_grant_binds_exact_supported_cortex_version(self):
        result = self.call("init", "valid")
        version = result["versions"]["cortex"]
        self.assertIn(version, ("0.2.0", "0.3.0"))
        grant = (self.root / "grant.json").read_bytes()
        self.assertEqual(json.loads(grant)["versions"], result["versions"])
        journal = (self.root / "host.json").read_bytes()
        alternate = "0.3.0" if version == "0.2.0" else "0.2.0"
        self.block("permission missing or stale", cortex_version=alternate)
        self.assertEqual((self.root / "grant.json").read_bytes(), grant)
        self.assertEqual((self.root / "host.json").read_bytes(), journal)
        self.assertFalse(self.candidate.exists())
        self.assertEqual(self.call("resume", "valid")["state"], "delivered")
        self.check_receiver()

    def test_output(self):
        self.pause()
        (self.candidate / "teklif.docx").write_text("other job")
        self.block("candidate changed")

    def test_evidence(self):
        self.pause()
        (self.root / "observations.json").unlink()
        self.block("evidence missing or changed")

    def test_prior_grant(self):
        self.pause()
        path = self.root / "grant.json"
        grant = json.loads(path.read_bytes())
        grant["operation"] = "old"
        path.write_text(json.dumps(grant))
        self.block("permission missing or stale")

    def test_other_job_evidence(self):
        self.pause()
        other = self.home / "second"
        other.mkdir(mode=0o700)
        self.root, original = other, self.root
        self.call("init", "low")
        self.root = original
        (self.root / "observations.json").write_bytes((other / "observations.json").read_bytes())
        self.block("evidence missing or changed")

    def test_truncated_observation(self):
        self.pause()
        evidence = self.root / "observations.json"
        data = json.loads(evidence.read_bytes())
        data["extract"]["truncated"] = True
        evidence.write_text(json.dumps(data))
        self.block("evidence missing or changed")

    def test_corrupt_status(self):
        self.pause("hands")
        (self.root / ".hands").rename(self.home / "archived")
        before = snapshot(self.candidate)
        self.block("candidate changed")
        self.assertEqual(before, snapshot(self.candidate))

    def test_conflicting_target(self):
        self.pause()
        self.receiver.symlink_to(self.home)
        result = self.call("resume", "valid", code=1)
        self.assertEqual(result["reason"], "delivery uncertain")
        self.assertFalse(any((self.home / name).exists() for name in FILES))

    def test_lost_core(self):
        self.pause()
        (self.root / ".genesis").rename(self.home / "archived")
        self.block("card mismatch")
        self.assertFalse((self.root / ".genesis").exists())

    def test_mismatched_delivery(self):
        self.pause("delivery")
        (self.receiver / "teklif.docx").write_bytes(b"unknown")
        before = snapshot(self.receiver)
        result = self.call("resume", "valid", code=1)
        self.assertEqual(result["reason"], "delivery uncertain")
        self.assertEqual(snapshot(self.receiver), before)

    def test_no_repair_reset(self):
        self.call("init", "valid", "--transport", "persistent")
        self.assertEqual(self.block("technical repair failed")["repairs"], 1)
        (self.root / "repair.used").unlink()
        self.block("evidence missing or changed")
        self.assertFalse((self.root / "repair.used").exists())

    def test_missing_delivery_intent(self):
        self.pause("delivery")
        (self.root / "delivery.intent").unlink()
        self.receiver.rename(self.home / "moved")
        self.block("delivery uncertain")

    def test_missing_status_and_candidate(self):
        self.pause("hands")
        (self.root / ".hands").rename(self.home / "archived")
        self.candidate.rename(self.home / "original")
        self.block("candidate changed")
        self.assertFalse(self.candidate.exists())

    def test_damaged_host_journal(self):
        self.pause()
        path = self.root / "host.json"
        state = json.loads(path.read_bytes())
        del state["proof"]["observations.json"]
        path.write_text(json.dumps(state))
        self.block("evidence missing or changed")

    def test_terminal_fault_is_visible_and_stable(self):
        self.call("init", "valid", "--transport", "persistent")
        self.assertEqual(self.block("technical repair failed")["state"], "fault")
        card = self.call("resume", "valid", "--json", core=True)
        self.assertIn("repair", card["blocker"])
        self.assertEqual(self.block("technical repair failed")["checks"], 1)
        self.assertEqual(self.call("resume", "valid", "--json", core=True), card)

    def test_rolled_back_started(self):
        self.pause("hands")
        path = self.root / "host.json"
        state = json.loads(path.read_bytes())
        state["started"] = False
        path.write_text(json.dumps(state))
        self.block("evidence missing or changed")

    def test_non_object_journal(self):
        self.pause("hands")
        (self.root / "host.json").write_text("[]")
        self.block("evidence missing or changed")

    def test_false_success(self):
        self.pause()
        card = self.call("resume", "valid", "--json", core=True)
        self.call("checkpoint", "valid", "--expect", str(card["revision"]), "--last", "ACCEPT",
                  "--json", core=True)
        self.block("card mismatch")

    def test_repair_once(self):
        self.pause("guardian", "--transport", "padding")
        self.assertEqual(self.call("resume", "valid")["repairs"], 1)
        self.check_receiver()

    def test_failed_repair(self):
        self.call("init", "valid", "--transport", "persistent")
        for _ in range(2):
            self.assertEqual(self.block("technical repair failed")["repairs"], 1)


if __name__ == "__main__":
    unittest.main()
