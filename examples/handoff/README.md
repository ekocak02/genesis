# Continue a job through a trusted application

This example runs two local Python processes. The first pins an operator-selected job and checkpoints it. The second restores the application's private binding, shows the next agent a limited view and fresh challenge, and validates the response. A valid request is followed by a read of the pinned bytes. The terminal shows only the verified byte count. A separate verifier and delivery would belong to the trusted application.

The app accepts one line of JSON on standard input in each process. The arguments are supplied by the operator. Share only the view and challenge with the receiving agent. Keep `binding.json` outside the shared workspace and under application-only access. For an untrusted agent, isolate its filesystem and process access with a separate account or sandbox. File permissions alone cannot isolate processes running under the same owner account. Keep secrets and identifying project details out of the progress text and reference.

## Checkpoint in the first process

Run from the GENESIS Core source package root. This example uses a fresh synthetic order and computes its expected hash before the checkpoint. For real work, supply the application's independently established expected hash.

```sh
genesis_source="$PWD"
genesis_run="$(mktemp -d)"
mkdir -m 700 "$genesis_run/private" "$genesis_run/work"
mkdir "$genesis_run/work/project"
printf '%s\n' 'synthetic evidence' > "$genesis_run/work/project/order.txt"
genesis_hash="$(python3 -c 'from hashlib import sha256; from pathlib import Path; import sys; print(sha256(Path(sys.argv[1]).read_bytes()).hexdigest())' "$genesis_run/work/project/order.txt")"
(
  cd "$genesis_run/work" || exit 1
  PYTHONPATH="$genesis_source" python3 -P -m genesis_core start order-17 --goal 'Verify the sample order'
)
printf '%s\n' '{"action":"checkpoint"}' |
  PYTHONPATH="$genesis_source" python3 -P "$genesis_source/examples/handoff/handoff.py" \
    --root "$genesis_run/work" --private-state "$genesis_run/private" checkpoint \
    --job order-17 --project project --evidence project/order.txt --sha256 "$genesis_hash" \
    --reference sample-17 --last 'Read the sample order' \
    --blocker 'Waiting for evidence verification' --next 'Request Guardian verification'
```

Wait for `{"authority":"none","checkpointed":true}` before continuing. The application directory must be owner-only and each selected job in this example uses a fresh private state directory. If interrupted during the checkpoint, review the latest job and the private state before attempting a new binding. The job and the private file may have progressed separately.

## Resume in a second process

Use the same application-owned directory and absolute workspace path in a new process.

```sh
PYTHONPATH="$genesis_source" python3 -P "$genesis_source/examples/handoff/handoff.py" \
  --root "$genesis_run/work" --private-state "$genesis_run/private" resume
```

The process prints a JSON object with the view and challenge and waits for one result. Use the actual challenge from this run in place of `CHALLENGE_FROM_THE_OUTPUT`, then enter the JSON on one line.

```json
{"action":"request_guardian","reason":"pending_verification","reference":"sample-17","challenge":"CHALLENGE_FROM_THE_OUTPUT"}
```

With unchanged evidence the result is `{"authority":"none","decision":"request_guardian","verified_bytes":19}`. To see a hold, change the synthetic file before starting the second process. The view reports `changed`, and `{"action":"hold","reason":"changed_evidence","reference":"sample-17","challenge":"CHALLENGE_FROM_THE_OUTPUT"}` yields `{"authority":"none","decision":"hold"}`. A request for verification based on a view rendered before the change is rejected. An extra key, invalid challenge, inconsistent binding or stale card causes the application to refuse the request.
