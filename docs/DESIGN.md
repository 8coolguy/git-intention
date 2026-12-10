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
- A **merge node** (`kind: "merge"`) has a `parent` and `merged` parents, and no
  prompt. It's created when two sibling intentions end up on one branch. A path
  through a merge is linearized depth first: the first parent's ancestry, then what
  each merged parent adds, then the node. A replay passes through merge nodes
  without running the agent.
- `new` appends a child of the run's head. If another run is already past that
  point, this creates a sibling, so the tree grows on its own as you continue work
  on different branches.
- Branches without a run record (made with plain git) get one inferred from the
  newest `Intention:` trailer in their first-parent history.
- A root intention records `base`, the commit to replay from.
- `new --base C` creates a root whose base is an earlier commit. It also records
  `adopted` (HEAD at that moment).
  - Commits in `base..adopted` have no trailers. History is never rewritten, so
    `attribute` assigns them to the root instead.
  - Because of that, `boundary`, `--from` and `test` treat the existing work as the
    root intention's result.

## Commits ↔ intentions
- Not every commit has an intention. `new` and `clarify` **open** an item on the
  branch; the `commit-msg` hook tags commits only while something is open
  (`Intention: <id>` or `Clarification: <id>`). It runs `commit-msg` rather than
  `prepare-commit-msg` so an empty, aborted message still aborts.
- What's open is local state (`.git/intention/state.json`): it changes every agent
  turn and means nothing to another clone, so it stays off the data branch.
- Closing: `done`, the next `new`/`clarify`, a merge that moves the head, or the
  Claude `Stop` hook. The Stop hook closes only what its own session opened (the
  session id comes from the inbox item) and only when the tree is clean. A human's
  `new` stays open across agent turns.
- During a replay, every commit is tagged with the replay's current intention,
  whatever is open.
- **Spans.** Each run records the commit each intention started on (`starts`).
  Walking first-parent history, a commit moves the span forward when it carries a
  later intention on the path or passes a start marker. Nothing moves it back.
  - An intention ends at the last commit in its span. For the last intention on the
    path, it's the branch tip.
  - Untagged commits belong to the span they land in.
  - A clarification's commits are listed under the intention it clarifies, but
    don't move the span. A late fix to #1 that lands during #3 doesn't change where
    #1 ended, so tests and forks at #1 still see #1 as it was built. Clarifications
    change as a project is built; the original boundary is the honest one.
- `new` refuses to start while there are uncommitted changes (or commits them with
  `--commit`), so work isn't credited to the wrong intention.

## Merges and pull requests
- **Discovery.** Ids are read from trailer-style lines anywhere in the message. A
  merge commit counts as carrying the ids of everything in `M^1..M`. A squash body
  holds the PR's trailers as text. A rebase keeps them.
- **Reconcile** runs from a `post-merge` hook and at the start of most commands. It
  scans commits since the last scan (`seen` in the local state) for known ids not
  on the run's path, keeps only those not already an ancestor of another found id,
  and for each:
  - if it descends from the head, the head moves to it;
  - otherwise a merge node joins the head and it.
  Unknown ids leave `seen` unchanged and print a hint to `pull`, so they're picked
  up once the records arrive. `pull` resets `seen`.
- **`new --pr N`** asks `gh` for the PR, takes its title as the prompt (and body
  with `--body`), and attaches the commits it left on the branch: for a merge
  commit, `M^1..M`; for a fast-forward, the PR's own commits; for a rebase, the last
  N first-parent commits when their subjects match; otherwise the squash commit.
  It refuses a PR whose commits already carry an intention. `--commits A..B` does
  the same with an explicit range. Neither opens anything; the work is done.
- **`clarify --pr N --on #K`** attaches the commits to a clarification instead.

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
