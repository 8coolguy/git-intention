# git-intention

**Save the prompts behind your code. Replay them with any model. Test every model's
result against the same specs.**

When an agent writes your code, the prompts are the real source, and git throws them
away. `git intention` keeps them in your repo, ties commits to the prompt they were
made for, and lets you rebuild the whole project with a different model from the same
prompts.

```
intentions (a tree):  #1 todo CLI ─▶ #2 add tags ─▶ #3 add due dates
                                                 └▶ #3' add priorities   (a fork)

runs (branches):      main        base─a─a─┼─b─┼─c     ← you + Opus
                      run/sonnet  base─s───┼─s─┼─s─s   ← replayed by Sonnet
                      run/codex   base─x─x─┼─x─┼─x     ← replayed by Codex
                                     └ clarification on #2, codex only:
                                       "tags are case-insensitive"

spec (fixed):         features.json + tests  ──▶  git intention test --all
```

| Concept | What it is | Replayed? |
|---|---|---|
| **Intention** | A prompt that sets a goal. Each one points at its parent, so intentions form a tree. | yes |
| **Run** | A branch that follows one path through the tree. Commits made while an intention is open carry an `Intention: <id>` trailer. | — |
| **Clarification** | A follow-up on one intention in one run, usually a fix to that model's output. Its commits carry `Clarification: <id>`. | **no** |
| **Spec** | A feature map plus test files. Kept outside the code history and applied to any run. | used by `test` |

---

## Install

You need Python 3.10 or newer, git 2.31 or newer, and a POSIX shell. There are no
runtime dependencies.

```sh
# with uv (recommended)
uv tool install git+https://github.com/8coolguy/git-intention

# or with pipx
pipx install git+https://github.com/8coolguy/git-intention
```

Either one puts `git-intention` on your PATH, which makes it a git subcommand:

```sh
git intention -h      # use -h: `git intention --help` makes git look for a man page
```

<details>
<summary>Install from a local clone (editable, for hacking on it)</summary>

```sh
git clone https://github.com/8coolguy/git-intention ~/dev/git-intention
uv tool install -e ~/dev/git-intention          # or: pipx install -e ~/dev/git-intention

# no uv or pipx? A launcher script also works:
printf '#!/bin/sh\nPYTHONPATH="$HOME/dev/git-intention" exec python3 -m git_intention "$@"\n' \
  > ~/.local/bin/git-intention && chmod +x ~/.local/bin/git-intention
```
</details>

To upgrade, run `uv tool upgrade git-intention` (or `pipx upgrade git-intention`).
Then run `git intention setup` again in each repo, so its hooks and agent
instructions match the new version.

---

## Start a new project with it (5 minutes)

```sh
mkdir todo && cd todo && git init
git intention setup        # the intentions branch, two git hooks, and AGENTS.md for your agent
```

Then open whichever coding agent you like in that folder (Claude Code, Codex,
opencode, …) and work as usual. The agent reads the rules in `AGENTS.md` and files
each of your messages before it starts working:

```
you    > Build a todo CLI in Python with add, list and done commands
agent  : Filed as intention #1.  …writes code, commits, `git intention done`
you    > store the data in ~/.todo.json, not the current directory
agent  : Filed as a clarification on #1.  …fixes, commits…
you    > Add tags to todos and filter by tag
agent  : Filed as intention #2.  …
```

Then look at what you have:

```sh
git intention log -p     # intentions on this branch, with prompts, commits and clarifications
git intention tree       # the whole tree, and where each run is
```

Rebuild it with another model, then compare:

```sh
git intention replay run/deepseek --agent opencode --model deepseek-v3
# open opencode in ../todo--run-deepseek and say:
#   Run `git intention next` and follow its instructions until the replay is complete.
git intention test --all
```

You don't need an agent to use any of this. See [By hand](#by-hand).

## Add it to an existing project

Nothing changes in a repo until you run `git intention init` (or `setup`) there,
and your existing history is never rewritten.

```sh
cd my-existing-project
git intention setup
```

From there you have two choices.

**Start recording from now** (the simplest). Your next prompt becomes intention #1.
Replays start at the current commit, so every model begins from your existing code,
which works well for comparing models on new features.

**Make the existing code replayable.** Write a prompt that describes what the
existing code does, and anchor it to an earlier commit with `--base`:

```sh
git intention new --base $(git rev-list --max-parents=0 HEAD) \
  "A Flask app that tracks reading lists: users, books, shelves, and a JSON API for each"
```

