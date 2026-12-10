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
Then run `git intention init` (and `git intention setup claude`, if you use it) again
in each repo, so its hooks and the agent skill match the new version.

---

## Start a new project with it (5 minutes)

```sh
mkdir todo && cd todo && git init
git intention init                 # creates the intentions branch and two git hooks
git intention setup claude         # optional: let Claude Code file prompts for you
claude                             # work as usual
```

From here you just talk to your agent. Each prompt you type is captured, and the
agent files it before it starts working:

```
you    > Build a todo CLI in Python with add, list and done commands
agent  : Filed as intention #1 (3f2a9c1e).  …writes code, commits…
you    > store the data in ~/.todo.json, not the current directory
agent  : Filed as a clarification on #1.  …fixes, commits…
you    > Add tags to todos and filter by tag
agent  : Filed as intention #2 (b71d04aa).  …
```

Then look at what you have:

```sh
git intention log -p     # intentions on this branch, with prompts, commits and clarifications
git intention tree       # the whole tree, and where each run is
```

Rebuild it with another model and compare:

```sh
git intention replay run/sonnet --agent claude --model sonnet
git intention replay run/codex  --agent codex
git intention test --all
```

You don't need an agent hook to use any of this. See [By hand](#by-hand).

## Add it to an existing project

Nothing changes in a repo until you run `git intention init` there, and your
existing history is never rewritten.

```sh
cd my-existing-project
git intention init
```

From there you have two choices.

**Start recording from now** (the simplest). Your next prompt becomes intention #1.
Replays start at the current commit, so every model begins from your existing code,
which works well for comparing models on new features.

```sh
git intention new "Add CSV export to the reports page"
```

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

> **Uses husky or pre-commit?** `init` keeps your existing `commit-msg` and
> `post-merge` hooks and runs them first. If a tool later regenerates its hooks (for
> example, husky on `npm install`), run `git intention init` again.

## Remove it from a project

Stop using it, and git behaves exactly as before. To clean up completely:

```sh
git branch -D intentions                 # all data; every hook does nothing without it
git push origin --delete intentions      # if you pushed it
rm .git/hooks/commit-msg .git/hooks/post-merge   # optional; if you had your own hooks first, see below
rm -rf .claude/skills/git-intention      # optional, only if you ran `setup claude`
```

Deleting the branch is the step that matters:

- Without it, the commit hook stops tagging and the Claude hooks stop capturing,
  even if you leave them installed.
- What's left is harmless: two small hook scripts, and the hook entries in
  `.claude/settings.local.json`, which you can delete.
- `Intention:` and `Clarification:` trailers already in your commits stay. They're
  plain text, and git and other tools ignore them.
- If you had your own `commit-msg` or `post-merge` hook before `init`, it was renamed
  to `<hook>.pre-intention`. Rename it back instead of deleting.

---

## How it fits your workflow

### With Claude Code (automatic)

```sh
git intention setup claude            # this repo only
git intention setup claude --global   # every repo; does nothing in repos without `git intention init`
```

This installs four things:

- **A `UserPromptSubmit` hook** that saves each prompt to a local inbox and asks the agent to file it.
- **A `SessionStart` hook** that tells the agent which intention you're on and records the model on the run.
- **A `Stop` hook** that closes what the agent filed when its turn ends, once its work is committed.
- **The `git-intention` skill**, which holds the filing rules:

| Your prompt is… | The agent runs | Commits in that turn get |
|---|---|---|
| a new goal any model would need to rebuild the project | `git intention new --inbox N --commit` | `Intention: <id>` |
| feedback on *its own* output ("that's wrong", "use X instead") | `git intention clarify --inbox N` | `Clarification: <id>` |
| "keep going" on what it was just doing | `git intention reopen --inbox N` | the same trailer as last turn |
| a testable requirement every model must meet | `git intention spec feature add <slug> --inbox N` | no trailer |
| a question, an explanation request or a git chore | `git intention inbox drop N` | no trailer |

The last two don't open anything, so their commits stay untagged (unless you
opened something by hand that is still open).

The rule of thumb the skill uses: *would a different model, replaying the earlier
prompts, still need this one?* If yes, it's an intention. If not, it's a
clarification.

Per-repo setup writes `.claude/settings.local.json` and
`.claude/skills/git-intention/` and adds both to `.git/info/exclude`, so they never
get into your commits.

### With Codex and other agents

```sh
git intention setup agents-md     # adds the filing rules to AGENTS.md
```

