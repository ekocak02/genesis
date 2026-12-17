"""Local Linux demo host. Run in a new, private workspace for each job."""
import argparse
import fcntl
import json
import os
from pathlib import Path
import secrets
import stat
import subprocess
import sys

from policy import (DATA, PDF, PRICES, REGISTRY, TARGETS, WORD, Stop, contract, dependencies,
                    digest, encode, fixtures, manifest, observe, require)

LOCK = Path(".offer.lock")
JOB = Path("host.json")
GRANT = Path("grant.json")
RECIPIENT = Path("recipient")
CANDIDATE = Path("candidate")
INTENT = Path("delivery.intent")
RECEIPT = Path("delivery.receipt")
REPAIR = Path("repair.used")
FINAL_LAST = "Recipient files matched the local manifest"
FINAL_NEXT = "Inspect recipient. Do not resend."
CARD = ("card mismatch", "Compare the explicit job and its revision with the host journal.")
SOURCE = ("source changed", "Review the source and obtain a fresh approval for a separate job.")
OUTPUT = ("candidate changed", "Inspect HANDS status and both original outputs.")
EVIDENCE = ("evidence missing or changed", "Recover the original job evidence and check its hashes.")
AUTH = ("permission missing or stale", "Ask the host owner to review the original local grant.")
UNCERTAIN = ("delivery uncertain", "Inspect the recipient and delivery intent. Do not resend.")


def read(path, problem=EVIDENCE):
    path = Path(path)
    try:
        info = path.lstat()
        require(stat.S_ISREG(info.st_mode) and info.st_nlink == 1, *problem)
        return path.read_bytes()
    except OSError as exc:
        raise Stop(*problem) from exc


def save(path, value):
    with Path(path).open("xb") as stream:
        stream.write(encode(value))
        stream.flush()
        os.fsync(stream.fileno())


def update(state, cut=None):
    # Only host.json is committed. Never reuse or promote an abandoned write.
    pending = JOB.with_suffix(f".{secrets.token_hex(12)}.pending")
    save(pending, state | {"checksum": digest(encode(state))})
    interrupt(cut, "pending")
    os.replace(pending, JOB)


def journal():
    # Detect accidental local corruption. Authenticity relies on a trusted owner.
    data = read(JOB)
    try:
        state = json.loads(data)
        require(type(state) is dict and encode(state) == data, *EVIDENCE)
        checksum = state.pop("checksum", None)
        require(checksum == digest(encode(state)), *EVIDENCE)
    except (ValueError, RecursionError) as exc:
        raise Stop(*EVIDENCE) from exc
    return state


def cli(command, job, *options):
    run = subprocess.run([sys.executable, "-P", "-B", "-m", "genesis_core",
                          command, job, *options, "--json"], capture_output=True, timeout=15)
    require(run.returncode == 0, *CARD)
    card = json.loads(run.stdout)
    require(card["schema"] == 1 and card["id"] == job and card["authority"] == "none", *CARD)
    require(all(item["state"] == "current" for item in card["evidence"]), *EVIDENCE)
    del card["schema"], card["authority"]
    return card


def checkpoint(state, last, action, blocker="", *, cut=None):
    options = ["--expect", str(state["card"]["revision"]), "--last", last,
               "--next", action, "--blocker", blocker]
    for name in sorted(state["proof"]):
        options += ["--evidence", name]
    card = cli("checkpoint", state["job"], *options)
    require({item["path"]: item["sha256"] for item in card["evidence"]} == state["proof"], *EVIDENCE)
    interrupt(cut, "checkpoint")
    state["card"] = card
    update(state)


def engine(job):
    from genesis_hands import Engine
    from genesis_hands.office import OfferProvider

    provider = OfferProvider(approved_unit_prices={"stand": PRICES[job]}, approved_currency="USD")
    return Engine(Path.cwd(), providers=[provider], allow_new=True)


