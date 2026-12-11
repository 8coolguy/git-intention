# Open questions

## 1. Should every run face the same tests after each intention?

*Raised 2026-12-08: "after each intention the tests should be the same across
different model runs, but this might not be smart."*

**Current behavior:** a feature is tied to the intention it applies from, and
`git intention test --each` runs the same tests on every run at the end of each
intention.

**Why this might be wrong:**
- **Test files assume an interface.** Unit tests import particular modules and
  call particular functions. Two models that both meet the intention can name
  things differently, so the tests measure interface overlap with the reference
  run, not whether the goal was met.
- **Models split the work differently.** One may finish part of #3 while doing
  #2, or postpone part of #2. Strict per-intention checkpoints then punish order
  rather than results.
- **Clarifications change the target.** The reference run was steered by
  clarifications that replays never see, so its tests may encode decisions the
  prompts never stated.

**Options to consider:**
- **Black-box tests only.** Test through the CLI, HTTP or other public surface the
  prompts actually name, and say in the AGENTS.md instructions or the spec that tests must be of this kind.
- **Interface contract in the spec.** A feature gets a short contract (command
  names, endpoints) that is added to the prompt during replay, or kept as a
  separate replayed "spec intention".
- **Grade the end only.** Score features at the end of the path, and treat
  per-intention results as information rather than pass/fail.
- **Per-run adapters.** A small shim per run that maps the spec's interface onto
  that run's code.
- **LLM-judged features.** Score a feature's description against the diff when no
  executable test fits.

**Decision:** still open. Revisit before relying on `--each` to compare models.
