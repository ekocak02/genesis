"""Build offline and exercise local wheels outside the source trees."""
import argparse
import hashlib
import json
from email.parser import BytesParser
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tarfile
import tempfile
import tomllib
import zipfile

CORE = Path(__file__).resolve().parents[1]
UV = ["uv", "--offline", "--no-cache", "--no-config", "--no-python-downloads"]


def report(path):
    print(path.name, "sha256=" + hashlib.sha256(path.read_bytes()).hexdigest())


def build(src, dest, kind="wheel"):
    subprocess.run([*UV, "build", "--" + kind, "-o", dest, src], check=True)
    artifact, = dest.glob("*.whl" if kind == "wheel" else "*.tar.gz")
    report(artifact)
    return artifact


def wheel(src, tmp):
    project = tomllib.loads((src / "pyproject.toml").read_text())["project"]
    commit, dirty = "unknown", "unknown"
    if (src / ".git").exists() and shutil.which("git"):
        git = ["git", "--no-optional-locks", "-C", src]
        commit = subprocess.check_output([*git, "rev-parse", "HEAD"], text=True).strip()
        dirty = bool(subprocess.check_output([*git, "status", "--porcelain"]))
    print(project["name"], project["version"], "commit", commit, "dirty", dirty)
    name = project["name"]
    if name != ("genesis-core" if src == CORE else src.name):
        raise SystemExit(f"Unexpected project: {name}")
    artifact = build(src, tmp / "dist" / name)
    with zipfile.ZipFile(artifact) as archive:
        metadata, = (n for n in archive.namelist() if n.endswith(".dist-info/METADATA"))
        info = BytesParser().parsebytes(archive.read(metadata))
        license_file = metadata.removesuffix("METADATA") + "licenses/LICENSE"
        if (info["License-Expression"] != "MIT" or info["License-File"] != "LICENSE"
                or archive.read(license_file) != (src / "LICENSE").read_bytes()):
            raise SystemExit(f"License mismatch: {name}")
    print(name, "License-Expression: MIT, LICENSE matched")
    return artifact


def install(tmp, name, artifact):
    venv = tmp / name
    python = venv / "bin/python"
    subprocess.run([*UV, "venv", "--python", sys.executable, venv], check=True)
    subprocess.run([*UV, "pip", "install", "--python", python, "--no-index",
                    "--no-deps", artifact], check=True)
    site = Path(subprocess.check_output(
        [python, "-I", "-c", "import sysconfig; print(sysconfig.get_path('purelib'))"],
        text=True).strip())
    if not site.is_relative_to(venv) or not (site / name.replace("-", "_") / "__init__.py").is_file():
        raise SystemExit(f"Installation missing from {venv}")
    launcher = venv / "bin" / ("genesis" if name == "genesis-core" else name)
    if name == "genesis-guardian":
        contract = dict(task="test", version=1, authority="test", date="2026-12-17",
                        outputs=["sample.txt"], sources={"sample": "0" * 64},
                        requirements=[dict(id="copy", required=True, severity="critical",
                                           verifier="exact", version="1", expected="sample")])
        response = subprocess.check_output([launcher, "validate"], text=True,
                                           input=json.dumps({"contract": contract}))
        canonical = json.dumps(contract, sort_keys=True, separators=(",", ":")).encode()
        if json.loads(response) != {"contract_hash": hashlib.sha256(canonical).hexdigest()}:
            raise SystemExit("Guardian contract hash mismatch")
    else:
        help_text = subprocess.check_output([launcher, "--help"], text=True)
        if launcher.name not in help_text or "usage:" not in help_text:
            raise SystemExit(f"Unexpected help from {launcher}")
    print("Checked launcher", launcher, "installed in", site)
    return site


def check_core(tmp):
    direct = wheel(CORE, tmp)
    source = build(CORE, tmp / "source", "sdist")
    with tarfile.open(source) as archive:
        archive.extractall(tmp / "unpacked", filter="data")
    unpacked, = (tmp / "unpacked").iterdir()
    rebuilt = build(unpacked, tmp / "rebuilt")
    if rebuilt.read_bytes() != direct.read_bytes():
        raise SystemExit("sdist rebuild differs from direct wheel")
    if not (unpacked / "scripts/check_package.py").is_file():
        raise SystemExit("Packaging check missing from sdist")
    root = install(tmp, "genesis-core", direct)
    shutil.copytree(unpacked / "examples/offer", root / "examples/offer")
    (root / "tests").mkdir()
    shutil.copy(unpacked / "tests/test_offer.py", root / "tests")
    cli = [tmp / "genesis-core/bin/genesis"]
    subprocess.run([*cli, "--version"], check=True)
    subprocess.run([*cli, "skills", "--target", "both"], check=True)
    for client in (".agents", ".claude"):
        for file in (CORE / "genesis_core/skill").rglob("*.md"):
            copied = tmp / client / "skills/genesis" / file.relative_to(CORE / "genesis_core/skill")
            if copied.read_bytes() != file.read_bytes():
                raise SystemExit(f"skill mismatch: {file}")
    print("Core wheel rebuild and skill checks passed")
    return root


def check_offer(tmp, root):
    python = os.environ.get("GENESIS_OFFER_PYTHON", sys.executable)
    for name in ("cortex", "senses", "hands", "guardian"):
        package = "genesis-" + name
        site = install(tmp, package, wheel(CORE.parent / package, tmp))
        # test_offer builds PYTHONPATH from siblings and can omit each independently.
        (root.parent / package).symlink_to(site, target_is_directory=True)
    subprocess.run([python, "-I", "-B", "-c", """
import sys, docx, reportlab
from importlib.util import find_spec
for name in ("core", "cortex", "senses", "hands", "guardian"):
    if find_spec("genesis_" + name):
        raise SystemExit("Use an Offer Python without GENESIS packages")
print(sys.version, 'python-docx', docx.__version__, 'ReportLab', reportlab.Version)
"""], check=True)
    for tool in ("pdftotext", "pdftoppm"):
        subprocess.run(["/usr/bin/" + tool, "-v"], check=True)
    for font in ("DejaVuSans.ttf", "DejaVuSans-Bold.ttf"):
        path = Path("/usr/share/fonts/truetype/dejavu") / font
        report(path)
        if shutil.which("fc-query"):
            subprocess.run(["fc-query", "--format=fontversion=%{fontversion}\\n", path], check=True)
    subprocess.run([python, "-I", "-B", "-c", """
import unittest
suite = unittest.defaultTestLoader.discover("tests", "test_offer.py")
result = unittest.TextTestRunner(verbosity=2).run(suite)
print(f"tests={result.testsRun} skips={len(result.skipped)}")
if not result.wasSuccessful() or result.skipped or result.testsRun < 41:
    raise SystemExit("Offer requires the full suite with zero skips")
"""], check=True, cwd=root, env=dict(os.environ, GENESIS_OFFER_PYTHON=python))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--offer", action="store_true")
    args = parser.parse_args()
    with tempfile.TemporaryDirectory() as directory:
        tmp = Path(directory)
        os.chdir(tmp)
        os.environ.update(HOME=directory, TMPDIR=directory)
        os.environ.pop("PYTHONPATH", None)
        print(sys.version, subprocess.check_output([*UV, "--version"], text=True).strip())
        root = check_core(tmp)
        if args.offer:
            check_offer(tmp, root)
