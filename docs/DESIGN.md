# Design notes

## Why the data is on a ref that is never checked out
- **Runs must not carry metadata in their own history.** Otherwise replaying from
  the base commit would drag every later intention along with it, and specs would
  differ between runs.
- **Any branch must be able to see everything.** This includes a replayed branch you
  keep developing, and a branch created from it with plain `git checkout -b`.
- **Writes need to be cheap.** Plumbing (`hash-object`, a temporary
  `GIT_INDEX_FILE`, `commit-tree`, `update-ref` with the old value) writes in one
  step without touching the working tree.
- **The history is an audit log.** Every change is a commit on `intentions`.

## Intentions form a tree; runs are paths
- An intention stores only `parent`. A run (branch) stores `head`, and its path is
  the chain of ancestors of `head`.
- `new` appends a child of the run's head. If another run is already past that
  point, this creates a sibling, so the tree grows on its own as you continue work
  on different branches.
- Branches without a run record (made with plain git) get one inferred from the
  newest `Intention:` trailer in their first-parent history.
- A root intention records `base`, the commit to replay from.
- `new --base C` creates a root whose base is an earlier commit. It also records
  `adopted` (HEAD at that moment).
  - Commits in `base..adopted` have no trailers. History is never rewritten, so
    `path_commits` attributes them to the root instead.
  - Because of that, `boundary`, `--from` and `test` treat the existing work as the
    root intention's result.

## Commits ↔ intentions
- The `commit-msg` hook adds `Intention: <head>` to every commit. It runs
  `commit-msg` rather than `prepare-commit-msg` so an empty, aborted message still
  aborts.
- The end of an intention on a branch is the last first-parent commit whose
  trailer is on the path up to that intention. For the head, it's the branch tip.
- `new` refuses to start while there are uncommitted changes (or commits them with
  `--commit`), so work isn't credited to the wrong intention.

## Replay
- A replay is a run with a `queue`.
  - `next` commits leftovers, pops the next intention into `head`, and shows its prompt.
  - `--agent` loops over `next` and runs the agent for you.
- Clarifications are never part of the queue.
- `--from B@X` starts at `boundary(B, X)` and queues only the path after X.
- `fork` is the same thing without a queue.
- Agents run with `GIT_INTENTION_REPLAY=1`. The capture hooks ignore anything with
  that set, so a replayed model can't add intentions.

## Capture and classification
- Hooks don't classify. They save the raw prompt to a local inbox
  (`.git/intention/inbox.json`) and add context asking the agent to file it.
- The agent already understands the conversation, so it's best placed to tell a new
  goal from a correction of its own output. The skill gives it the rules.
- Hook capture works for Claude Code. For other agents, AGENTS.md instructions have
  them call the CLI directly.

## Specs
- A feature has an `intention` it applies from (or none, meaning always), a list of
  test files, and an optional command.
- `test` applies a feature at intention X only if the feature's intention is on the
  path up to X. That is how "the tests after each intention" are defined.