Agents without prompt hooks follow those instructions and call `git intention new`,
`clarify` and, when they finish, `done` themselves. You can also wire any agent's own
hook to `git intention capture "<prompt>"`, which puts the prompt in the inbox.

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
- **Closing:** the next `new` or `clarify`, `git intention done`, a merge that moves
  the branch to another intention, or the end of an agent's turn. The Claude `Stop`
  hook closes only what that session filed, and only once its work is committed, so
  an intention you open by hand stays open across agent turns. After closing,
  commits are untagged: chores, version bumps and drive-by fixes don't have to
  belong to an intention.
- **Uncommitted work stays with what's open.** `new` refuses to start while you
  have uncommitted changes, so they can't be credited to the new intention.
  `--commit` commits them to the open item first.
- **Merges are noticed.** A `post-merge` hook, and a check at the start of most
  `git intention` commands, pick up intentions that arrive from other branches. See
  [Pull requests and merges](#pull-requests-and-merges).
- **Labelling a run is up to you.** If the model wasn't recorded (as with
  `claude -p`), run `git intention runs --model opus --agent claude`.

---

## Replay

```sh
git intention replay run/sonnet --agent claude --model sonnet
```

1. Creates the branch `run/sonnet` at the root intention's base commit, in a sibling
   worktree (`../todo--run-sonnet`), so your checkout is untouched and several
   replays can run at once.
2. Feeds each intention's prompt, word for word and in order. **Clarifications are
   never sent.**
3. Commits after each intention, tagged with it.

The replaying agent runs with `GIT_INTENTION_REPLAY=1`, so its own hooks don't
record anything.

