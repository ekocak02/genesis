# HANDS

Use HANDS when a trusted application provides a host configuration, an exact approved plan and a stable operation key. For example, preview a local document creation plan and apply it under the application's authorization. Keep the operation key and intended output available before applying the plan.

After an interruption, ask for `status` with the same operation key and compare the actual output with the plan. A verified existing output closes the write step. If the outcome is unclear, report the blocker and wait. A new operation key can repeat the effect. Track any permitted recovery attempts in the application across handoffs.

In an application-managed handoff, send the GENESIS signal and let the application reconcile the existing operation from its protected state.
