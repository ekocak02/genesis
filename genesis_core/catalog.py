"""Read-only discovery and explicit, project-local skill installation."""

from contextlib import ExitStack, suppress
from dataclasses import dataclass
from importlib import metadata, resources
import os
from pathlib import Path
import shutil
import stat
import sys

from . import __version__

_TARGETS = {"agy": ".agents", "claude": ".claude"}
_REFERENCES = (
    "cortex.md", "senses.md", "hands.md", "guardian.md", "nexus.md", "pulse.md", "evolution.md",
)
_LOCAL_SKILLS = os.name == "posix" and hasattr(os, "O_NOFOLLOW")


@dataclass(frozen=True)
class Module:
    name: str
    version: str
    purpose: str
    example_input: str
    example_output: str
    required_authority: str
    effect: str
    capabilities: tuple[str, ...]
    minimum_python: tuple[int, int] = (3, 11)
    additional_compatible_versions: tuple[str, ...] = ()


_MODULES = (
    Module(
        "cortex", "0.3.0", "Retrieve and verify prior decisions.", "Decision query and approved records",
        "Candidate decision, evidence quote and verification result",
        "Read scoped records and obtain explicit approval to change them.",
        "Decision retrieval and quote verification are unavailable.", ("record_retrieval", "quote_verification"),
        additional_compatible_versions=("0.2.0",),
    ),
    Module(
        "senses", "0.3.0", "Read and compare revision-bound observations.", "Approved file and expected revision",
        "Observation with source revision and truncation state", "Authorize the source and any provider-specific access.",
        "Source reading and revision verification are unavailable.",
        ("file_observation", "office_extraction", "pdf_extraction", "browser_observation"),
    ),
    Module(
        "hands", "0.1.1", "Preview, apply and reconcile authorized actions.", "Approved plan and stable operation key",
        "Verified effect, state or recovery receipt", "Trusted application authorizes the exact plan and host configuration.",
        "Action execution and effect reconciliation are unavailable.",
        ("local_actions", "offer_pdf_generation", "offer_docx_generation"),
        additional_compatible_versions=("0.1.0",),
    ),
    Module(
        "guardian", "0.1.0", "Check a fixed contract against trusted evidence.", "Fixed contract, current sources and candidate output",
        "Accept or refuse decision with reasons",
        "Application binds verifier and policy and checks delivery authorization separately.",
        "Independent contract verification and dependent delivery are unavailable.",
        ("contract_verification", "local_delivery"),
    ),
    Module(
        "nexus", "0.1.0", "Coordinate task revisions, assignments, reviews and recovery through a local ledger.",
        "Host-approved task, verified participant capability and current revision",
        "Assignment ticket, review state or recorded effect receipt",
        "Trusted host owns the ledger, verifies participants, assigns work, accepts reviews and reconciles effects.",
        "Task coordination, review tracking and effect reconciliation records are unavailable.",
        ("task_coordination", "revision_review", "lease_recovery", "effect_receipts"),
        minimum_python=(3, 12),
    ),
    Module(
        "pulse", "0.1.0", "Evaluate local events and deadlines against host-approved policy and source evidence.",
        "Project event, current policy, clock and required verified source view",
        "Recorded decision or simulation result and next check time",
        "Trusted host verifies event evidence, controls policy and authorizes any assignment, dispatch or retry.",
        "Event and deadline evaluation and request tracking are unavailable.",
        ("event_evaluation", "deadline_evaluation", "request_tracking"),
        minimum_python=(3, 12),
    ),
    Module(
        "evolution", "0.1.0", "Compare recorded experiments and preserve evidence-based lessons in a project ledger.",
        "Project, fixed plan SHA-256, scored baseline and candidate observations",
        "Comparative verdict, metric deltas, evidence gaps and adoption limits",
        "Trusted host supplies approved plan and scorer version, designates the ledger and authorizes subsequent actions.",
        "Experiment comparison and recording versioned lessons are unavailable.",
        ("experiment_comparison", "lesson_ledger"),
        minimum_python=(3, 12),
    ),
)
_CAPABILITY_REQUIREMENTS = {
    "senses": {"pdf_extraction": ("pypdfium2",), "browser_observation": ("playwright",)},
    "hands": {"offer_pdf_generation": ("reportlab",), "offer_docx_generation": ("python-docx",)},
}


def _response(**fields):
    return {"schema": 1, "authority": "none", **fields}


def _command(command):
    path = shutil.which(command, path=os.environ.get("PATH", ""))
    return Path(os.path.abspath(path)) if path else None


def _distributions(name):
    return list(metadata.distributions(name=name))


