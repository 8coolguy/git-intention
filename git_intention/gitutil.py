"""Thin wrappers around the git CLI."""

from __future__ import annotations

import os
import subprocess


class GitError(RuntimeError):
    pass


def git(*args: str, cwd: str | None = None, input: str | bytes | None = None,
        env: dict | None = None, check: bool = True, binary: bool = False):
    full_env = os.environ.copy()
    if env:
        full_env.update(env)
    proc = subprocess.run(
        ["git", *args], cwd=cwd, input=input, capture_output=True,
        text=not binary, env=full_env,
    )
    if check and proc.returncode != 0:
        err = proc.stderr if not binary else proc.stderr.decode(errors="replace")
        raise GitError(f"git {' '.join(args)} failed: {err.strip()}")
    return proc.stdout


def git_ok(*args: str, cwd: str | None = None) -> bool:
    return subprocess.run(["git", *args], cwd=cwd, capture_output=True).returncode == 0


def rev_parse(ref: str, cwd: str | None = None) -> str | None:
    out = git("rev-parse", "--verify", "-q", ref, cwd=cwd, check=False).strip()
    return out or None


def toplevel(cwd: str | None = None) -> str:
    return git("rev-parse", "--show-toplevel", cwd=cwd).strip()


def common_dir(cwd: str | None = None) -> str:
    return git("rev-parse", "--path-format=absolute", "--git-common-dir", cwd=cwd).strip()


def current_branch(cwd: str | None = None) -> str | None:
    out = git("symbolic-ref", "--short", "-q", "HEAD", cwd=cwd, check=False).strip()
    return out or None


def is_dirty(cwd: str | None = None) -> bool:
    return bool(git("status", "--porcelain", cwd=cwd).strip())


def user_name(cwd: str | None = None) -> str:
    return git("config", "user.name", cwd=cwd, check=False).strip() or "unknown"


def identity_env(cwd: str | None = None) -> dict:
    """Fallback identity so plumbing commits work on unconfigured machines."""
    env = {}
    if not git("config", "user.name", cwd=cwd, check=False).strip():
        env.update(GIT_AUTHOR_NAME="git-intention", GIT_COMMITTER_NAME="git-intention")
    if not git("config", "user.email", cwd=cwd, check=False).strip():
        env.update(GIT_AUTHOR_EMAIL="git-intention@localhost",
                   GIT_COMMITTER_EMAIL="git-intention@localhost")
    return env
