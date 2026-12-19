# GENESIS Core

GENESIS keeps a project-local checkpoint so another agent can continue work in a fresh session. The receiving agent sees the last recorded step, blocker, suggested next step and evidence state. The record grants zero authority. A trusted application can own the job selection and keep it out of the agent's context. A manual CLI is also available.

## Seven optional modules

Core can be used on its own. Choose any of these independently deployable modules according to the job.

| Module | Role | Boundary |
| --- | --- | --- |
| [Cortex](https://github.com/ekocak02/genesis-cortex) | Retrieve earlier decisions and verify their supporting quotes. | Read approved records and obtain explicit approval for edits. |
| [Senses](https://github.com/ekocak02/genesis-senses) | Read sources and return observations bound to their revisions. | Source access and provider capabilities require verification. |
| [HANDS](https://github.com/ekocak02/genesis-hands) | Preview and apply approved actions, then reconcile their effects. | The trusted application authorizes the exact plan. |
| [GUARDIAN](https://github.com/ekocak02/genesis-guardian) | Verify a candidate against a fixed contract and trusted evidence. | The application verifies current inputs and authorizes delivery separately. |
| [Nexus](https://github.com/ekocak02/genesis-nexus) | Coordinate task dependencies, assignments, revisions and reviews. | The host controls the ledger, tickets, participant identities and acceptance. |
| [Pulse](https://github.com/ekocak02/genesis-pulse) | Evaluate events and deadlines, and report when another check is due. | The host supplies trusted event coverage, schedules checks and authorizes any response. |
| [Evolution](https://github.com/ekocak02/genesis-evolution) | Compare scored experiments against a fixed plan and retain lessons. | The host pins the plan, validates the measurements and decides adoption. |

For example, open or resume a Core job, consult Cortex for a prior decision and Senses for current evidence, then have HANDS prepare an approved output and GUARDIAN verify it. When the work needs multiple participants, a trusted host can coordinate their assignments with Nexus. The host can use Pulse to evaluate a review deadline, or Evolution to compare recorded outcomes of two candidate approaches. Checkpoint the verified progress, evidence and any blockers in Core. Each module is optional. `genesis modules` is a discovery command. The user or agent chooses modules to consult, and the trusted application controls its invocations and approvals. Core supplies no automatic routing or scheduling.

Nexus, Pulse and Evolution require Python 3.12 or newer. Use an environment that satisfies the selected modules' requirements. Module discovery checks local package metadata and does not exercise the modules' capabilities.

## Smoke check for all eight packages

With eight trusted sibling Git checkouts on Linux, Python 3.12+ and uv 0.12.19, run this from Core.

```sh
python3 -IB scripts/check_profile.py > ../discovery.json
```

The eight packages install together offline in a disposable environment. The [manifest](docs/profiles.md) records their revisions, artifact hashes, environment and required test names. This command checks discovery and CLI behavior. Separate synthetic checks cover Offer, Pulse with Nexus, HANDS document generation, Guardian with HANDS, and Evolution. A single job spanning all eight packages remains unverified.

## Run locally

Use Python 3.11 or newer. The runtime uses only the Python standard library. Project files use POSIX directory operations and this release has been exercised on Linux. From a source checkout, run `python3 -m genesis_core` from the package root. To use the source in another project, make the checkout available on `PYTHONPATH`, or use an environment containing the local package. Once installed in that environment, `genesis` and `python -m genesis_core` accept the same arguments. Run commands from the project where the job belongs. Job data lives in `.genesis/state.db` in that project.

## Application-managed handoff

Run the [two-process handoff example](examples/handoff/README.md) to see an application checkpoint its selected job, restart, and validate a response based on the agent's limited handoff view. The application keeps the project root, job ID, revision, evidence path and expected hash private. The agent supplies a checkpoint signal or a proposed next action.

Use `genesis_core.handoff.Binding` in a trusted Python application. The application first opens the selected job and chooses one evidence file with a trusted expected hash.

| API | Application responsibility |
| --- | --- |
| `Binding.pin(root, job, project, path, sha256)` | Pass the absolute root without symlinks, the explicit job, and an exact relative file beneath the selected project's directory. The binding captures the current job and its revision. |
| `b.checkpoint(signal, *, reference, last, blocker, next_step)` | Accept the agent's `{"action":"checkpoint"}` signal and supply the other fields from trusted inputs. Retain the returned binding after the checkpoint. |
| `b.dump()` and `Binding.restore(root, trusted_dict)` | Save and reload the updated binding in separate application-owned storage. Keep it private, protected against replacement and replay. A checksum detects accidental edits. Only the application's own protected record belongs in `restore`. |
| `b.view()` | Give the receiving agent just this view and a fresh challenge. The view contains progress text, a non-sensitive reference, evidence state and `authority` set to `none`. |
| `b.decide(signal, *, challenge)` | Accept a proposed `action`, `reason`, `reference` and `challenge` from the agent and recheck the current record and evidence. An inconsistent signal raises `ValueError`. |
| `b.read()` | Read the current bytes of the exact pinned evidence for the application's own verifier. An unavailable or changed file blocks this read. |

An agent proposes `request_guardian` with `pending_verification` for `current` evidence, `hold` with `changed_evidence` for `changed` or `missing` evidence, or `missing` with `missing_record` for `no_record`. It copies the reference from the view and the challenge from the application. The reference is JSON `null` for `no_record`. A valid decision still grants zero authority. The application independently verifies the evidence, reconciles prior effects and authorizes any delivery.

`view()` raises `ValueError` if the workspace identity or selected card has become inconsistent. Treat that as a blocked handoff. The binding tracks both file identity and change time. A rewrite with identical bytes or a file permission change can produce `changed`. Independently verify the new state before selecting it again. Keep project identity, paths and private references out of the progress text shown to the agent.

## Manual CLI handoff

Run this example from the source package root. It creates two new project directories and transfers one synthetic evidence file between them.

```sh
(
  set -eu
  export PYTHONPATH="$PWD"
  genesis_demo="$(mktemp -d)"
  mkdir "$genesis_demo/sender" "$genesis_demo/receiver"

  cd "$genesis_demo/sender"
  printf '%s\n' 'price_usd=24' 'cost_usd=15' > approved-prices.txt
  python3 -m genesis_core start offer-17 --goal 'Prepare a sample offer' --next 'Read the price sheet'
  python3 -m genesis_core checkpoint offer-17 --expect 1 --last 'Read the sample price sheet' \
    --blocker 'Waiting for document verification' \
    --next 'Ask the application to verify the candidate' --evidence approved-prices.txt
  python3 -m genesis_core export offer-17 --to "$genesis_demo/bundle" --include approved-prices.txt

  cd "$genesis_demo/receiver"
  python3 -m genesis_core import "$genesis_demo/bundle"
  python3 -m genesis_core resume offer-17 --json
  printf 'Demo directory %s\n' "$genesis_demo"
)
```

The receiving project shows revision 2, current evidence and the recorded blocker. Treat imported cards and files as untrusted data and keep their contents inert. Review them before use and make any Git changes explicitly under separate authority. Independently verify the evidence and obtain new permissions for any dependent step in the receiving project.

Use a new, empty directory for an offline import. If import stops partway through, keep delivery blocked and inspect the destination. From that same project, run `python3 -m genesis_core recover DIR` with the original checked bundle. Recovery requires a valid journal and preserves conflicting files and cards. If recovery is blocked, inspect the conflict before retrying in a different empty project. See [import recovery](docs/import-recovery.md).

Add `--json` as the final option to any command for a single JSON object. Cards carry a `schema` version and errors provide an `error` string. `status` without an ID lists jobs. `status JOB` and `resume JOB` read a specific record. Use `status --summary` to list IDs, revisions, goals and evidence counts without checking files. Each JSON entry has `evidence_checked: false`. Use `status JOB` or `resume JOB` to check evidence. A missing or invalid record blocks the dependent step. `checkpoint` requires the revision you read. It preserves omitted text fields and accepts empty strings to clear them. Supplying evidence replaces the evidence list with the selected project-relative paths. A current hash confirms a byte match. Verification of source, job, contract and authority belongs to the application.

The [sample offer application](examples/offer/README.md) shows how a trusted host validates current inputs, reconciles an interruption and authorizes a local delivery.

## Install the project skill

Run `genesis skills --target agy`, `genesis skills --target claude`, or `genesis skills --target both` explicitly in the destination project. The command copies one bundled skill and its seven module references to `.agents/skills/genesis` for AGY and `.claude/skills/genesis` for Claude Code. Each destination must be unused. Project skill creation uses POSIX directory operations. This release is exercised on Linux.

The agents' project mechanisms handle automatic discovery. You can also explicitly ask to use GENESIS or continue a named job. Check path and version alignment with `genesis doctor` before relying on discovery. Start a fresh agent session for a handoff.

`doctor` reports the running Python and CLI, compares project skill files against the bundled copy, and lists known same-name profile paths and executables visible on `PATH`. A matched launcher is declared by a local distribution manifest. Agent and module execution, loader precedence, permissions, hardware, and optional provider functionality require independent checks. The diagnostic launches no processes and creates no project records. If the command itself fails to start, check the Python prerequisite in a trusted local environment with `python3 --version`.

An existing project skill that differs from the current bundle is reported as `conflict`. To refresh it, inspect the existing files and same-name candidates first. If its project path is a real directory in a safe location, close sessions using it and move the entire directory to a new backup path outside the agents' skill discovery directories. Retain the backup with any local edits. Run the skill installation command for that target and check `genesis doctor` again. Repeat for the other target if needed, or use `--target both` once both destinations are unused. Review and preserve any local instructions you still need in the project's own agent instructions or separate reviewed skill. Keep the backup available for recovery. A customized GENESIS copy will continue to differ from the bundle. Resolve discovery conflicts before relying on a fresh agent session.

`genesis modules` reports the expected and discovered package versions for all seven modules. The expected versions are Cortex 0.3.0 and HANDS 0.1.1. Cortex 0.2.0 remains compatible for decision retrieval and quote verification, and HANDS 0.1.0 remains compatible for the unchanged capabilities. A compatible version is a local metadata match. Missing packages or unsupported platforms block the affected capabilities. PDF extraction, browser observation and offer document generation report missing provider packages if their metadata is absent. Verify each capability through the application. The user or agent chooses the modules to consult.

## Test

Run these checks from the root of a source checkout. The source distribution also includes the packaging script. Start with the unit and CLI tests.

```sh
PYTHONDONTWRITEBYTECODE=1 python3 -m unittest discover -s tests -v
```

The Offer tests skip by default. To check Core alone, use a local uv matching the build backend (tested with 0.12.19) and Python 3.11.4+ with tar extraction filters. This offline check compares the direct wheel with a rebuild from the source distribution and checks the MIT license, installed CLI and bundled skills in a temporary project.

```sh
python3 -Bu scripts/check_package.py
```

For the full Linux Offer suite, put the four trusted checkouts `genesis-cortex`, `genesis-senses`, `genesis-hands` and `genesis-guardian` beside Core. Use an absolute Python path with python-docx and ReportLab available and no GENESIS packages installed. The suite also needs Poppler tools in `/usr/bin` and DejaVu Sans regular and bold in `/usr/share/fonts/truetype/dejavu`.

```sh
GENESIS_OFFER_PYTHON=/absolute/path/to/python3 python3 -Bu scripts/check_package.py --offer
```

This runs the Offer tests and example from the Core source distribution against five local wheels installed offline with `uv pip install --no-index --no-deps` in separate temporary virtual environments. It checks every console launcher. The document Python loads each installed site-packages directory separately so the missing-module test can exclude Guardian. Both source and installed gates require exactly the same 45 named Offer cases to pass once each with zero skips. Save both output streams for test names, tool versions, Git revisions and working tree status when available, and artifact hashes. A dirty checkout includes local changes. The temporary environments are removed on exit.

[CI](.github/workflows/check.yml) runs standalone Core checks and separate source and installed Offer jobs. The four sibling revisions are pinned to existing commits. Local uncommitted changes in those repositories are unavailable to CI. Update the pins after publishing and validating the coordinated revisions. CI provisions tools before the offline build.
