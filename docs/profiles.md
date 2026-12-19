# Local profile manifest

Use reviewed Git checkouts with the profile gates below. Put Core (for example, `genesis` or `genesis-core`) beside `genesis-cortex`, `genesis-senses`, `genesis-hands`, `genesis-guardian`, `genesis-nexus`, `genesis-pulse` and `genesis-evolution`. Use Linux, Git, Python 3.12+ and a local uv with the built-in build backend (tested with 0.12.19). Run from Core.

```sh
python3 -IB scripts/check_profile.py > ../discovery.json
```

The command builds each sdist and its wheel offline, installs the eight wheels without dependencies in one disposable environment, and compares Core's `modules` and `doctor` reports. The expected Cortex catalog version is 0.3.0, and an explicit 0.2.0 checkout is compatible with both reports. It checks launcher paths and versions, calls seven help commands and checks the hash returned by Guardian for a synthetic contract. No skills are installed. Optional providers, document output, handoffs and delivery require separate checks.

On success stdout contains JSON. Each distribution records its full Git HEAD, dirty flag, version, Python requirement, smoke environment and SHA-256 hashes of the exact artifacts. A dirty tree is a development snapshot. Keep the checkouts stationary during the build. The before/after Git checks cannot detect every concurrent edit. Never include the generated manifest in the build inputs.

To compare with a previously reviewed, separately stored clean manifest, run

```sh
python3 -IB scripts/check_profile.py --expect ../discovery.json
```

This rejects dirty trees and any field change, including toolchain or platform drift. The comparison runs after local code execution. Use only trusted inputs. The local revisions may differ from CI pins.

## Separate acceptance checks

Every `profiles` entry has `executed: false`. The required IDs describe what to verify in the owner's checkout. Record actual gate logs and prerequisites separately against the same revisions. Require zero skipped mandatory cases.

| Scope | Owner | Cases | Command from owner root |
| --- | --- | ---: | --- |
| Offer source and installed, including recipient readback | Core | 45 per run | `GENESIS_OFFER_PYTHON=/absolute/path/to/python3 python3 -IB scripts/check_offer.py` and the [installed Offer check](../README.md#test) |
| Pinned deadline and review integration | Pulse | 34 | `python3 -B tests/check_nexus.py ../genesis-nexus` |
| Document generation | HANDS | 16 | `python3 -B -m examples.check_workbench` |
| Price boundary, stale inputs and single delivery with HANDS | Guardian | 5 | `PYTHONPATH="$PWD:$PWD/../genesis-hands:$PWD/../genesis-hands/examples" python3 -B tests/check_workbench.py -v` |
| Installed experiment ledger and comparison | Evolution | 50 | `python3 -B tests/check_package.py` |

The Pulse command above requires a **clean** Nexus checkout at exactly `5e526c488ecb1002ebab515d27c76f98ae01bc1c`. If the sibling differs, pass the path to a separate clean checkout at that revision for the pinned run.

To test the current local pair independently, build both sdists and wheels as in the smoke check, then install those two wheels into a fresh virtual environment with `--no-index --no-deps`. In a temporary directory copy Pulse's `tests/test_nexus.py` to `tests/test_nexus.py` and `examples/review.py` to `review.py`. From that directory run `/path/to/venv/bin/python -IB /path/to/genesis-pulse/tests/check_nexus.py --installed`. Require 34 successes, zero skips and the completed review demo. Compare both wheel hashes with the local manifest. This run provides separate local evidence and leaves the CI pin unchanged.

These synthetic checks exercise different jobs. Evidence for an eight-package workflow would need a shared job ID, revision, role and evidence digest across a process handoff, independent recipient readback and a stale or duplicate delivery rejection.