def initialize(job, transport):
    require(set(Path(".").iterdir()) == {LOCK}, "occupied workspace", "Select a new empty directory.")
    versions = dependencies()
    sources = fixtures(job)
    for name, body in sources.items():
        Path(name).write_bytes(body)
    quote, observations = observe(job, sources)
    save(DATA, quote)
    save("observations.json", observations)
    operation = job + "-" + secrets.token_hex(12)
    plan = engine(job).preview(dict(key=operation, provider="office.offer", target=str(CANDIDATE),
                                    inputs={DATA: DATA}, params={"source_revisions": {DATA: digest(read(DATA))}}))
    save("plan.json", plan)
    proof = manifest({name: read(name) for name in (*sources, DATA, "observations.json", "plan.json")})
    grant = dict(job=job, operation=operation, versions=versions, destination=str(RECIPIENT),
                 generation=observations["extract"]["generation"], proof=proof.copy(),
                 approved_plan=plan["approval"], transport=transport, repair="one padding removal",
                 margin_percent=30, outputs=list(TARGETS))
    save(GRANT, grant)
    initial = cli("start", job, "--goal", "Prepare the local sales offer", "--reference", operation)
    state = dict(job=job, card=initial, proof=proof, grant=grant, checks=0, writes=0, deliveries=0,
                 started=False, dispatch=None, repaired=False, terminal=None)
    checkpoint(state, "Price and approval observed", "Resume the approved HANDS operation.")
    return state


def refresh(state):
    require(journal() == state, *EVIDENCE)
    job, grant = state["job"], state["grant"]
    require(read(GRANT, AUTH) == encode(grant) and grant["job"] == job
            and grant["destination"] == str(RECIPIENT) and dependencies() == grant["versions"], *AUTH)
    sources = fixtures(job)
    for name, body in sources.items():
        require(read(name, SOURCE) == body, *SOURCE)
    quote, observations = observe(job, sources)
    require(observations["extract"]["generation"] == grant["generation"], *SOURCE)
    require(read(DATA) == encode(quote), *EVIDENCE)
    proof = state["proof"]
    require(grant["proof"].items() <= proof.items() and state["checks"] <= len(proof), *EVIDENCE)
    required = set(grant["proof"])
    required.update(f"verification-{i + 1}.json" for i in range(state["checks"]))
    if state["writes"]:
        required.add("hands.json")
    if state["repaired"]:
        required.add(str(REPAIR))
    if state["deliveries"]:
        required.add(str(RECEIPT))
    require(set(proof) == required, *EVIDENCE)
    for name, sha in proof.items():
        require(digest(read(name)) == sha, *EVIDENCE)
    card = cli("resume", job)
    previous = state["card"]
    if card == previous:
        return None

    # Only the final delivery checkpoint may precede its host journal update.
    require(state["dispatch"] is not None and not state["terminal"] and state["writes"] == 1
            and state["checks"] > 0 and state["deliveries"] == 0, *CARD)
    final_proof = proof | {str(RECEIPT): digest(encode(state["dispatch"]))}
    evidence = [dict(path=name, sha256=sha, state="current") for name, sha in sorted(final_proof.items())]
    expected = previous | dict(revision=previous["revision"] + 1, last=FINAL_LAST, next=FINAL_NEXT,
                               blocker="", evidence=evidence)
    require(card == expected, *CARD)
    return card


def payload(folder, issue):
    require(folder.is_dir() and not folder.is_symlink()
            and {p.name for p in folder.iterdir()} == set(TARGETS), *issue)
    return {name: read(folder / name, issue) for name in TARGETS}


def interrupt(selected, point):
    if selected == point:
        print(json.dumps(dict(state="interrupted", point=point)), flush=True)
        os._exit(75)


def reconcile(state, cut):
    operation = state["grant"]["operation"]
    plan = json.loads(read("plan.json"))
    require(plan["key"] == operation and plan["approval"] == state["grant"]["approved_plan"], *AUTH)
    hands = engine(state["job"])
    if not os.path.lexists(".hands"):
        require(not state["started"] and not state["writes"] and not os.path.lexists(CANDIDATE), *OUTPUT)
        state["started"] = True
        update(state)
        result = hands.apply(plan)
        require(result["verification"]["ok"] is True, *OUTPUT)
        interrupt(cut, "hands")
    require(state["started"] is True, *EVIDENCE)
    status = hands.status(operation)
    require(status["approval"] == plan["approval"] and status["target"] == str(CANDIDATE)
            and status["status"] == "completed" and status["key"] == operation, *OUTPUT)
    files = payload(CANDIDATE, OUTPUT)
    require(manifest(files) == status["outputs"], *OUTPUT)
    if not state["writes"]:
        save("hands.json", status)
        state["writes"] = 1
        state["proof"]["hands.json"] = digest(read("hands.json"))
        checkpoint(state, "HANDS candidate reconciled", "Verify current sources and both documents.")
    require(read("hands.json") == encode(status), *OUTPUT)
    return files


