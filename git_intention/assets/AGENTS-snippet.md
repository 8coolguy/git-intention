## git-intention

This repo records the user's prompts with `git intention`, so other models can replay them.

Unless `GIT_INTENTION_REPLAY=1` is set, file every user message **before starting the work** as exactly one of:

- **New goal** that any model rebuilding the project would need: `git intention new --commit "<the user's exact words>"`
- **Clarification** of your own output (a fix, a correction, "no, I meant…"); it is not replayed: `git intention clarify "<text>"`
- **Spec**, a testable requirement every model must meet: `git intention spec feature add <slug> -t "<title>" -d "<requirement>"`
- **Nothing**: questions, explanations, git chores.

Test for intention vs clarification: would a different model, replaying the earlier prompts, still need this prompt?

Commit when the work for an intention is done. A git hook adds the `Intention:` trailer for you. Never edit the `intentions` branch.
Shared tests: `git intention spec test add <file> --feature <slug>`. Check where you are with `git intention status`.
