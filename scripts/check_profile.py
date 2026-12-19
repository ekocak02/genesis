"""Build a local discovery manifest. The listed profile gates run separately."""
import argparse
import ast
import hashlib
import json
import os
from pathlib import Path
import platform
import shutil
import subprocess
import sys
import tempfile
import tomllib

CORE = Path(__file__).resolve().parents[1]
MODULES = ("cortex", "senses", "hands", "guardian", "nexus", "pulse", "evolution")


def require(condition, message):
    if not condition:
        raise ValueError(message)


def cases(path, selector, count):
    text = path.read_text(encoding="utf8")
    if selector is None:
        ids = text.splitlines()
    elif selector == "WorkbenchTests":
        cls, = [n for n in ast.parse(text).body if isinstance(n, ast.ClassDef)
                and n.name == selector]
        ids = [f"__main__.{selector}.{method.name}" for method in cls.body
               if isinstance(method, ast.FunctionDef) and method.name.startswith("test_")]
    else:
        assignment, = [n for n in ast.parse(text).body if isinstance(n, ast.Assign)
                       and any(isinstance(t, ast.Name) and t.id == selector for t in n.targets)]
        ids = ast.literal_eval(assignment.value)
    require(isinstance(ids, (tuple, list)) and len(ids) == count
            and all(isinstance(i, str) and i.strip() for i in ids)
            and len(set(ids)) == count, f"{path}: expected {count} distinct test IDs")
    return sorted(ids)


def profiles(repos):
    def gate(owner, participants, runner, source, selector, count):
        require((repos[owner] / runner).is_file(), f"Missing {owner}/{runner}")
        return dict(owner=owner, participants=participants, gate=runner, case_source=source,
                    required=cases(repos[owner] / source, selector, count), executed=False)

    return {
        "offer": gate("core", ["core", "cortex", "senses", "hands", "guardian"],
                      "scripts/check_offer.py", "scripts/check_offer.py", "REQUIRED_IDS", 45),
        "pulse-nexus": gate("pulse", ["pulse", "nexus"], "tests/check_nexus.py",
                            "tests/check_nexus.py", "REQUIRED_TESTS", 34),
        "hands-workbench": gate("hands", ["hands"], "examples/check_workbench.py",
                                "tests/workbench_required.txt", None, 16),
        "guardian-workbench": gate("guardian", ["guardian", "hands"], "tests/check_workbench.py",
                                   "tests/check_workbench.py", "WorkbenchTests", 5),
        "evolution": gate("evolution", ["evolution"], "tests/check_package.py",
                          "tests/required-test-ids.txt", None, 50),
    }


def catalog(doctor, entries, versions, bin_dir):
    require(doctor["python"]["supported"] and doctor["cli"] == dict(
        status="matched", version=versions["core"], path=str(bin_dir / "genesis")),
        "Core launcher mismatch")
    names = [entry["name"] for entry in entries]
    require(doctor["modules"] == entries and sorted(names) == sorted(versions.keys() - {"core"}),
            "Catalog membership mismatch")
    for entry in entries:
        name = entry["name"]
        expected = entry["expected_version"]
        compatible_version = versions[name] == expected or (
            name == "cortex" and versions[name] == "0.2.0" and expected == "0.3.0"
        )
        require(entry["status"] == "compatible"
                and entry["version"] == versions[name] and compatible_version
                and entry["cli_status"] == "matched"
                and entry["cli_path"] == str(bin_dir / f"genesis-{name}"),
                f"{name}: version or launcher mismatch")


def verify(report, expected):
    for name, dist in report["distributions"].items():
        require(not dist["dirty"], f"{name}: dirty checkout cannot verify a pin")
    require(json.dumps(report, sort_keys=True) == json.dumps(expected, sort_keys=True),
            "Manifest differs from pin")


