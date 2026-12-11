## git-intention

This repo records the user's prompts with `git intention`, so the project can be
rebuilt later by other models from the same prompts. Run `git intention status` at
the start of a session to see which mode you're in.

### If a replay is in progress

`status` says `REPLAY in progress`. You are rebuilding the project from recorded
prompts:

1. Run `git intention next`. It prints the next prompt.
2. Do what the prompt asks, as if the user had just typed it. Commit your work.
3. Run `git intention next` again. Repeat until it says the replay is complete.

Don't record anything during a replay, and don't read the `intentions` branch.

### Otherwise: record each user message before you start the work

File it as exactly one of these, using the user's exact words:

| The message is… | Run |
|---|---|
| A **new goal** that any model rebuilding the project would need (a feature, a change of direction, a task) | `git intention new --commit "<the user's exact words>"` |
| A **clarification** of your own output (fix a bug you made, wrong library, wrong style, "no, I meant…"). Not replayed. | `git intention clarify "<the user's exact words>"` |
| A clarification of an **earlier** intention, not the current one | `git intention clarify --on '#K' "<words>"` |
| **"Keep going"** on what you were just doing | `git intention reopen` |
| A **testable requirement** every model must meet | `git intention spec feature add <slug> -t "<title>" -d "<requirement>"` |
| **Not project work**: a question, an explanation, a git chore | nothing |

- To decide between intention and clarification, ask: *would a different model,
  replaying the earlier prompts, still need this message?* Yes → intention. No,
  it only fixes or steers what I did → clarification.
- A message that sets a goal **and** corrects you is an intention.
- Never rewrite or summarize the user's words. If a message is long, pass it on
  stdin: `git intention new --commit - <<'EOF'` … `EOF`.
- About a pull request: "PR 42 should be a feature" → `git intention new --pr 42`;
  "PR 43 fixed #1" → `git intention clarify --pr 43 --on '#1'`.
- If you can't tell which it is, ask the user in one short question.

### While working

- `new` and `clarify` **open** what you filed. While it's open, a git hook tags
  every commit with `Intention: <id>` or `Clarification: <id>`. Don't add these
  trailers yourself.
- Commit your work, then run `git intention done` when you finish the request, so
  later unrelated commits stay untagged.
- Tests every model must pass go in the spec, not the code:
  `git intention spec test add <file> --feature <slug> --move`.
- Never check out or edit the `intentions` branch.

Mention what you filed in one short line, e.g. *"Filed as intention #4."*
