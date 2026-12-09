# git-intention

Save the prompts behind your code. Replay them with any model. Test every model's
result against the same specs.

```
intentions (a tree):  #1 todo CLI ─▶ #2 add tags ─▶ #3 add due dates
                                   └▶ #3' add priorities          (forked)

runs (branches):      main        base─a─a─┼─b─┼─c          ← you + Opus
                      run/sonnet  base─s───┼─s─┼─s─s        ← replayed
                      run/codex   base─x─x─┼─x─┼─x          ← replayed
                         └ clarification on #2: "tags are case-insensitive" (codex only)

spec (fixed):         features.json + tests ──▶ git intention test --all
```

| Concept | What it is | Replayed? |
|---|---|---|
| **Intention** | A prompt that sets a goal. Points at its parent, so intentions form a tree. | yes |
| **Run** | A branch that follows one path through the tree. Its commits carry `Intention: <id>` trailers. | — |
| **Clarification** | A follow-up for one intention on one run, usually fixing that model's output. | **no** |
| **Spec** | A feature map plus test files, kept outside the code history and applied to any run. | used by `test` |

## Install

```sh
pipx install -e ~/dev/git-intention     # provides `git-intention`, so `git intention` works
```

Or put a launcher on your PATH that runs it from source (this is how it's installed on this machine):

```sh
printf '#!/bin/sh\nPYTHONPATH="$HOME/dev/git-intention" exec python3 -m git_intention "$@"\n' > ~/.local/bin/git-intention
chmod +x ~/.local/bin/git-intention
```

For help, use `git intention -h` (`--help` makes git look for a man page).

## Quick start (by hand)

```sh
git intention init
git intention new "Build a todo CLI in Python with add/list/done commands"
# ...code, commit (commits are tagged automatically)...
git intention clarify "store data in ~/.todo.json, not the cwd"   # model-specific, never replayed
git intention new "Add tags to todos and filter by tag"
git intention log            # intentions, their commits and clarifications
git intention tree           # the whole tree and where every run's head is
```

Running `new` with no text opens your editor, the same way `git commit` does.
`git intention prompt` prints the current prompt so you can paste it.

## With an agent (seamless)

```sh
git intention setup claude            # this repo only, nothing committed
git intention setup claude --global   # every repo (it does nothing where `init` hasn't run)
git intention setup agents-md         # instructions for Codex and other AGENTS.md readers
```

`setup claude` installs:

- **A `UserPromptSubmit` hook** that saves each prompt you type to a local inbox
  and asks the agent to file it.
- **A `SessionStart` hook** that tells the agent where you are and records the
  model on the run.
- **The `git-intention` skill**, which teaches the agent the rules:

| Your prompt is… | Agent runs |
|---|---|
| a new goal any model would need | `git intention new --inbox N --commit` |
| feedback on *its* output | `git intention clarify --inbox N` |
| a testable requirement | `git intention spec feature add <slug> --inbox N` |
| a question or chore | `git intention inbox drop N` |

Commit tagging is done by a `commit-msg` git hook, so whatever commits (you, an
agent, an IDE) is tagged with the current intention.

Agents without hooks can call `git intention capture "<prompt>"` (or the commands
above) themselves. `git intention inbox` shows anything left unfiled.

## Replay with other models

```sh
git intention replay run/sonnet --agent claude --model sonnet
git intention replay run/codex  --agent codex  --model gpt-5-codex
```

- Each replay makes a new branch at the root's base commit, in a sibling worktree
  (`../proj--run-sonnet`), so several runs can go at once.
- It feeds every intention on the path, in order, without clarifications.
- It commits after each intention.
- Agents run with `GIT_INTENTION_REPLAY=1`, so their own hooks don't record anything.

Other ways to replay:

- **Manual or any other agent:** `git intention replay run/mine --manual`, then
  `git intention next` in the worktree to show each prompt. `git intention next --print | some-agent`
  pipes it instead.
- **Keep good work:** `--from main@#3` starts from main's commit at the end of
  intention #3 and replays only the rest.
- **Branch the tree:** `git intention fork alt --at #2` puts a branch at the end of
  #2. A `new` on it adds a sibling of #3.
- **Keep going after a replay:** a replayed branch is a normal run. When the queue
  is empty, `git intention new` on it adds a child to the tree, and branches made
  from it with plain `git checkout -b` keep their place too.

Agents are defined in config, and you can add more:

```sh
git intention config agents.aider '{"cmd": ["aider", "--yes", "--message", "{prompt}"], "model_args": ["--model", "{model}"]}'
```

## Specs: feature map and tests

```sh
git intention spec feature add tags -t "Tags filter todos" --on #2   # applies from intention #2 on
git intention spec test add tests/test_tags.py --feature tags --move   # stored in the spec, removed from your tree
git intention spec command "pytest -q {tests}"
git intention config test_setup "pip install -e ."                     # optional, once per test worktree

git intention test --all           # matrix: features × runs at each run's tip
git intention test --all --each    # ...at the end of every intention
git intention test run/codex -v    # show output of failures
```

How `test` works:

- It checks out the run's commit in a throwaway worktree, copies in the spec files
  for features whose intention is on that run's path, and runs each feature's command.
- Specs live on the `intentions` branch, so a replay can't change them.
- `git intention spec apply` writes them into your working tree so you can work against them.

## Storage

Everything goes on an orphan branch, `intentions`. It's never checked out; git
plumbing writes to it directly, so it's visible from every branch and worktree.

```
intentions/<id>.json                  prompt, title, parent, base commit (roots)
runs/<branch>.json                    head intention, replay queue, agent, model, fork origin
clarifications/<intention>/<id>.json  text, branch, model
specs/features.json                   feature map
specs/files/<path>                    spec test files
config.json                           test command, agents
```

- Sync with `git intention push` and `git intention pull`. A pull merges per file;
  if the same file changed on both sides, the local copy wins.
- Local-only state (the inbox and the last test results) lives in `.git/intention/`.

## Development

```sh
python3 -m unittest discover -s tests -v
```

There are no runtime dependencies (Python ≥ 3.10, git ≥ 2.31). See
[docs/DESIGN.md](docs/DESIGN.md) and [docs/OPEN_QUESTIONS.md](docs/OPEN_QUESTIONS.md).
