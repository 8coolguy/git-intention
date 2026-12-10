---
name: git-intention
description: Record the user's prompts as git intentions, clarifications or specs so the project can be replayed by other models. Use whenever a repo has git-intention set up (a "[git-intention]" note appears in context), when the user mentions intentions, replays, runs, clarifications or specs, or when an inbox prompt is waiting to be filed.
---

# git-intention

This repo records **why** code exists. Each user prompt that sets a goal becomes an
**intention**. Intentions form a tree, and every branch ("run") follows one path
through it. Other models later **replay** the same intentions from scratch, and
their results are compared using a shared **spec** (a feature map and tests).

Your job is to keep that record accurate without making the user think about it.

## Filing a prompt (do this before you start the work)

When a `[git-intention]` note says a prompt was captured as inbox `#N`, file it as
exactly one of these:

| The prompt is… | Command | Replayed? |
|---|---|---|
| A **new goal**: a feature, change of direction or task that any model should do to rebuild this project | `git intention new --inbox N --commit` | yes |
| A **clarification**: feedback on *your* output (fix this bug you made, wrong library, wrong style, "no, I meant…") | `git intention clarify --inbox N` | no |
| A **continuation**: "keep going", "finish it", "continue" on the work you just did | `git intention reopen --inbox N` | — |
| A **spec**: a requirement that every model's output must meet, which can be tested | `git intention spec feature add <slug> -t "<title>" --inbox N` | used by tests |
| **Not project work**: a question, an explanation, a git chore, chit-chat | `git intention inbox drop N` | no |

How to decide:

- Ask yourself: *"If a different model replayed the earlier prompts, would it still need this prompt?"*
  - Yes → it's an intention.
  - No, because it only fixes or steers what I did → it's a clarification.
- A prompt that both adds a goal **and** corrects you is an intention. Keep the
  user's words unchanged; don't rewrite them.
- If the prompt sets a goal and also states a testable requirement, file it as an
  intention, then add the feature with `-d "<requirement>"` (no `--inbox`).
- A clarification of an **earlier** intention (not the current one) takes
  `--on #K`, e.g. `git intention clarify --inbox N --on #1`.
- About a pull request: "PR 42 should count as a feature" →
  `git intention new --pr 42`; "PR 43 fixed #1" → `git intention clarify --pr 43 --on #1`.
  Drop the inbox prompt afterwards. A PR made with git-intention needs nothing.
- `--commit` commits leftover work from the previous intention, so it isn't
  credited to the new one.
- If you can't tell, ask the user in one short question.

No `[git-intention]` note but the user asks you to record something? Use the same
commands with the text directly: `git intention new "<prompt>"`,
`git intention clarify "<text>"`.

## While working

- `new` and `clarify` **open** what you filed: until it closes, a git hook tags each
  commit with `Intention: <id>` or `Clarification: <id>`. Don't add these trailers
  yourself.
- **Commit your work before your turn ends.** It closes when your turn ends (if
  your work is committed), so commits made after that are untagged. Agents without
  a Stop hook run `git intention done` when they finish.
- Work that isn't part of the user's goal, like a dependency bump the user asked for
  in passing, goes in after `git intention done` so it stays untagged.
- Don't check out or edit the `intentions` branch. It's managed by the tool.
- Tests the user wants every model to pass belong in the spec:
  - Add the file: `git intention spec test add tests/test_x.py --feature <slug>`.
  - Use `--move` if the file shouldn't be part of this run's own code.
  - Set the command once: `git intention spec command "pytest -q {tests}"`.
- If `GIT_INTENTION_REPLAY=1` is set, you are being replayed. Record nothing; just
  do the task.

## Useful commands

- `git intention status`: current branch, intention, what's open, inbox.
- `git intention log [-p]`: intentions on this branch with their commits and clarifications.
- `git intention tree`: the whole tree, with each run's head.
- `git intention show [#N|id]`, `git intention prompt [id]`
- `git intention replay <branch> --agent claude --model <m>`: rebuild the project with another model in a sibling worktree.
- `git intention replay <branch> --from <branch>@#N --agent ...`: reuse a run's work up to #N and replay only the rest.
- `git intention fork <branch> --at #N`: branch the tree at an earlier intention.
- `git intention test --all [--each]`: run the spec tests against every run.

Mention what you filed in one short line, e.g. *"Filed as intention #4 (a1b2c3d4)."*
Don't explain the system unless the user asks.