def smoke(temp):
    uv = shutil.which("uv")
    require(uv and sys.version_info >= (3, 12), "Install uv and Python >=3.12 first")
    offline = [uv, "--offline", "--no-cache", "--no-config", "--no-python-downloads"]
    home, project = temp / "home", temp / "project"
    home.mkdir()
    project.mkdir()
    env = dict(HOME=str(home), TMPDIR=str(temp), PATH=os.defpath,
               PYTHONDONTWRITEBYTECODE="1", PYTHONNOUSERSITE="1", GIT_OPTIONAL_LOCKS="0")

    def run(*args, data=""):
        return subprocess.check_output(args, cwd=project, env=env, text=True, input=data, timeout=120).strip()

    def revision(repo):
        def git(*args):
            return run("git", "-C", repo, *args)
        require(Path(git("rev-parse", "--show-toplevel")).resolve() == repo,
                f"{repo} must be a separate Git checkout")
        return dict(head=git("rev-parse", "HEAD"), dirty=bool(git("status", "--porcelain")))

    repos = {"core": CORE, **{name: CORE.parent / f"genesis-{name}" for name in MODULES}}
    start = {name: revision(repo) for name, repo in repos.items()}
    gates = profiles(repos)
    venv = temp / "venv"
    run(*offline, "venv", "--python", sys.executable, venv)
    binary = venv / "bin"
    python = binary / "python"
    environment = dict(uv=run(*offline, "--version"), platform=platform.platform(),
                       python=run(python, "-I", "-c", "import sys; print(sys.version)"))
    wheels, distributions, versions = [], {}, {}
    for name, repo in repos.items():
        out = temp / name
        metadata = tomllib.loads((repo / "pyproject.toml").read_text())["project"]
        require(metadata["name"] == f"genesis-{name}", f"Wrong project in {repo}")
        versions[name] = metadata["version"]
        run(*offline, "build", "--out-dir", out, repo)
        wheel, = out.glob("*.whl")
        sdist, = out.glob("*.tar.gz")
        wheels.append(wheel)
        distributions[name] = dict(
            **start[name], distribution=metadata["name"], version=versions[name],
            requires_python=metadata["requires-python"], environment=environment,
            wheel=wheel.name, wheel_sha256=hashlib.sha256(wheel.read_bytes()).hexdigest(),
            sdist=sdist.name, sdist_sha256=hashlib.sha256(sdist.read_bytes()).hexdigest())

    run(*offline, "pip", "install", "--python", python, "--no-index", "--no-deps", *wheels)
    require(start == {name: revision(repo) for name, repo in repos.items()},
            "Git state changed during build")
    env["PATH"] = str(binary)
    for name in ["genesis", *(f"genesis-{module}" for module in MODULES)]:
        if name == "genesis-guardian":
            contract = dict(task="test", version=1, authority="test", date="2026-12-17",
                            outputs=["sample.txt"], sources={"sample": "0" * 64},
                            requirements=[dict(id="copy", required=True, severity="critical",
                                               verifier="exact", version="1", expected="sample")])
            response = run(binary / name, "validate", data=json.dumps({"contract": contract}))
            canonical = json.dumps(contract, sort_keys=True, separators=(",", ":")).encode()
            require(json.loads(response) == {"contract_hash": hashlib.sha256(canonical).hexdigest()},
                    "Guardian contract hash mismatch")
        else:
            help_text = run(binary / name, "--help")
            require(name in help_text and "usage:" in help_text, f"{name}: unexpected help")
    doctor = json.loads(run(binary / "genesis", "doctor", "--json"))
    modules = json.loads(run(binary / "genesis", "modules", "--json"))
    require(doctor["authority"] == modules["authority"] == "none", "Unexpected authority")
    catalog(doctor, modules["modules"], versions, binary)
    require(not list(project.iterdir()) and not list(home.iterdir()), "Unexpected local state")
    return dict(schema=1, smoke="discovery-and-cli", distributions=distributions,
                profiles=gates)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--expect", type=Path, help="Require clean trees and exact manifest match")
    args = parser.parse_args()
    with tempfile.TemporaryDirectory() as directory:
        report = smoke(Path(directory))
    if args.expect:
        verify(report, json.loads(args.expect.read_text()))
    print(json.dumps(report, indent=2, sort_keys=True))


if __name__ == "__main__":
    try:
        main()
    except (ValueError, OSError, subprocess.SubprocessError, KeyError) as error:
        raise SystemExit(str(error)) from error
