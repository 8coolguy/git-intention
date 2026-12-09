"""Storage on the `intentions` ref.

The ref is an orphan branch that is never checked out. Reads use cat-file and
writes build a commit with a throwaway index, so the data is visible from every
branch and worktree and never touches the code history.
"""

from __future__ import annotations

import json
import os
import secrets

from .gitutil import GitError, common_dir, git, identity_env, rev_parse

REF = "refs/heads/intentions"
ZERO = "0" * 40


class Store:
    def __init__(self, cwd: str):
        self.cwd = cwd
        self.ref = REF

    # ---------------------------------------------------------------- reads
    def exists(self) -> bool:
        return rev_parse(self.ref, self.cwd) is not None

    def read(self, path: str) -> bytes | None:
        try:
            return git("cat-file", "blob", f"{self.ref}:{path}", cwd=self.cwd, binary=True)
        except GitError:
            return None

    def read_json(self, path: str, default=None):
        data = self.read(path)
        return default if data is None else json.loads(data)

    def list(self, prefix: str) -> list[str]:
        if not self.exists():
            return []
        out = git("ls-tree", "-r", "--name-only", self.ref, "--", prefix, cwd=self.cwd)
        return [line for line in out.splitlines() if line]

    def read_many(self, paths: list[str]) -> dict[str, bytes]:
        if not paths:
            return {}
        req = "".join(f"{self.ref}:{p}\n" for p in paths).encode()
        raw = git("cat-file", "--batch", cwd=self.cwd, input=req, binary=True)
        result, pos = {}, 0
        for path in paths:
            nl = raw.index(b"\n", pos)
            header = raw[pos:nl].split()
            pos = nl + 1
            if len(header) < 3 or header[1] == b"missing":
                continue
            size = int(header[2])
            result[path] = raw[pos:pos + size]
            pos += size + 1
        return result

    def json_dir(self, prefix: str) -> list[dict]:
        files = [p for p in self.list(prefix) if p.endswith(".json")]
        return [json.loads(v) for v in self.read_many(files).values()]

    # --------------------------------------------------------------- writes
    def write(self, changes: dict, message: str) -> str:
        """Apply {path: bytes|str|dict|None} as one commit. None deletes."""
        parent = rev_parse(self.ref, self.cwd)
        index = os.path.join(common_dir(self.cwd), f"intention-index-{secrets.token_hex(6)}")
        env = {"GIT_INDEX_FILE": index, **identity_env(self.cwd)}
        try:
            if parent:
                git("read-tree", parent, cwd=self.cwd, env=env)
            else:
                git("read-tree", "--empty", cwd=self.cwd, env=env)
            lines = []
            for path, value in changes.items():
                if value is None:
                    lines.append(f"0 {ZERO}\t{path}\n")
                    continue
                if isinstance(value, (dict, list)):
                    value = json.dumps(value, indent=2, sort_keys=True) + "\n"
                if isinstance(value, str):
                    value = value.encode()
                sha = git("hash-object", "-w", "--stdin", cwd=self.cwd, input=value,
                          binary=True).decode().strip()
                lines.append(f"100644 {sha}\t{path}\n")
            git("update-index", "--index-info", cwd=self.cwd, env=env, input="".join(lines))
            tree = git("write-tree", cwd=self.cwd, env=env).strip()
            args = ["commit-tree", tree, "-m", message]
            if parent:
                args += ["-p", parent]
            commit = git(*args, cwd=self.cwd, env=env).strip()
            git("update-ref", self.ref, commit, parent or "", cwd=self.cwd)
            return commit
        finally:
            if os.path.exists(index):
                os.remove(index)