| You want to… | Command |
|---|---|
| Replay with another agent | `--agent codex`. Agents are defined in config; see [Configuration](#configuration). |
| Drive any agent yourself | `git intention replay run/mine --manual`, then `git intention next` in the worktree for each step |
| Pipe prompts into a CLI | `git intention next --print \| your-agent` |
| Keep good work up to #3, redo the rest | `git intention replay run/b --from main@#3 --agent claude` |
| Replay only up to an intention | `--tip #2` |
| Check out in place, not a worktree | `--here` |
| Pick up after the agent failed | `git intention replay --resume` (inside the run) |
| Stop a replay | `git intention replay --abort` |

**A replayed branch is a normal run.** Once its queue is empty you can keep working
on it: `git intention new` there adds a child intention, which branches the tree.
Branches you make from it with plain `git checkout -b` keep their place in the tree.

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
| `status` (or no command) | Current branch, intention, what's open, replay queue, inbox |
| `new [TEXT] [-t TITLE] [--commit] [--inbox N] [--root]` | Add an intention after the current one |
| `new --base COMMIT [TEXT]` | Start a new tree whose replays begin at an earlier commit, adopting the commits since |
| `new --pr N [--body]` / `new --commits RANGE TEXT` | Record work that's already committed (a merged PR, or a range) as an intention |
| `clarify [TEXT] [--on ID] [--inbox N] [--send]` | Attach a clarification and open it. `--send` also passes it to the run's agent. |
| `clarify --pr N [--on ID] [--body]` / `clarify --commits RANGE TEXT` | Record committed work as a clarification |
| `done` | Close the open intention or clarification; later commits stay untagged |
| `reopen [--inbox N]` | Open the last closed item again |
| `edit ID [-t TITLE] [-e]` | Fix an intention's title or prompt (affects future replays) |
| `prompt [ID]` | Print a raw prompt |
| `log [BRANCH] [-p]` | A run's intentions with their commits (tagged, untagged, adopted) and clarifications |
| `tree [-v]` | The whole tree and every run's head |
| `show [ID]` | One intention: prompt, runs, clarifications, features |
| `runs [--model M --agent A --note N]` | List runs, or label the current one |
| `fork BRANCH [--at ID] [--worktree DIR]` | Branch the tree at the end of an intention |
| `replay BRANCH [--agent A] [--model M] [--from B@ID] [--tip ID] [--manual] [--here]` | Rebuild the project from the prompts |
| `replay --resume` / `--abort` | Continue or stop the replay on this branch |
| `next [--print]` | Move a manual replay to its next intention |
| `inbox [show\|drop\|clear] [N…]` | Prompts captured by hooks and not yet filed |
| `capture [TEXT]` | Put a prompt in the inbox (for your own hooks) |
| `spec [list]` | Show the feature map |
| `spec feature add\|set\|rm SLUG …` | Manage features |
| `spec test add\|rm PATH… --feature SLUG [--move]` | Manage spec test files |
| `spec command CMD [--feature SLUG]` | Default or per-feature test command |
| `spec apply [SLUG…]` | Write spec files into the working tree |
| `test [BRANCH…] [--all] [--each] [--at ID] [-v] [--json]` | Run specs against runs |
| `config [KEY [JSON]]` | Show or set config |
| `push [REMOTE]` / `pull [REMOTE]` | Sync the `intentions` branch |
| `setup claude [--global]` / `setup agents-md` | Connect an agent |

You can refer to an intention by an id prefix (`3f2a`), by its position on the
current branch's path (`#2`), or as `@`, the current intention.

---

## Configuration

Config lives in `config.json` on the `intentions` branch, so it's shared with
everyone who pulls the branch. Use `git intention config` to see everything.

```sh
git intention config test_command '"pytest -q {tests}"'
git intention config test_timeout 900

# add an agent: {prompt} is replaced inline; without it the prompt goes to stdin
git intention config agents.aider \
  '{"cmd": ["aider", "--yes", "--message", "{prompt}"], "model_args": ["--model", "{model}"]}'
```

Built-in agents:

| Agent | Command |
|---|---|
| `claude` | `claude -p --dangerously-skip-permissions [--model M]`, prompt on stdin |
| `codex` | `codex exec --full-auto [-m M] "<prompt>"` |

Both skip permission prompts so a replay can run unattended. It runs in its own
worktree, but override the command if you want a tighter sandbox.

---

## How it works

Everything is stored on an orphan branch called `intentions`. It is never checked
out: `git intention` writes to it with git plumbing, so it's visible from every
branch and worktree and never shows up in your code history.

```
intentions/<id>.json                  prompt, title, parent; roots also: base commit, adopted commit;
                                      merge nodes: kind "merge" and the merged parents
runs/<branch>.json                    head intention, replay queue, agent, model, fork origin,
                                      the commit each intention started at
clarifications/<intention>/<id>.json  text, branch, model; attached commits for --pr/--commits
specs/features.json                   the feature map
specs/files/<path>                    spec test files
config.json                           test command, agents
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
- **Local-only state:** the inbox, what's open on each branch, and the last test
  results are kept in `.git/intention/`. What's open isn't shared: a commit you make
  on another machine is untagged until you `new`, `clarify` or `reopen` there.

More detail and the reasoning behind the choices: [docs/DESIGN.md](docs/DESIGN.md).

---

## Troubleshooting

| Symptom | Fix |
|---|---|
| `git: 'intention' is not a git command` | `git-intention` isn't on your PATH. Check `which git-intention`; for uv, run `uv tool update-shell`. |
| `git intention --help` says "No manual entry" | Use `git intention -h`. |
| Commits aren't tagged | Check `git intention status`: if nothing is open, that's on purpose (`reopen` opens it again). Otherwise run `git intention init` again to reinstall the hooks. Commits made with `--no-verify` skip hooks. |
| "mention intention(s) … that aren't in your intentions branch" | Someone merged work recorded in their clone. Run `git intention pull`. |
| `new` says there are uncommitted changes | Commit them, or use `new --commit` to commit them to what's open. |
| The agent didn't file a prompt | Check `git intention inbox`, then file it yourself: `git intention new --inbox N`. |
| A replay stopped partway | `cd` into its worktree, fix things, then run `git intention replay --resume`. |
| Pushing the data | `git intention push`. Your code branches are pushed separately, as usual. |

## Limitations

- **Spans follow first-parent history.** A merge commit stands for everything it
  brings in; the commits on the merged side aren't placed one by one.
- **Squash merges with the PR title only lose the trailers.** See
  [Pull requests and merges](#pull-requests-and-merges).
- **Tests are shell commands.** Pass or fail is the exit code. There's no
  LLM-judged scoring yet.
- **No automatic model recording in Claude's `-p` mode.** Label the run with
  `git intention runs --model`.
- **Tested on Linux.** macOS should work. Windows is untested.

## Development

```sh
git clone https://github.com/8coolguy/git-intention && cd git-intention
python3 -m unittest discover -s tests -v     # end-to-end tests against temporary repos
```

The code is in `git_intention/`:

- `store.py`: plumbing reads and writes
- `core.py`: intentions, runs, open/close, merges, replay, specs
- `hooks.py`: git and agent hooks, setup
- `cli.py`: the command line
- `assets/`: the agent skill and AGENTS.md snippet

## License

MIT. See [LICENSE](LICENSE).
