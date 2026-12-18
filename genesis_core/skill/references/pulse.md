# Pulse

Use Pulse through a trusted host to evaluate event policies, such as a deadline for reviewing the current submitted revision. The host selects the project, policy and active or shadow ledger, binds event identities, and supplies current verified source coverage when required. `tick` evaluates once, `status` reports when another check is due, and `explain` provides the decision and history. `simulate` evaluates a snapshot without recording decisions.

Missing or stale coverage can leave a review deadline `UNKNOWN`. Preserve this evidence gap. A `REQUEST` is a local decision that requires current authority and evidence before the host acts. The host owns the clock, any scheduling or dispatch, and reconciliation of uncertain responses. Pause, resume and stop are explicit host controls. The optional Nexus adapter requires the host to enforce its documented ledger access and synchronization contract.

In an application-managed GENESIS handoff, send the GENESIS signal and let the host evaluate its authorized event policy.