- Replays of this intention start at that commit, here your very first one, and
  the model has to rebuild the rest from your description.
- The commits between the base and HEAD can't get trailers without rewriting
  history, so they are **adopted** as intention #1's work.
  - `log` marks them `(adopted)`.
  - `replay --from main@#1` and `test` treat them as #1's result.
- `--base` must be an ancestor of HEAD, and it implies `--root`.

If the project already has an `AGENTS.md` or `CLAUDE.md`, `setup` adds to it
(between `<!-- git-intention:begin -->` and `<!-- git-intention:end -->` markers)
instead of replacing it.

> **Uses husky or pre-commit?** `init` keeps your existing `commit-msg` and
> `post-merge` hooks and runs them first. If a tool later regenerates its hooks (for
> example, husky on `npm install`), run `git intention init` again.

## Remove it from a project

Stop using it, and git behaves exactly as before. To clean up completely:

```sh
git branch -D intentions                 # all data; every hook does nothing without it
git push origin --delete intentions      # if you pushed it
rm .git/hooks/commit-msg .git/hooks/post-merge   # optional; if you had your own hooks first, see below
```

- Deleting the branch is the step that matters. Without it, the hooks stop tagging
  even if you leave them installed.
- If `setup` created `AGENTS.md` and `CLAUDE.md`, delete them. If they already
  existed, delete the git-intention block (and the `@AGENTS.md` line in `CLAUDE.md`).
- `Intention:` and `Clarification:` trailers already in your commits stay. They're
  plain text, and git and other tools ignore them.
- If you had your own `commit-msg` or `post-merge` hook before `init`, it was renamed
  to `<hook>.pre-intention`. Rename it back instead of deleting.

---

## How it fits your workflow

There is one way to connect an agent, and it's the same for every agent:

```sh
git intention setup
```

It writes the filing rules into `AGENTS.md`, which Codex, opencode and many other
agents read on their own. It also makes `CLAUDE.md` import it (`@AGENTS.md`), so
Claude Code reads the same rules. Files `setup` creates are added to
`.git/info/exclude`, so they never get into your commits. Using an agent that reads
neither file? Point it at `AGENTS.md` in its own config, or paste the block into its
system prompt.

The rules tell the agent to file each of your messages, word for word, as one of:

| Your message is… | The agent runs | Its commits get |
|---|---|---|
| a new goal any model would need to rebuild the project | `git intention new --commit "<your words>"` | `Intention: <id>` |
| feedback on *its own* output ("that's wrong", "use X instead") | `git intention clarify "<your words>"` | `Clarification: <id>` |
| "keep going" on what it was just doing | `git intention reopen` | the same trailer as before |
| a testable requirement every model must meet | `git intention spec feature add <slug> …` | no trailer |
| a question, an explanation request or a git chore | nothing | no trailer |

The rule of thumb: *would a different model, replaying the earlier prompts, still
need this one?* If yes, it's an intention. If not, it's a clarification. When the
agent finishes your request, it commits and runs `git intention done`.

`new` prints the prompt it saved. If an agent paraphrased you, fix it with
`git intention edit #N`.

### By hand

```sh
git intention new "Build a todo CLI in Python with add/list/done"
git intention new                 # with no text, opens your editor like `git commit`
git intention clarify "store data in ~/.todo.json"
git intention done                # stop tagging: what you commit next isn't part of an intention
git intention reopen              # tag commits with what you last closed again
git intention prompt              # print the current prompt, e.g. to paste into a chat UI
```

### What's automatic and what isn't

- **Commits are tagged while something is open.** `new` opens an intention and
  `clarify` opens a clarification. Until it's closed, a `commit-msg` hook adds
  `Intention: <id>` (or `Clarification: <id>`) to every commit on the branch,
  whoever makes it: you, an agent or your IDE.
- **Closing:** `git intention done`, the next `new` or `clarify`, or a merge that
  moves the branch to another intention. After closing, commits are untagged:
  chores, version bumps and drive-by fixes don't have to belong to an intention.
- **Uncommitted work stays with what's open.** `new` refuses to start while you
  have uncommitted changes, so they can't be credited to the new intention.
  `--commit` commits them to the open item first.
