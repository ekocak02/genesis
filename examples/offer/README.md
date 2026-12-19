# Restart a local sales offer

This Linux example owns the authorization, pricing, checks and recipient. GENESIS stores a progress card with file references. Only the example can publish to its private local recipient. No network, external customer or live model is involved.

Use a trusted Python 3.11+ environment with GENESIS Core, Cortex 0.2.0 or 0.3.0, Senses 0.3.0, HANDS 0.1.1 or 0.1.0 with its document dependencies, and Guardian 0.1.0. A job's grant binds the exact module versions present at initialization, including the chosen Cortex and HANDS versions. Moving between supported versions requires a new job and its own grant. HANDS needs DejaVu Sans, Poppler, a local filesystem with renameat2 and a private working directory. Its office.offer template produces Turkish PDF and DOCX files. The example's interface and decisions are in English.

From a source checkout with the four modules in sibling directories, use an interpreter that already has python-docx and ReportLab. Keep the working directory out of PYTHONPATH.

```sh
core=$PWD
app=$core/examples/offer/offer.py
export PYTHONPATH="$core:$core/../genesis-cortex:$core/../genesis-senses:$core/../genesis-hands:$core/../genesis-guardian"
export PYTHONDONTWRITEBYTECODE=1
work=$(mktemp -d)
cd "$work"
python3 "$app" init valid
python3 "$app" resume valid --interrupt hands || test "$?" = 75
python3 -P -m genesis_core resume valid --json
python3 "$app" resume valid
python3 "$app" resume valid
ls recipient
```

Each interruption exits the process with code 75. Repeat in a fresh private directory for each case.

| Scenario | Expected result |
| --- | --- |
| valid | One local delivery of teklif.pdf and teklif.docx at USD 24.00 on USD 15.00 cost |
| low | USD 21.00 on USD 15.00 cost fails the 30% gross margin requirement. A new price requires a separate approval |
| --interrupt hands | Check the original operation key, HANDS status and candidate hashes before checkpointing |
| --interrupt guardian | A fresh Guardian Host must check the current files and sources again |
| --interrupt pending | Exit before replacing host.json with the dispatch record. Ignore the private temporary file and verify again |
| --interrupt dispatch | Dispatch recorded without intent. Stop for manual review without sending |
| --interrupt intent | Intent recorded without a visible recipient. Stop for manual review without sending |
| --interrupt receipt | Match the receipt to the operation, intent and exact recipient files before recording the missing checkpoint. Never overwrite a conflicting receipt |
| --interrupt checkpoint | Exit after the final Core checkpoint and before the host journal update. Resume updates only the journal if the complete next card and delivery evidence agree |
| --interrupt delivery | Reconcile a durable local intent with the exact recipient files. Missing or conflicting files require manual review |
| init valid --transport padding | Exercise one authorized technical repair of the in-memory transfer, preserving the original files |
| init valid --transport persistent | Simulate a failed repair. The consumed allowance survives restart |

Read the JSON state, reason and next step on exit 1. An interrupted or blocked run cannot be treated as approval. The host reads prices.csv with Senses, checks the historical decision in decisions.md with Cortex, creates a single HANDS plan, and compares the active GENESIS card to its pinned revision. Each verification report contains the Guardian contract, evidence bindings and file hashes. The Guardian checks use the trusted HANDS manifest, document text and exact decimal arithmetic. This is a fixed-template example with no general visual fraud detector.

A new dispatch, intent and receipt all record the operation, destination, file hashes, Guardian run ID, contract hash and binding. Recovery checks the pinned verification report and current grant, then compares the recipient bytes. An existing receipt can complete a missing checkpoint without another publication. Only an already committed older dispatch selects the original operation-and-hashes format. A matching receipt alone cannot grant permission.

## Trust boundary

Run one synthetic job per empty owner-only directory. The local owner and installed code are trusted. The application serializes its own writers with .offer.lock. Update or revoke grant.json only between runs. Deleting it closes access. The host journal, grant, HANDS state, intent and receipt must stay local and private. An agent with arbitrary write access to the host files could impersonate the owner. Use separate OS identities and host-managed storage before allowing untrusted writers. The synthetic grant is created only by explicit initialization and cannot be replaced by editing a GENESIS card.

The tests exercise the process exits above. Only host.json commits a host update. Abandoned temporary files remain private in the job directory. Only the final delivery checkpoint can be reconciled ahead of the journal. The entire card must match the expected next revision, including every ordered evidence path and hash. Recovery rechecks the original grant, HANDS output, Guardian report, intent, recipient and receipt before updating host.json. Other card mismatches require manual review. Any ambiguous operation requires inspection. There is no automatic retry for a failed delivery, machine power loss guarantee, remote delivery mechanism or bundled module installation.

Run integration tests from the core checkout with the optional dependencies present.

```sh
GENESIS_OFFER_PYTHON="$(command -v python3)" python3 -B tests/test_offer.py -v
```