def _module_status(name, module, candidates):
    if len(candidates) > 1:
        return "ambiguous", None
    if not candidates:
        return "missing", None
    distribution = candidates[0]
    version = distribution.version
    if version not in (module.version, *module.additional_compatible_versions) or sys.version_info < module.minimum_python:
        return "incompatible", version
    init_file = Path(distribution.locate_file(f"{name.replace('-', '_')}/__init__.py"))
    return ("compatible" if init_file.is_file() else "missing_files"), version


def _launcher_status(path, candidates, command, module):
    if path is None:
        return "missing"
    if len(candidates) != 1:
        return "unverified"
    distribution = candidates[0]
    entry = f"{module}.__main__:main"
    declared = any(
        item.group == "console_scripts" and item.name == command and item.value == entry
        for item in distribution.entry_points
    )
    if declared:
        for file in distribution.files or ():
            if file.name == path.name and Path(os.path.abspath(file.locate())) == path:
                return "matched"
    return "unverified"


def _capability_limits(module, status):
    limits = dict.fromkeys(module.capabilities, "unverified" if status == "compatible" else "blocked")
    if not _LOCAL_SKILLS and module.name == "senses":
        limits.update(dict.fromkeys(("file_observation", "office_extraction", "pdf_extraction"), "blocked"))
    if sys.platform != "linux":
        linux_only = {"senses": ("browser_observation",), "hands": module.capabilities, "guardian": ("local_delivery",)}
        limits.update(dict.fromkeys(linux_only.get(module.name, ()), "blocked"))
    missing = {}
    for capability, requirements in _CAPABILITY_REQUIREMENTS.get(module.name, {}).items():
        if limits[capability] == "unverified":
            unavailable = [dependency for dependency in requirements if not _distributions(dependency)]
            if unavailable:
                missing[capability] = unavailable
                limits[capability] = "missing_prerequisites"
    return limits, missing


def modules():
    """Describe local distribution metadata without importing or launching modules."""
    entries = []
    for module in _MODULES:
        command = f"genesis-{module.name}"
        candidates = _distributions(command)
        status, version = _module_status(command, module, candidates)
        path = _command(command)
        cli_status = _launcher_status(path, candidates, command, command.replace("-", "_"))
        capabilities, missing = _capability_limits(module, status)
        entries.append({
            "name": module.name,
            "distribution": command,
            "command": command,
            "expected_version": module.version,
            "version": version,
            "minimum_python": ".".join(map(str, module.minimum_python)),
            "status": status,
            "cli_status": cli_status,
            "cli_path": str(path) if path else None,
            "purpose": module.purpose,
            "example_input": module.example_input,
            "example_output": module.example_output,
            "required_authority": module.required_authority,
            "effect": module.effect if status != "compatible" else "Verify the needed capability in the trusted application.",
            "capabilities": capabilities,
            "missing_capability_requirements": missing,
        })
    return _response(modules=entries)


def _skill_source():
    source = resources.files("genesis_core").joinpath("skill")
    primary = source.joinpath("SKILL.md").read_bytes()
    if f'  version: "{__version__}"\n'.encode() not in primary:
        raise ValueError("Bundled skill and CLI versions differ")
    references = {name: source.joinpath("references", name).read_bytes() for name in _REFERENCES}
    return primary, references


def _open_dir(stack, name, parent=None):
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    fd = os.open(name, flags, dir_fd=parent)
    stack.callback(os.close, fd)
    return fd


def _same_file(directory, name, expected):
    info = os.stat(name, dir_fd=directory, follow_symlinks=False)
    if not stat.S_ISREG(info.st_mode) or info.st_size != len(expected):
        return False
    flags = os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW
    with os.fdopen(os.open(name, flags, dir_fd=directory), "rb") as stream:
        info = os.fstat(stream.fileno())
        return stat.S_ISREG(info.st_mode) and info.st_size == len(expected) and stream.read(len(expected) + 1) == expected


def _project_skill_status(folder, primary, references):
    if not _LOCAL_SKILLS:
        return "unsupported"
    with ExitStack() as stack:
        try:
            root = _open_dir(stack, ".")
            agent = _open_dir(stack, folder, root)
            skills_dir = _open_dir(stack, "skills", agent)
            installed = _open_dir(stack, "genesis", skills_dir)
        except FileNotFoundError:
            return "missing"
        except OSError:
            return "conflict"

        try:
            if set(os.listdir(installed)) != {"SKILL.md", "references"} or not _same_file(installed, "SKILL.md", primary):
                return "conflict"
            refs = _open_dir(stack, "references", installed)
            if set(os.listdir(refs)) == references.keys() and all(
                _same_file(refs, name, data) for name, data in references.items()
            ):
                return "matched"
        except OSError:
            return "conflict"
        return "conflict"


