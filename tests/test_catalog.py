import contextlib
import importlib.metadata
import os
import shutil
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from genesis_core import catalog


class CatalogTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.project = self.root / "project"
        self.site = self.root / "site"
        self.bin = self.root / "bin"
        self.home = self.root / "home"
        for directory in (self.project, self.site, self.bin, self.home):
            directory.mkdir()
        self.enterContext(contextlib.chdir(self.project))
        self.enterContext(patch.dict(os.environ, {"PATH": str(self.bin), "HOME": str(self.home)}, clear=True))
        original_distributions = importlib.metadata.distributions
        self.enterContext(
            patch.object(
                importlib.metadata,
                "distributions",
                side_effect=lambda **kw: original_distributions(path=[str(self.site)], **kw),
            )
        )

    def launcher(self, name):
        executable = self.bin / name
        executable.write_text("#!/bin/sh\nexit 99\n", encoding="utf-8")
        executable.chmod(0o755)
        return executable

    def distribution(self, name, version, *, claim_launcher=False):
        module = name.replace("-", "_")
        metadata = self.site / f"{module}-{version}.dist-info"
        metadata.mkdir()
        (metadata / "METADATA").write_text(
            f"Metadata-Version: 2.1\nName: {name}\nVersion: {version}\n", encoding="utf-8"
        )
        (metadata / "entry_points.txt").write_text(
            f"[console_scripts]\n{name} = {module}.__main__:main\n", encoding="utf-8"
        )
        package = self.site / module
        package.mkdir(exist_ok=True)
        (package / "__init__.py").write_text("raise AssertionError('unexpected import')\n", encoding="utf-8")
        records = f"{module}/__init__.py,,\n"
        if claim_launcher:
            records += f"../bin/{name},,\n"
        (metadata / "RECORD").write_text(records, encoding="utf-8")

    def test_empty_environment_does_not_create_project_state(self):
        with patch("subprocess.Popen", side_effect=AssertionError("unexpected process")):
            report = catalog.doctor()
        self.assertEqual(report["authority"], "none")
        self.assertTrue(report["python"]["supported"])
        self.assertEqual(report["cli"]["status"], "missing")
        self.assertTrue(all(client["status"] == "missing" for client in report["clients"].values()))
        self.assertEqual([item["status"] for item in report["modules"]], ["missing"] * 7)
        self.assertTrue(all(
            all(state == "blocked" for state in item["capabilities"].values())
            for item in report["modules"]
        ))
        self.assertEqual(list(self.project.iterdir()), [])

    def test_modules_report_single_compatible_package_without_importing_it(self):
        self.launcher("genesis-senses")
        self.distribution("genesis-senses", "0.3.0", claim_launcher=True)
        with patch("subprocess.Popen", side_effect=AssertionError("unexpected process")):
            result = catalog.modules()
        entries = {module["name"]: module for module in result["modules"]}
        self.assertEqual(set(entries), {
            "cortex", "senses", "hands", "guardian", "nexus", "pulse", "evolution",
        })
        self.assertEqual(entries["senses"]["status"], "compatible")
        self.assertEqual(entries["senses"]["cli_status"], "matched")
        self.assertIn("file_observation", entries["senses"]["capabilities"])
        self.assertEqual(entries["senses"]["capabilities"]["file_observation"], "unverified")
        self.assertEqual(entries["senses"]["capabilities"]["pdf_extraction"], "missing_prerequisites")
        self.assertEqual(entries["senses"]["missing_capability_requirements"]["pdf_extraction"], ["pypdfium2"])
        self.assertTrue(all(entries[name]["status"] == "missing" for name in entries.keys() - {"senses"}))

    def test_new_modules_require_python_312_without_importing_or_running_them(self):
        expected = {
            "nexus": {"task_coordination", "revision_review", "lease_recovery", "effect_receipts"},
            "pulse": {"event_evaluation", "deadline_evaluation", "request_tracking"},
            "evolution": {"experiment_comparison", "lesson_ledger"},
        }
        for name in expected:
            self.launcher(f"genesis-{name}")
            self.distribution(f"genesis-{name}", "0.1.0", claim_launcher=True)
        self.distribution("genesis-cortex", "0.2.0")

        for python, status, capability_state in (
            ((3, 11, 9), "incompatible", "blocked"),
            ((3, 12, 0), "compatible", "unverified"),
        ):
            with self.subTest(python=python), patch("sys.version_info", python), patch(
                "subprocess.Popen", side_effect=AssertionError("unexpected process")
            ):
                result = catalog.modules()
                entries = {item["name"]: item for item in result["modules"]}
                self.assertEqual(result["authority"], "none")
                self.assertEqual(entries["cortex"]["status"], "compatible")
                for name, capabilities in expected.items():
                    entry = entries[name]
                    self.assertEqual(entry["status"], status)
                    self.assertEqual(entry["minimum_python"], "3.12")
                    self.assertEqual(entry["version"], "0.1.0")
                    self.assertEqual(entry["expected_version"], "0.1.0")
                    self.assertEqual(entry["cli_status"], "matched")
                    self.assertEqual(entry["capabilities"], dict.fromkeys(capabilities, capability_state))
                    self.assertEqual(entry["missing_capability_requirements"], {})

    def test_wrong_version_duplicate_metadata_and_unverified_launchers(self):
        self.launcher("genesis-cortex")
        self.distribution("genesis-cortex", "9.9.0")
        self.distribution("genesis-guardian", "0.1.0")
        self.distribution("genesis-guardian", "0.0.9")
        self.launcher("genesis")
        self.launcher("agy")
        result = catalog.doctor()
        entries = {module["name"]: module for module in result["modules"]}
        self.assertEqual(entries["cortex"]["status"], "incompatible")
        self.assertEqual(entries["cortex"]["cli_status"], "unverified")
        self.assertEqual(entries["guardian"]["status"], "ambiguous")
        self.assertEqual(result["cli"]["status"], "unverified")
        self.assertEqual(result["clients"]["agy"]["status"], "unverified")

    def test_cortex_current_and_previous_versions_are_compatible(self):
        for version in ("0.2.0", "0.3.0", "0.3.1"):
            with self.subTest(version=version):
                self.distribution("genesis-cortex", version)
                result = catalog.doctor()
                entry = next(item for item in result["modules"] if item["name"] == "cortex")
                shutil.rmtree(self.site / f"genesis_cortex-{version}.dist-info")
                self.assertEqual(result["authority"], "none")
                self.assertEqual(entry["expected_version"], "0.3.0")
                self.assertEqual(entry["version"], version)
                compatible = version in ("0.2.0", "0.3.0")
                self.assertEqual(entry["status"], "compatible" if compatible else "incompatible")
                self.assertEqual(set(entry["capabilities"].values()), {"unverified" if compatible else "blocked"})

    def test_hands_current_version_is_expected_and_compatible(self):
        self.distribution("genesis-hands", "0.1.1")
        entry = next(item for item in catalog.modules()["modules"] if item["name"] == "hands")
        self.assertEqual(entry["expected_version"], "0.1.1")
        self.assertEqual(entry["status"], "compatible")

    def test_hands_previous_version_is_explicitly_compatible(self):
        self.distribution("genesis-hands", "0.1.0")
        entry = next(item for item in catalog.modules()["modules"] if item["name"] == "hands")
        self.assertEqual(entry["expected_version"], "0.1.1")
        self.assertEqual(entry["version"], "0.1.0")
        self.assertEqual(entry["status"], "compatible")

    def test_other_hands_patch_version_is_not_assumed_compatible(self):
        self.distribution("genesis-hands", "0.1.2")
        entry = next(item for item in catalog.modules()["modules"] if item["name"] == "hands")
        self.assertEqual(entry["status"], "incompatible")
        self.assertTrue(all(state == "blocked" for state in entry["capabilities"].values()))

    def test_both_targets_contain_identical_packaged_skill_and_references(self):
        result = catalog.skills("both")
        self.assertEqual(result["installed"], [".agents/skills/genesis", ".claude/skills/genesis"])
        copied = []
        for destination in result["installed"]:
            tree = self.project / destination
            copied.append({str(path.relative_to(tree)): path.read_bytes() for path in tree.rglob("*.md")})
        self.assertEqual(copied[0], copied[1])
        self.assertEqual(set(copied[0]), {
            "SKILL.md", "references/cortex.md", "references/senses.md", "references/hands.md",
            "references/guardian.md", "references/nexus.md", "references/pulse.md",
            "references/evolution.md",
        })
        reported = catalog.doctor()
        self.assertEqual(result["skill_version"], reported["cli"]["version"])
        self.assertTrue(all(skill["status"] == "matched" for skill in reported["skills"].values()))
        self.assertFalse((self.project / ".genesis").exists())
        self.assertEqual(list(self.home.iterdir()), [])

    def test_project_collision_refuses_both_before_installing_either(self):
        destination = self.project / ".claude/skills/genesis/SKILL.md"
        destination.parent.mkdir(parents=True)
        destination.write_text("old skill", encoding="utf-8")
        self.assertEqual(catalog.doctor()["skills"]["claude"]["status"], "conflict")
        with self.assertRaises(ValueError):
            catalog.skills("both")
        self.assertFalse((self.project / ".agents").exists())
        self.assertEqual(destination.read_text(encoding="utf-8"), "old skill")

    def test_same_install_twice_preserves_bytes_and_revision_marker(self):
        catalog.skills("agy")
        skill = self.project / ".agents/skills/genesis/SKILL.md"
        before = skill.stat().st_mtime_ns, skill.read_bytes()
        with self.assertRaises(ValueError):
            catalog.skills("agy")
        self.assertEqual((skill.stat().st_mtime_ns, skill.read_bytes()), before)
        self.assertFalse((self.project / ".claude").exists())

    def test_symlink_parent_never_writes_outside_project(self):
        outside = self.root / "outside"
        outside.mkdir()
        (self.project / ".agents").symlink_to(outside, target_is_directory=True)
        with self.assertRaises(ValueError):
            catalog.skills("both")
        self.assertEqual(list(outside.iterdir()), [])
        self.assertFalse((self.project / ".claude").exists())

    def test_global_same_name_is_reported_without_reading_skill(self):
        old = self.home / ".claude/skills/genesis"
        old.mkdir(parents=True)
        os.mkfifo(old / "SKILL.md")
        result = catalog.doctor()
        self.assertEqual(result["skills"]["claude"]["global_conflicts"], [str(old)])
        self.assertTrue(result["warnings"])
        catalog.skills("claude")
        self.assertTrue((old / "SKILL.md").is_fifo())

    def test_changed_skill_and_unexpected_reference_report_conflict(self):
        catalog.skills("agy")
        project_skill = self.project / ".agents/skills/genesis"
        (project_skill / "references" / "extra.md").write_text("unexpected", encoding="utf-8")
        self.assertEqual(catalog.doctor()["skills"]["agy"]["status"], "conflict")
        (project_skill / "references" / "extra.md").unlink()
        (project_skill / "SKILL.md").write_text("old skill", encoding="utf-8")
        self.assertEqual(catalog.doctor()["skills"]["agy"]["status"], "conflict")

    def test_invalid_target_is_rejected_without_creating_files(self):
        with self.assertRaises(ValueError):
            catalog.skills("../elsewhere")
        self.assertEqual(list(self.project.iterdir()), [])

    def test_failed_second_target_rolls_back_created_files_only(self):
        original_mkdir = os.mkdir

        def fail_second_target(path, mode=0o777, *, dir_fd=None):
            if path == ".claude" and dir_fd is not None:
                raise OSError("simulated write failure")
            return original_mkdir(path, mode, dir_fd=dir_fd)

        with patch("os.mkdir", side_effect=fail_second_target):
            with self.assertRaises(ValueError):
                catalog.skills("both")
        self.assertEqual(list(self.project.iterdir()), [])

    def test_python_minimum_is_reported_as_a_prerequisite(self):
        class OldPython(tuple):
            major = 3
            minor = 10
            micro = 12

        with patch("sys.version_info", OldPython((3, 10, 12))):
            report = catalog.doctor()
        self.assertFalse(report["python"]["supported"])
        self.assertEqual(report["python"]["minimum"], "3.11")
        self.assertTrue(report["warnings"])


if __name__ == "__main__":
    unittest.main()
