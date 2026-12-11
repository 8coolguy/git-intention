"""Git hooks (commit tagging, merges), status text and agent instructions."""

from __future__ import annotations

import os
import re
import shutil
import stat
import sys
from importlib import resources

from .core import CLAR_TRAILER, TRAILER, IntentionError, Repo, run_file
from .gitutil import GitError, common_dir, current_branch, git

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


# ================================================================== status text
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
        parts.append(f"REPLAY in progress, {len(run.get('queue', []))} intentions left: "
                     "run `git intention next` for the next prompt")
    else:
        item = repo.open_item(branch)
        if item and item["kind"] == "intention":
            parts.append(f"open: intention {item['id']} (commits are tagged with it)")
        elif item:
            parts.append(f"open: clarification {item['id']} of {item['intention']} "
                         "(commits are tagged with it)")
        else:
            parts.append("nothing open (commits are not tagged)")
    return "; ".join(parts)


# ========================================================== agent instructions
BEGIN, END = "<!-- git-intention:begin -->", "<!-- git-intention:end -->"
CLAUDE_IMPORT = "@AGENTS.md"
INSTRUCTION_FILES = ("AGENTS.md", "CLAUDE.md")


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


def _tracked(root: str, rel: str) -> bool:
    return bool(git("ls-files", "--", rel, cwd=root, check=False).strip())


def setup(root: str) -> list[str]:
    """Write the instructions every agent follows: a block in AGENTS.md, imported by CLAUDE.md.

    Files that didn't exist are created and kept out of git (.git/info/exclude), so they
    never enter a run's history. Existing files get the block added and stay tracked.
    """
    notes = []
    path = os.path.join(root, "AGENTS.md")
    block = f"{BEGIN}\n{_asset('AGENTS-snippet.md').strip()}\n{END}\n"
    if not os.path.exists(path):
        with open(path, "w") as fh:
            fh.write(block)
        _exclude(root, ["/AGENTS.md"])
        notes.append("wrote AGENTS.md (excluded from git)")
    else:
        text = open(path).read()
        if BEGIN in text and END in text:
            text = text[:text.index(BEGIN)] + block + text[text.index(END) + len(END):].lstrip("\n")
        else:
            text = text.rstrip("\n") + "\n\n" + block
        with open(path, "w") as fh:
            fh.write(text)
        notes.append("updated the git-intention block in AGENTS.md"
                     + ("" if _tracked(root, "AGENTS.md") else " (untracked)"))
    claude = os.path.join(root, "CLAUDE.md")
    if not os.path.exists(claude):
        with open(claude, "w") as fh:
            fh.write(CLAUDE_IMPORT + "\n")
        _exclude(root, ["/CLAUDE.md"])
        notes.append("wrote CLAUDE.md importing AGENTS.md, for Claude Code (excluded from git)")
    elif CLAUDE_IMPORT not in open(claude).read().split():
        with open(claude, "a") as fh:
            fh.write("\n" + CLAUDE_IMPORT + "\n")
        notes.append("added an AGENTS.md import to CLAUDE.md")
    return notes


def copy_instructions(root: str, worktree: str):
    """New worktrees don't get untracked files; bring the excluded instruction files along."""
    for name in INSTRUCTION_FILES:
        src, dst = os.path.join(root, name), os.path.join(worktree, name)
        if os.path.exists(src) and not os.path.exists(dst) and not _tracked(root, name):
            shutil.copyfile(src, dst)
