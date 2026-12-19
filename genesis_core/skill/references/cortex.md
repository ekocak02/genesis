# Cortex

Use Cortex to look up a prior decision and verify its source. For example, query an approved decision store for the minimum margin, then verify the quoted decision against the allowed current records. `search` and `context` surface candidates. `verify` reports `quote_verified`, `review`, or `no_evidence`. Confirm that the quote supports the claim and that the decision is in scope before relying on it. Preserve a suitable evidence reference for GENESIS and keep the decision itself in Cortex.

The shared retrieval and quote verification capabilities support Cortex 0.2.0 and 0.3.0. Pin the actual version when the application grants authority for a task. A version change requires fresh application authorization. Read only approved records. The trusted application retains responsibility for approval and safe updates to the store. Cortex mutations also require explicit confirmation at the module boundary.

In an application-managed handoff, keep the GENESIS response to the handoff signal. The application selects any Cortex operation and provides its approved scope.