def verify(state, files):
    from genesis_guardian.host import Host
    from genesis_guardian.core import digest as contract_digest

    # The report is evidence of this check, never an input to its own contract.
    approved = state["proof"].copy()

    def sources():
        return {name: read(name) for name in approved} | {"grant": read(GRANT, AUTH)}

    policy = contract(state["job"], sources())
    require(policy["sources"] == state["proof"] | {"grant": digest(encode(state["grant"]))}, *EVIDENCE)
    host = Host(policy, REGISTRY, source_reader=sources, staging_root=Path.cwd())
    transfer = files.copy()
    mode = state["grant"]["transport"]
    used = os.path.lexists(REPAIR)
    require(used == state["repaired"], *EVIDENCE)
    if used:
        require(read(REPAIR) == encode(state["grant"]["operation"]), *EVIDENCE)
    if mode == "persistent" or (mode == "padding" and not used):
        transfer[PDF] += b"\n"

    def repair(candidate, first):
        require(candidate[PDF] == files[PDF] + b"\n" and candidate[WORD] == files[WORD], *OUTPUT)
        save(REPAIR, state["grant"]["operation"])
        state["repaired"] = True
        state["proof"][str(REPAIR)] = digest(read(REPAIR))
        update(state)
        if mode == "padding":
            candidate[PDF] = files[PDF]
        return candidate

    run_id = state["grant"]["operation"] + "-" + str(state["checks"] + 1)
    report, final = host.verify_with_repair(transfer, run_id=run_id, repair=repair,
                                            allowed=set() if used else {"transport"}, protected={WORD})
    require(report["contract_hash"] == contract_digest(policy), *EVIDENCE)
    state["checks"] += 1
    name = f"verification-{state['checks']}.json"
    save(name, {"contract": policy, "report": report})
    state["proof"][name] = digest(read(name))
    update(state)
    if report["verdict"] != "ACCEPT":
        failures = {row["id"] for row in report["checks"] if row["status"] == "FAIL"}
        if report["verdict"] == "REJECT" and failures == {"margin"}:
            action = "Obtain a separate commercial decision. Keep this price unchanged."
            stop = Stop("margin below 30%", action, "rejected")
        elif failures == {"transport"} and REPAIR.exists():
            stop = Stop("technical repair failed", "Review the failed transfer. No second repair.", "fault")
        else:
            stop = Stop("verification failed", "Inspect the GUARDIAN report.", "fault")
        state["terminal"] = dict(reason=stop.reason, action=stop.action, state=stop.state)
        checkpoint(state, "GUARDIAN evaluation finished", stop.action, stop.reason)
        raise stop
    require(final == files and report["artifacts"] == manifest(files), *OUTPUT)
    return host, report


def delivery_intent(state, files):
    from genesis_guardian.core import digest as contract_digest

    grant = state["grant"]
    operation = grant["operation"]
    outputs = manifest(files)
    name = f"verification-{state['checks']}.json"
    data = read(name)
    require(digest(data) == state["proof"].get(name), *EVIDENCE)
    record = json.loads(data)
    report = record["report"]
    run = f"{operation}-{state['checks']}"
    runs = {run, run + "-repair"} if state["repaired"] else {run}
    require(report["verdict"] == "ACCEPT" and report["run_id"] in runs
            and report["artifacts"] == outputs
            and report["contract_hash"] == contract_digest(record["contract"])
            and report["sources"] == record["contract"]["sources"]
            and report["sources"]["grant"] == digest(encode(grant)), *UNCERTAIN)
    legacy = dict(operation=operation, outputs=outputs)
    # Only an already committed legacy dispatch can select the shorter format.
    if state["dispatch"] == legacy:
        return legacy
    return dict(**legacy, destination=grant["destination"], run_id=report["run_id"],
                contract_hash=report["contract_hash"], binding=report["binding"])


