import copy
import tempfile
import unittest
from pathlib import Path

from scripts import check_profile as profile


class Profile(unittest.TestCase):
    def test_pin_rejects_drift_and_dirty_checkout(self):
        report = {"distributions": {"core": {"dirty": False, "head": "a" * 40,
                                              "wheel_sha256": "b" * 64}},
                  "profiles": {"offer": {"required": ["one"]}}}
        pinned = copy.deepcopy(report)
        profile.verify(report, pinned)
        for field in ("head", "wheel_sha256"):
            changed = copy.deepcopy(report)
            changed["distributions"]["core"][field] = "changed"
            with self.assertRaises(ValueError):
                profile.verify(changed, pinned)
        report["profiles"]["offer"]["required"] = ["other"]
        with self.assertRaises(ValueError):
            profile.verify(report, pinned)
        pinned["distributions"]["core"]["dirty"] = True
        with self.assertRaises(ValueError):
            profile.verify(pinned, pinned)

    def test_read_names_without_importing_gate(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "gate.py"
            path.write_text("raise RuntimeError\nIDS = ('case.one', 'case.two')")
            self.assertEqual(profile.cases(path, "IDS", 2), ["case.one", "case.two"])
            for ids in ("('case.one',)", "('case.one', 'case.one')", "('case.one', '')"):
                path.write_text("IDS = " + ids)
                with self.assertRaises(ValueError):
                    profile.cases(path, "IDS", 2)

    def test_discovery_does_not_accept_unmatched_launcher(self):
        entry = dict(name="hands", status="compatible", version="1", expected_version="1",
                     cli_status="matched", cli_path="/bin/genesis-hands")
        doctor = dict(cli=dict(status="matched", version="1", path="/bin/genesis"),
                      modules=[entry], python=dict(supported=True))
        versions = {"hands": "1", "core": "1"}
        profile.catalog(doctor, [entry], versions, Path("/bin"))
        entry["cli_status"] = "missing"
        with self.assertRaises(ValueError):
            profile.catalog(doctor, [entry], versions, Path("/bin"))


    def test_cortex_profile_allows_only_the_explicit_previous_version(self):
        entry = dict(name="cortex", status="compatible", version="0.2.0",
                     expected_version="0.3.0", cli_status="matched", cli_path="/bin/genesis-cortex")
        doctor = dict(cli=dict(status="matched", version="1", path="/bin/genesis"),
                      modules=[entry], python=dict(supported=True))
        for version in ("0.2.0", "0.3.0"):
            with self.subTest(version=version):
                entry["version"] = version
                profile.catalog(doctor, [entry], {"cortex": version, "core": "1"}, Path("/bin"))
        with self.assertRaises(ValueError):
            profile.catalog(doctor, [entry], {"cortex": "0.2.0", "core": "1"}, Path("/bin"))
        entry["version"] = "0.3.1"
        with self.assertRaises(ValueError):
            profile.catalog(doctor, [entry], {"cortex": "0.3.1", "core": "1"}, Path("/bin"))
