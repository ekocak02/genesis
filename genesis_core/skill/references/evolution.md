# Evolution

Use Evolution to compare scored observations against a fixed baseline and plan. For example, compare two document verification methods on the same case set with approved metrics, evidence requirements and critical-error limits. The trusted host supplies the independent project and plan pin, chooses a meaningful scorer version, validates observations and retains source evidence. `compare` evaluates the bundle and `import` records the evaluation and lesson. `explain` and `lessons` retrieve recorded results.

Read both the comparative verdict and the adoption status, including changed cases and evidence gaps. Duplicate or exposed evidence can require `RETEST`, missing or insufficient evidence can yield `INCONCLUSIVE`, and a favorable comparison can still breach a critical limit. Preserve these limitations. The host owns decisions on adoption, deployment, rollback and new experiments. Evidence fingerprints alone cannot authenticate measurements or provenance.

In an application-managed GENESIS handoff, send the GENESIS signal. The host selects the approved plan, evidence and any further evaluation. Evolution compares recorded experiments and does not run or deploy models.
