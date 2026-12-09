"""Git hook (commit tagging), agent hooks (prompt capture) and agent setup."""

from __future__ import annotations

import json
import os
import re
import shutil
import stat
import sys
from importlib import resources

from .core import REPLAY_ENV, TRAILER, IntentionError, Repo
from .gitutil import GitError, common_dir, current_branch, git

MARKER = "# managed-by: git-intention"
TRAILER_LINE = re.compile(r"^[A-Za-z0-9-]+: \S")


def executable() -> str:
    return shutil.which("git-intention") or "git-intention"


# ===================================================================== git hook
def install_git_hook(root: str) -> str:
    hooks_dir = git("rev-parse", "--path-format=absolute", "--git-path", "hooks", cwd=root).strip()
    os.makedirs(hooks_dir, exist_ok=True)
    path = os.path.join(hooks_dir, "commit-msg")
    chained = path + ".pre-intention"
    if os.path.exists(path):
        with open(path) as fh:
            if MARKER in fh.read():
                return "commit-msg hook already installed"
        os.replace(path, chained)
    script = f"""#!/bin/sh
{MARKER}
# Tags each commit with the intention it was made for (trailer `{TRAILER}: <id>`).
if [ -x "$0.pre-intention" ]; then "$0.pre-intention" "$@" || exit $?; fi
if command -v git-intention >/dev/null 2>&1; then
  git-intention hook commit-msg "$1" || true
elif [ -x "{executable()}" ]; then
  "{executable()}" hook commit-msg "$1" || true
fi
exit 0
"""
    with open(path, "w") as fh:
        fh.write(script)
    os.chmod(path, os.stat(path).st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    return "installed commit-msg hook" + (" (chained to your existing hook)" if os.path.exists(chained) else "")


def add_trailer(message: str, iid: str) -> str:
    """Insert the trailer before git's trailing comment/scissors block."""
    lines = message.split("\n")
    cut = len(lines)
    for i, line in enumerate(lines):
        if line.startswith("# ------------------------ >8"):
            cut = i
            break
    body, tail = lines[:cut], lines[cut:]
    # trailing comment lines stay at the end
    while body and (body[-1].startswith("#") or not body[-1].strip()):
        tail.insert(0, body.pop())
    if not any(ln.strip() and not ln.startswith("#") for ln in body):
        return message  # empty message: let git abort as usual
    if any(ln.lower().startswith(f"{TRAILER.lower()}:") for ln in body):
        return message
    # does the message already end with a trailer paragraph (not the subject)?
    start = len(body)
    while start > 0 and body[start - 1].strip():
        start -= 1
    last_para = body[start:]
    in_trailer_block = start > 0 and all(TRAILER_LINE.match(ln) for ln in last_para)
    sep = [] if in_trailer_block else [""]
    return "\n".join(body + sep + [f"{TRAILER}: {iid}"] + tail)


def commit_msg_hook(msg_file: str):
    if os.environ.get("GIT_INTENTION_NO_TAG"):
        return
    try:
        repo = Repo()
        if not repo.initialized:
            return
        branch = current_branch(repo.root)
        if not branch:
            return
        run = repo.get_run(branch)
        head = run["head"] if run else None
        if not head:
            return
        with open(msg_file) as fh:
            message = fh.read()
        updated = add_trailer(message, head)
        if updated != message:
            with open(msg_file, "w") as fh:
                fh.write(updated)
    except (IntentionError, GitError, OSError):
        pass


# ================================================================ agent hooks
def _emit_context(event: str, text: str):
    print(json.dumps({"hookSpecificOutput": {"hookEventName": event, "additionalContext": text}}))


def _repo_for(data: dict) -> Repo | None:
    try:
        repo = Repo(data.get("cwd") or os.getcwd())
    except (IntentionError, GitError):
        return None
    return repo if repo.initialized else None


def describe(repo: Repo) -> str:
    branch = current_branch(repo.root)
    if not branch:
        return "HEAD is detached; git-intention is idle."
    run = repo.get_run(branch)
    parts = [f"branch {branch}"]
    if run and run.get("head"):
        it = repo.intention(run["head"])
        n = len(repo.path_to(run["head"]))
        parts.append(f"current intention #{n} {it['id']} \"{it['title']}\"")
    else:
        parts.append("no intention yet (the next goal will be the root)")
    if run and run.get("queue"):
        parts.append(f"replay in progress, {len(run['queue'])} intentions queued")
    pending = repo.inbox()
    if pending:
        parts.append(f"{len(pending)} unclassified inbox prompt(s): "
                     + ", ".join(f"#{i['n']}" for i in pending))
    return "; ".join(parts)


def claude_prompt_hook():
    """UserPromptSubmit: capture the prompt and ask the agent to classify it."""
    if os.environ.get(REPLAY_ENV):
        return
    try:
        data = json.load(sys.stdin)
    except json.JSONDecodeError:
        return
    prompt = (data.get("prompt") or "").strip()
    if not prompt or prompt.startswith("/"):
        return
    repo = _repo_for(data)
    if not repo:
        return
    n = repo.capture(prompt, agent="claude", session=data.get("session_id"))
    _emit_context("UserPromptSubmit", (
        f"[git-intention] This prompt was captured as inbox #{n} ({describe(repo)}). "
        "Before starting the work, follow the git-intention skill to file it as exactly one of: "
        f"`git intention new --inbox {n} --commit` (a new goal that every model should reproduce), "
        f"`git intention clarify --inbox {n}` (feedback on your own output, not replayed), "
        f"`git intention spec feature add <slug> --inbox {n}` (behavior to test across models), or "
        f"`git intention inbox drop {n}` (a question, chit-chat or git chore). "
        "Commit your work when the intention is done."))


def claude_session_hook():
    """SessionStart: remind the agent that git-intention is active, record the model."""
    if os.environ.get(REPLAY_ENV):
        return
    try:
        data = json.load(sys.stdin)
    except json.JSONDecodeError:
        data = {}
    repo = _repo_for(data)
    if not repo:
        return
    branch = current_branch(repo.root)
    model = data.get("model")
    if isinstance(model, dict):
        model = model.get("id") or model.get("display_name")
    if branch and model:
        run = repo.current_run()
        if run.get("model") != model or run.get("agent") != "claude":
            try:
                repo.set_run(model=model, agent="claude")
            except (IntentionError, GitError):
                pass
    _emit_context("SessionStart", f"[git-intention] Active in this repo: {describe(repo)}. "
                  "Use the git-intention skill to record intentions, clarifications and specs.")


# ====================================================================== setup
def _asset(name: str) -> str:
    return resources.files("git_intention").joinpath("assets", name).read_text()


def _exclude(root: str, patterns: list[str]):
    path = os.path.join(common_dir(root), "info", "exclude")
    os.makedirs(os.path.dirname(path), exist_ok=True)
    existing = open(path).read() if os.path.exists(path) else ""
    missing = [p for p in patterns if p not in existing.splitlines()]
    if missing:
        with open(path, "a") as fh:
            if existing and not existing.endswith("\n"):
                fh.write("\n")
            fh.write("\n".join(missing) + "\n")


def setup_claude(root: str | None, global_: bool) -> list[str]:
    base = os.path.expanduser("~/.claude") if global_ else os.path.join(root, ".claude")
    skill_dir = os.path.join(base, "skills", "git-intention")
    os.makedirs(skill_dir, exist_ok=True)
    with open(os.path.join(skill_dir, "SKILL.md"), "w") as fh:
        fh.write(_asset("SKILL.md"))
    settings_path = os.path.join(base, "settings.json" if global_ else "settings.local.json")
    settings = {}
    if os.path.exists(settings_path):
        with open(settings_path) as fh:
            settings = json.load(fh)
    hooks = settings.setdefault("hooks", {})
    exe = executable()
    for event, sub in (("UserPromptSubmit", "claude-prompt"), ("SessionStart", "claude-session")):
        command = f"{exe} hook {sub}"
        groups = hooks.setdefault(event, [])
        present = any("git-intention" in h.get("command", "") and sub in h.get("command", "")
                      for g in groups for h in g.get("hooks", []))
        if not present:
            groups.append({"hooks": [{"type": "command", "command": command}]})
    with open(settings_path, "w") as fh:
        json.dump(settings, fh, indent=2)
        fh.write("\n")
    notes = [f"wrote skill {skill_dir}/SKILL.md", f"added hooks to {settings_path}"]
    if not global_:
        _exclude(root, ["/.claude/skills/git-intention/", "/.claude/settings.local.json"])
        notes.append("excluded both from git (.git/info/exclude) so they never enter a run's history")
    return notes


def setup_agents_md(root: str) -> list[str]:
    path = os.path.join(root, "AGENTS.md")
    snippet = _asset("AGENTS-snippet.md")
    begin, end = "<!-- git-intention:begin -->", "<!-- git-intention:end -->"
    block = f"{begin}\n{snippet.strip()}\n{end}\n"
    if not os.path.exists(path):
        with open(path, "w") as fh:
            fh.write(block)
        _exclude(root, ["/AGENTS.md"])
        return [f"wrote {path} (excluded from git)"]
    text = open(path).read()
    if begin in text:
        text = text[:text.index(begin)] + block + text[text.index(end) + len(end):].lstrip("\n")
    else:
        text = text.rstrip("\n") + "\n\n" + block
    with open(path, "w") as fh:
        fh.write(text)
    return [f"updated {path} (it already existed, so it is not excluded from git)"]