def _global_conflicts(client):
    home = Path.home()
    folders = {
        "agy": (home / ".gemini/antigravity/skills", home / ".agents/skills"),
        "claude": (Path(os.environ.get("CLAUDE_CONFIG_DIR") or home / ".claude") / "skills",),
    }
    candidates = (directory / "genesis" for directory in folders[client])
    return [str(path) for path in candidates if os.path.lexists(path)]


def doctor():
    """Check known project and executable candidates without running commands."""
    primary, references = _skill_source()
    version = sys.version_info
    python = {"version": ".".join(map(str, version[:3])), "minimum": "3.11", "supported": version >= (3, 11)}
    launcher = _command("genesis")
    candidates = _distributions("genesis-core")
    cli_status = _launcher_status(launcher, candidates, "genesis", "genesis_core")
    if cli_status == "matched" and (
        candidates[0].version != __version__
        or Path(candidates[0].locate_file("genesis_core/catalog.py")).resolve() != Path(__file__).resolve()
    ):
        cli_status = "conflict"
    cli = {"version": __version__, "path": str(launcher) if launcher else None, "status": cli_status}
    clients = {}
    installed = {}
    warnings = []
    if not python["supported"]:
        warnings.append("GENESIS requires Python 3.11 or newer.")
    if cli_status == "missing":
        warnings.append("No genesis launcher on PATH. Use python -m genesis_core from the trusted environment.")
    elif cli_status != "matched":
        warnings.append("The genesis launcher could conflict with this CLI. Use the trusted module entry point.")
    for client, folder in _TARGETS.items():
        path = _command(client)
        clients[client] = {"path": str(path) if path else None, "status": "unverified" if path else "missing"}
        local = _project_skill_status(folder, primary, references)
        conflicts = _global_conflicts(client)
        installed[client] = {"path": f"{folder}/skills/genesis", "status": local, "global_conflicts": conflicts}
        if local == "conflict" or conflicts:
            warnings.append(f"Review the same-name {client} skill candidates before relying on automatic discovery.")
    return _response(
        python=python, cli=cli, skill_version=__version__, clients=clients, skills=installed,
        modules=modules()["modules"], warnings=warnings,
    )


def _remove_item(parent, name, *, directory):
    with suppress(OSError):
        if directory:
            os.rmdir(name, dir_fd=parent)
        else:
            os.unlink(name, dir_fd=parent)


def _create_dir(stack, rollback, parent, name, *, exist_ok):
    try:
        os.mkdir(name, mode=0o755, dir_fd=parent)
    except FileExistsError:
        if not exist_ok:
            raise
    else:
        rollback.callback(_remove_item, parent, name, directory=True)
    return _open_dir(stack, name, parent)


def _create_file(rollback, directory, name, data):
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW
    fd = os.open(name, flags, 0o644, dir_fd=directory)
    rollback.callback(_remove_item, directory, name, directory=False)
    with os.fdopen(fd, "wb") as stream:
        stream.write(data)


def skills(target):
    """Copy the bundled skill to explicit, previously unused project destinations."""
    if target not in (*_TARGETS, "both"):
        raise ValueError("Choose agy, claude or both for the skill target")
    if not _LOCAL_SKILLS:
        raise ValueError("Project skill installation requires POSIX directory and no-follow support")
    primary, references = _skill_source()
    targets = tuple(_TARGETS) if target == "both" else (target,)
    destinations = [f"{_TARGETS[client]}/skills/genesis" for client in targets]
    for client, destination in zip(targets, destinations):
        if _project_skill_status(_TARGETS[client], primary, references) != "missing":
            raise ValueError(f"Skill destination already exists or is unsafe: {destination}")
    try:
        with ExitStack() as stack, ExitStack() as rollback:
            root = _open_dir(stack, ".")
            for client in targets:
                agent = _create_dir(stack, rollback, root, _TARGETS[client], exist_ok=True)
                parent = _create_dir(stack, rollback, agent, "skills", exist_ok=True)
                installed = _create_dir(stack, rollback, parent, "genesis", exist_ok=False)
                refs = _create_dir(stack, rollback, installed, "references", exist_ok=False)
                for name, data in references.items():
                    _create_file(rollback, refs, name, data)
                _create_file(rollback, installed, "SKILL.md", primary)
            rollback.pop_all()
    except OSError as error:
        raise ValueError(f"Unable to install project skill: {error}") from error
    return _response(target=target, skill_version=__version__, installed=destinations)
