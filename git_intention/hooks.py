"""Git hook (commit tagging), agent hooks (prompt capture) and agent setup."""

from __future__ import annotations

import json
import os
import re
import shutil
import stat
import sys
from importlib import resources

from .core import CLAR_TRAILER, REPLAY_ENV, TRAILER, IntentionError, Repo, run_file
from .gitutil import GitError, common_dir, current_branch, git, is_dirty

MARKER = "# managed-by: git-intention"
TRAILER_LINE = re.compile(r"^[A-Za-z0-9-]+: \S")


def executable() -> str:
    return shutil.which("git-intention") or "git-intention"


# ==================================================================== git hooks
GIT_HOOKS = {
    "commit-msg": ('# Tags commits with the open intention or clarification.',
                   'hook commit-msg "$1"'),
    "post-merge": ('# Notices intentions that arrive with a merge or pull.',
                   'hook post-merge "$1"'),
}


def install_git_hook(root: str) -> str:
    hooks_dir = git("rev-parse", "--path-format=absolute", "--git-path", "hooks", cwd=root).strip()
    os.makedirs(hooks_dir, exist_ok=True)
    done, chained = [], []
    for name, (comment, call) in GIT_HOOKS.items():
        path = os.path.join(hooks_dir, name)
        if os.path.exists(path):
            with open(path) as fh:
                if MARKER in fh.read():
                    continue
            os.replace(path, path + ".pre-intention")
            chained.append(name)
        script = f"""#!/bin/sh
{MARKER}
{comment}
if [ -x "$0.pre-intention" ]; then "$0.pre-intention" "$@" || exit $?; fi
if command -v git-intention >/dev/null 2>&1; then
  git-intention {call} || true
elif [ -x "{executable()}" ]; then
  "{executable()}" {call} || true
fi
exit 0
"""
        with open(path, "w") as fh:
            fh.write(script)
        os.chmod(path, os.stat(path).st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
        done.append(name)
    if not done:
        return "git hooks already installed"
    note = f"installed {' and '.join(done)} hook{'s' if len(done) > 1 else ''}"
    return note + (f" (chained to your existing {', '.join(chained)})" if chained else "")


def add_trailer(message: str, value: str, key: str = TRAILER) -> str:
    """Insert `key: value` before git's trailing comment/scissors block."""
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
    taken = (f"{TRAILER.lower()}:", f"{CLAR_TRAILER.lower()}:")
    if any(ln.lower().lstrip(" *-").startswith(taken) for ln in body):
        return message  # already tagged (or a squash that carries its PR's tags)
    # does the message already end with a trailer paragraph (not the subject)?
    start = len(body)
    while start > 0 and body[start - 1].strip():
        start -= 1
    last_para = body[start:]
    in_trailer_block = start > 0 and all(TRAILER_LINE.match(ln) for ln in last_para)
    sep = [] if in_trailer_block else [""]
    return "\n".join(body + sep + [f"{key}: {value}"] + tail)


def tag_for(repo: Repo, branch: str) -> tuple[str, str] | None:
    """The trailer the next commit on `branch` gets, if any."""
    run = repo.store.read_json(run_file(branch))
    if run and (run.get("queue") or run.get("replaying")):
        return (TRAILER, run["head"]) if run.get("head") else None
    item = repo.open_item(branch)
    if not item:
        return None
    return (TRAILER if item["kind"] == "intention" else CLAR_TRAILER, item["id"])


def commit_msg_hook(msg_file: str):
    if os.environ.get("GIT_INTENTION_NO_TAG"):
        return
    try:
        repo = Repo()
        if not repo.initialized:
            return
        merge_head = git("rev-parse", "--path-format=absolute", "--git-path", "MERGE_HEAD",
                         cwd=repo.root).strip()
        if os.path.exists(merge_head):
            return  # merge commits are attributed by what they bring in
        branch = current_branch(repo.root)
        tag = tag_for(repo, branch) if branch else None
        if not tag:
            return
        with open(msg_file) as fh:
            message = fh.read()
        updated = add_trailer(message, tag[1], tag[0])
        if updated != message:
            with open(msg_file, "w") as fh:
                fh.write(updated)
    except (IntentionError, GitError, OSError):
        pass


def post_merge_hook():
    try:
        repo = Repo()
        for note in repo.reconcile():
            print(f"git-intention: {note}", file=sys.stderr)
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
    path = repo.run_path(run)
    if run and run.get("head"):
        it = repo.intention(run["head"])
        parts.append(f"current intention #{len(path)} {it['id']} \"{it['title']}\"")
    else:
        parts.append("no intention yet (the next goal will be the root)")
    if run and (run.get("queue") or run.get("replaying")):
        parts.append(f"replay in progress, {len(run.get('queue', []))} intentions queued")
    else:
        item = repo.open_item(branch)
        if item and item["kind"] == "intention":
            parts.append(f"open: intention {item['id']} (commits are tagged with it)")
        elif item:
            parts.append(f"open: clarification {item['id']} of {item['intention']} "
                         "(commits are tagged with it)")
        else:
            parts.append("nothing open (commits are not tagged)")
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
        f"`git intention reopen --inbox {n}` (\"keep going\" on the work just closed), "
        f"`git intention spec feature add <slug> --inbox {n}` (behavior to test across models), or "
        f"`git intention inbox drop {n}` (a question, chit-chat or git chore; commits stay untagged). "
        "Commit your work before you finish; what you filed closes when your turn ends."))


def claude_stop_hook():
    """Stop: the turn is over, so close what this session opened (if its work is committed)."""
    if os.environ.get(REPLAY_ENV):
        return
    try:
        data = json.load(sys.stdin)
    except json.JSONDecodeError:
        return
    repo = _repo_for(data)
    if not repo:
        return
    branch = current_branch(repo.root)
    if not branch or tag_for(repo, branch) is None:
        return
    run = repo.store.read_json(run_file(branch)) or {}
    if run.get("queue") or run.get("replaying"):
        return
    session = data.get("session_id")
    if not session or is_dirty(repo.root):
        return  # unfinished work: keep tagging until it is committed
    repo.close(branch, session=session)  # only what this session opened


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
    for event, sub in (("UserPromptSubmit", "claude-prompt"), ("SessionStart", "claude-session"),
                       ("Stop", "claude-stop")):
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