def resume(state, cut):
    committed = refresh(state)
    if state["terminal"]:
        raise Stop(**state["terminal"])
    files = reconcile(state, cut)
    if state["dispatch"] is not None:
        intent = delivery_intent(state, files)
        require(state["dispatch"] == intent, *UNCERTAIN)
        require(read(INTENT, UNCERTAIN) == encode(intent) and payload(RECIPIENT, UNCERTAIN) == files,
                *UNCERTAIN)
    else:
        require(not os.path.lexists(INTENT) and not state["deliveries"] and not os.path.lexists(RECEIPT)
                and not os.path.lexists(RECIPIENT), *UNCERTAIN)
        host, report = verify(state, files)
        interrupt(cut, "guardian")
        refresh(state)
        require(payload(CANDIDATE, OUTPUT) == files, *OUTPUT)
        intent = delivery_intent(state, files)
        state["dispatch"] = intent
        update(state, cut)
        interrupt(cut, "dispatch")
        save(INTENT, intent)
        interrupt(cut, "intent")
        delivery = host.deliver(files, RECIPIENT, run_id=report["run_id"])
        require(delivery["delivered"] is True and delivery["run_id"] == intent["run_id"]
                and delivery["binding"] == intent["binding"], *UNCERTAIN)
        interrupt(cut, "delivery")
        require(payload(RECIPIENT, UNCERTAIN) == files, *UNCERTAIN)
    if not state["deliveries"]:
        if committed is None and not os.path.lexists(RECEIPT):
            save(RECEIPT, intent)
            interrupt(cut, "receipt")
        receipt = read(RECEIPT, UNCERTAIN)
        require(receipt == encode(intent), *UNCERTAIN)
        if committed is not None:
            # Recheck after validating HANDS, Guardian, intent, recipient and receipt.
            require(refresh(state) == committed, *CARD)
        state["deliveries"] = 1
        state["proof"][str(RECEIPT)] = digest(receipt)
        if committed is None:
            checkpoint(state, FINAL_LAST, FINAL_NEXT, cut=cut)
        else:
            state["card"] = committed
            update(state)
    require(read(RECEIPT, UNCERTAIN) == encode(intent), *UNCERTAIN)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    init = commands.add_parser("init")
    init.add_argument("job", choices=PRICES)
    init.add_argument("--transport", choices=["clean", "padding", "persistent"], default="clean")
    run = commands.add_parser("resume")
    run.add_argument("job", choices=PRICES)
    run.add_argument("--interrupt", choices=["hands", "guardian", "pending", "dispatch",
                                       "intent", "delivery", "receipt", "checkpoint"])
    args = parser.parse_args()
    os.umask(0o077)
    lock = None
    state = {}
    try:
        info = Path.cwd().stat()
        require(info.st_uid == os.geteuid() and not info.st_mode & 0o077,
                "unsafe workspace", "Use a private directory owned by the current user.")
        if args.command == "init":
            require(not any(Path(".").iterdir()), "occupied workspace", "Select a new empty directory.")
            lock = os.open(LOCK, os.O_RDWR | os.O_CREAT | os.O_EXCL, 0o600)
        else:
            lock = os.open(LOCK, os.O_RDWR | os.O_NOFOLLOW)
        fcntl.flock(lock, fcntl.LOCK_EX)
        if args.command == "init":
            state = initialize(args.job, args.transport)
            reply = dict(state="prepared", versions=state["grant"]["versions"])
        else:
            state = journal()
            require(state["job"] == args.job, "wrong job", "Select the original explicit job.")
            resume(state, args.interrupt)
            reply = dict(state="delivered")
    except Stop as exc:
        reply = dict(state=exc.state, reason=exc.reason, next=exc.action)
    except ImportError as exc:
        reply = dict(state="blocked", reason="module unavailable", module=exc.name,
                     next="Restore the documented local dependency.")
    except Exception as exc:
        reply = dict(state="fault", reason=type(exc).__name__, detail=str(exc),
                     next="Inspect the local journal and module status before retrying.")
    finally:
        if lock is not None:
            os.close(lock)
    reply.update({key: state.get(key, 0) for key in ("checks", "writes", "deliveries")})
    reply.update(job=args.job, repairs=int(REPAIR.exists()))
    print(json.dumps(reply))
    return int("reason" in reply)


if __name__ == "__main__":
    sys.exit(main())