- **Merges are noticed.** A `post-merge` hook, and a check at the start of most
  `git intention` commands, pick up intentions that arrive from other branches. See
  [Pull requests and merges](#pull-requests-and-merges).
- **Agent and model are labels you set.** git-intention never starts an agent, so it
  only knows what you tell it: `replay --agent … --model …`, or
  `git intention runs --agent … --model …` on any branch.

---

## Replay

A replay queues every intention prompt on a new branch. Any agent then works through
them one at a time.

```sh
git intention replay run/deepseek --agent opencode --model deepseek-v3
```

1. Creates the branch `run/deepseek` at the root intention's base commit, in a
   sibling worktree (`../todo--run-deepseek`), so your checkout is untouched and
   many replays can run at once. `--agent` and `--model` are only labels, stored with
   the branch.
2. Open any agent in that worktree and give it one prompt:

   > Run `git intention next` and follow its instructions until the replay is complete.

3. Each `git intention next` prints the next prompt, word for word, with
   instructions to implement it, commit, and run `next` again. It commits anything
   left over, and its last call says the replay is complete. **Clarifications are
   never shown.**

While a replay is in progress, `new` is refused and every commit on the branch is
tagged with the intention being replayed.

**Unattended**, with any agent CLI that takes a prompt as an argument:

```sh
cd ../todo--run-deepseek
while p=$(git intention next --print); do opencode run "$p"; done
```

`next --print` prints only the raw prompt, and exits with status 1 once the replay
is complete. The same loop works with `claude -p`, `codex exec` or your own script,
so running many models is a loop over `replay` and this.

> **Sandboxes.** The agent has to be able to commit. In a replay worktree, git's
> data is in the main repo's `.git` directory, outside the worktree. Codex's
> `workspace-write` sandbox keeps `.git` read-only, so `git commit` and `next` fail
> there. Run such agents with approvals, or unsandboxed inside a container or VM.

| You want to… | Command |
|---|---|
| Keep good work up to #3, redo the rest | `git intention replay run/b --from main@#3` |
| Replay only up to an intention | `--tip #2` |
| Check out in place, not a worktree | `--here` |
| Choose the worktree folder | `--worktree DIR` |
| Pick up after the agent stopped | Start the agent again in the worktree with the same prompt. `next` continues where the run is. |
| Stop a replay | `git intention replay --abort` (inside the run) |
| List runs for a script | `git intention runs --json` |

**A replayed branch is a normal run.** Once the replay is complete you can keep
working on it: `git intention new` there adds a child intention, which branches the
tree. Branches you make from it with plain `git checkout -b` keep their place in the
tree.

**Branching the tree on purpose:**

```sh
git intention fork alt --at #2      # new branch at the end of intention #2
git intention new "Add priorities instead of due dates"   # sibling of #3
```

---

## Pull requests and merges

Feature branches and pull requests work like any other branch. Intentions follow
the commits that carry them.

| The pull request… | What happens | You run |
|---|---|---|
| was made with git-intention (its commits carry `Intention:`) | When it's merged, the target branch's head moves to that intention. | nothing |
| is one of two sibling branches merged into the same target | A **merge node** joins them. Replays rebuild both, in merge order. | nothing |
| has no intention, but should be one | It becomes an intention whose prompt is the PR title. Its commits are attached as the work. | `git intention new --pr 42 [--body]` |
| fixes something from an earlier intention | It becomes a clarification of that intention. Where that intention ended doesn't move. | `git intention clarify --pr 43 --on #1` |
| is a chore (dependencies, CI, typos) | Its commits stay untagged. | nothing |

```
main:   #1 ─ #2 ─┬─ #3a "due dates" ──┬─ ⑂ merge node   ← main's head
                 └─ #3b "tags" ───────┘
replay of main:  #1, #2, #3a, #3b   (the merge node has no prompt)
```

- **The records travel separately from the code.** A pull request's commits carry
  only ids. The intentions themselves are on the author's `intentions` branch, so
  the author runs `git intention push`, and you run `git intention pull`. If a
  merged commit names an intention you don't have yet, you get a warning telling you
  to pull.
- **All three GitHub merge methods work.** A merge commit carries the intentions
  of the commits it brings in. A rebase keeps the trailers. A squash works as long
  as the squash message keeps the commit messages, which is GitHub's default. If
  your repo squashes with the PR title only, the ids are lost; put the
  `Intention: <id>` line in the PR description and use "title and description".
- **When merges are noticed:** a `post-merge` hook runs on `git merge` and
  `git pull`. Most `git intention` commands also check for new merges first, which
  covers `pull --rebase` and merges done on GitHub.
- **No `gh`?** Use `--commits A..B` (or one commit) instead of `--pr`, with the
  prompt as text: `git intention new --commits main~3..main "Add CSV export"`.
- **A late clarification** (a fix to #1 that lands after #3) is shown under #1 in
  `log`, marked "landed after #3". Tests and forks at #1 still use the commit where
  #1 originally ended.

---

## Specs: feature map and tests

Specs are the yardstick for every run. They're stored on the `intentions` branch, not
in your code, so a replay can't change them.

```sh
git intention spec feature add tags -t "Todos can be tagged and filtered" --on #2
git intention spec test add tests/test_tags.py --feature tags --move   # --move: keep it out of this run's code
git intention spec command "pytest -q {tests}"      # {tests} = the feature's test files
git intention config test_setup "pip install -e ."  # optional, runs once per test checkout

git intention test --all            # every finished run, at its tip
git intention test --all --each     # ...and at the end of every intention
git intention test run/codex -v     # one run, with output for failures
git intention spec apply            # write the spec tests into your working tree
```

```
feature  main         run/sonnet   run/codex
add      pass         pass         pass
tags     pass         fail         pass
passed   2/2          1/2          2/2
```

For each run, `test` checks out the commit in a temporary worktree, copies in the
spec files for features that apply there, and runs each feature's command (pass
means exit code 0). A feature tied to intention #2 only counts at #2 and later on
that run's path.

> **Open question.** Using the same tests for every model at every intention
> assumes they all build the same interface. Black-box tests (through the CLI or
> HTTP surface the prompts name) hold up best. See
> [docs/OPEN_QUESTIONS.md](docs/OPEN_QUESTIONS.md).

---


## Command reference

| Command | What it does |
|---|---|
| `init` | Set up the repo: the `intentions` branch, the `commit-msg` and `post-merge` hooks, and a base commit if the repo is empty. Safe to run again. |
| `setup` | `init`, plus the agent instructions in `AGENTS.md` (imported by `CLAUDE.md`). Safe to run again. |
| `status` (or no command) | Current branch, intention, what's open, replay progress |
| `new [TEXT] [-t TITLE] [--commit] [--root]` | Add an intention after the current one and open it (`-` reads the prompt from stdin) |
| `new --base COMMIT [TEXT]` | Start a new tree whose replays begin at an earlier commit, adopting the commits since |
| `new --pr N [--body]` / `new --commits RANGE TEXT` | Record work that's already committed (a merged PR, or a range) as an intention |
| `clarify [TEXT] [--on ID]` | Attach a clarification and open it |
| `clarify --pr N [--on ID] [--body]` / `clarify --commits RANGE TEXT` | Record committed work as a clarification |
| `done` | Close the open intention or clarification; later commits stay untagged |
| `reopen` | Open the last closed item again |
| `edit ID [-t TITLE] [-e]` | Fix an intention's title or prompt (affects future replays) |
| `prompt [ID]` | Print a raw prompt |
| `log [BRANCH] [-p]` | A run's intentions with their commits (tagged, untagged, adopted) and clarifications |
| `tree [-v]` | The whole tree and every run's head |
| `show [ID]` | One intention: prompt, runs, clarifications, features |
| `runs [--json]` / `runs --agent A --model M [--note N]` | List runs, or label the current one |
| `fork BRANCH [--at ID] [--worktree DIR]` | Branch the tree at the end of an intention |
| `replay BRANCH [--agent A] [--model M] [--from B@ID] [--tip ID] [--worktree DIR \| --here]` | Queue every prompt on a new branch for an agent to rebuild |
| `replay --abort` | Drop the rest of the queue on this branch |
| `next [--print]` | Show the next replay prompt (`--print`: only the prompt, exit 1 when complete) |
| `spec [list]` | Show the feature map |
| `spec feature add\|set\|rm SLUG …` | Manage features |
| `spec test add\|rm PATH… --feature SLUG [--move]` | Manage spec test files |
| `spec command CMD [--feature SLUG]` | Default or per-feature test command |
| `spec apply [SLUG…]` | Write spec files into the working tree |
| `test [BRANCH…] [--all] [--each] [--at ID] [-v] [--json]` | Run specs against runs |
| `config [KEY [JSON]]` | Show or set config |
| `push [REMOTE]` / `pull [REMOTE]` | Sync the `intentions` branch |

You can refer to an intention by an id prefix (`3f2a`), by its position on the
current branch's path (`#2`), or as `@`, the current intention.

---

## Configuration

Config lives in `config.json` on the `intentions` branch, so it's shared with
everyone who pulls the branch. Use `git intention config` to see everything.

```sh
git intention config test_command '"pytest -q {tests}"'   # same as `spec command`
git intention config test_setup '"pip install -e ."'      # runs once in each test checkout
git intention config test_timeout 900                     # seconds per command
```

There's no agent configuration: git-intention never runs an agent.

---

## How it works

Everything is stored on an orphan branch called `intentions`. It is never checked
out: `git intention` writes to it with git plumbing, so it's visible from every
branch and worktree and never shows up in your code history.

```
intentions/<id>.json                  prompt, title, parent; roots also: base commit, adopted commit;
                                      merge nodes: kind "merge" and the merged parents
runs/<branch>.json                    head intention, replay queue, agent and model labels,
                                      fork origin, the commit each intention started at
clarifications/<intention>/<id>.json  text, branch, model; attached commits for --pr/--commits
specs/features.json                   the feature map
specs/files/<path>                    spec test files
config.json                           test settings
```

- **Linking commits:** by their `Intention:` and `Clarification:` trailers, or by
  the commit list of an intention recorded with `--pr`/`--commits`.
- **Where an intention ends:** an intention's span on a branch starts where it
  started (its first tagged commit, or the commit it was created on) and runs until
  the next intention on the path starts. Untagged commits and clarifications belong
  to the span they land in.
- **Merge nodes:** an intention can have more than one parent. Its replay order puts
  the first parent's ancestors first, then what each merged parent adds.
- **Sharing:** `git intention push` and `pull` sync the data. A pull fast-forwards
  when it can. Otherwise it merges file by file, and when both sides changed the
  same file, your local copy wins and is reported.
- **Local-only state:** what's open on each branch and the last test results are
  kept in `.git/intention/`. What's open isn't shared: a commit you make on another
  machine is untagged until you `new`, `clarify` or `reopen` there.

More detail and the reasoning behind the choices: [docs/DESIGN.md](docs/DESIGN.md).

---

## Troubleshooting

| Symptom | Fix |
|---|---|
| `git: 'intention' is not a git command` | `git-intention` isn't on your PATH. Check `which git-intention`; for uv, run `uv tool update-shell`. |
| `git intention --help` says "No manual entry" | Use `git intention -h`. |
| The agent doesn't file your prompts | Check that it reads `AGENTS.md` (or `CLAUDE.md`); run `git intention setup` again. You can always file one yourself with `git intention new "…"`. |
| Commits aren't tagged | Check `git intention status`: if nothing is open, that's on purpose (`reopen` opens it again). Otherwise run `git intention init` again to reinstall the hooks. Commits made with `--no-verify` skip hooks. |
| "mention intention(s) … that aren't in your intentions branch" | Someone merged work recorded in their clone. Run `git intention pull`. |
| `new` says there are uncommitted changes | Commit them, or use `new --commit` to commit them to what's open. |
| A replay agent can't commit or run `next` | Its sandbox makes `.git` read-only. See the sandbox note under [Replay](#replay). |
| A replay stopped partway | Start the agent again in its worktree with the same one-line prompt. |
| Pushing the data | `git intention push`. Your code branches are pushed separately, as usual. |

## Limitations

- **Filing depends on the agent following `AGENTS.md`.** Nothing captures your
  prompt automatically, so an agent can skip a message or paraphrase it. `log -p`
  shows what was saved, and `edit` fixes it.
- **A replaying agent could cheat** by reading the `intentions` branch or other
  runs' branches. The instructions tell it not to; a container that only sees its
  own worktree enforces it.
- **Spans follow first-parent history.** A merge commit stands for everything it
  brings in; the commits on the merged side aren't placed one by one.
- **Squash merges with the PR title only lose the trailers.** See
  [Pull requests and merges](#pull-requests-and-merges).
- **Tests are shell commands.** Pass or fail is the exit code. There's no graded
  scoring yet.
- **Tested on Linux.** macOS should work. Windows is untested.

## Development

```sh
git clone https://github.com/8coolguy/git-intention && cd git-intention
python3 -m unittest discover -s tests -v     # end-to-end tests against temporary repos
```

The code is in `git_intention/`:

- `store.py`: plumbing reads and writes
- `core.py`: intentions, runs, open/close, merges, replay, specs
- `hooks.py`: git hooks, status text, agent instructions
- `cli.py`: the command line
- `assets/AGENTS-snippet.md`: the instructions `setup` writes for agents

## License

MIT. See [LICENSE](LICENSE).
