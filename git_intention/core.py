"""Domain model: intentions (a tree), runs (branches), clarifications, specs, inbox."""

from __future__ import annotations

import copy
import json
import os
import secrets
import shlex
import shutil
import subprocess
import tempfile
import time
from urllib.parse import quote

from .gitutil import (GitError, common_dir, current_branch, git, git_ok, is_dirty,
                      rev_parse, toplevel, user_name)
from .store import Store

TRAILER = "Intention"
REPLAY_ENV = "GIT_INTENTION_REPLAY"

DEFAULT_CONFIG = {
    "test_command": None,      # e.g. "pytest -q {tests}"; {tests} = the feature's spec files
    "test_setup": None,        # run once in each test worktree, e.g. "npm ci"
    "test_timeout": 600,
    "agents": {
        "claude": {
            "cmd": ["claude", "-p", "--dangerously-skip-permissions"],
            "model_args": ["--model", "{model}"],
            "continue_args": ["--continue"],
            "prompt": "stdin",
        },
        "codex": {
            "cmd": ["codex", "exec", "--full-auto"],
            "model_args": ["-m", "{model}"],
            "continue_cmd": ["codex", "exec", "resume", "--last"],
            "prompt": "arg",
        },
    },
}


class IntentionError(RuntimeError):
    pass


def now() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%S%z")


def new_id() -> str:
    return secrets.token_hex(4)


def title_of(text: str) -> str:
    line = next((ln.strip() for ln in text.strip().splitlines() if ln.strip()), "")
    return line if len(line) <= 72 else line[:69] + "..."


def run_file(branch: str) -> str:
    return f"runs/{quote(branch, safe='')}.json"


class Repo:
    def __init__(self, cwd: str | None = None):
        cwd = cwd or os.getcwd()
        try:
            self.root = toplevel(cwd)
        except GitError:
            raise IntentionError("not inside a git repository") from None
        self.store = Store(self.root)
        self.local = os.path.join(common_dir(self.root), "intention")
        self._intentions: dict | None = None

    # ================================================================ basics
    @property
    def initialized(self) -> bool:
        return self.store.exists()

    def require_init(self):
        if not self.initialized:
            raise IntentionError("git-intention is not set up in this repo; run `git intention init`")

    def init(self) -> list[str]:
        notes = []
        if rev_parse("HEAD", self.root) is None:
            git("commit", "--allow-empty", "-m", "git intention: base", cwd=self.root)
            notes.append("created an empty base commit (the repo had no commits)")
        if not self.initialized:
            readme = ("# git-intention data\n\nThis branch is managed by `git intention`. "
                      "Do not check it out or edit it by hand.\n")
            self.store.write({"README.md": readme, "config.json": {"version": 1}},
                             "git-intention: init")
            notes.append("created the `intentions` branch")
        from .hooks import install_git_hook
        notes.append(install_git_hook(self.root))
        return notes

    def write(self, changes: dict, message: str):
        self.store.write(changes, message)
        self._intentions = None

    # ================================================================ config
    def config(self) -> dict:
        cfg = copy.deepcopy(DEFAULT_CONFIG)
        stored = self.store.read_json("config.json", {}) or {}
        for key, value in stored.items():
            if key == "agents":
                cfg["agents"].update(value)
            else:
                cfg[key] = value
        return cfg

    def set_config(self, key: str, value):
        stored = self.store.read_json("config.json", {}) or {}
        if "." in key:
            head, tail = key.split(".", 1)
            node = stored.setdefault(head, {})
            for part in tail.split(".")[:-1]:
                node = node.setdefault(part, {})
            node[tail.split(".")[-1]] = value
        else:
            stored[key] = value
        self.write({"config.json": stored}, f"config: {key}")

    # ============================================================ intentions
    def intentions(self) -> dict[str, dict]:
        if self._intentions is None:
            self._intentions = {i["id"]: i for i in self.store.json_dir("intentions/")}
        return self._intentions

    def intention(self, iid: str) -> dict:
        try:
            return self.intentions()[iid]
        except KeyError:
            raise IntentionError(f"unknown intention {iid}") from None

    def path_to(self, iid: str | None) -> list[str]:
        path, seen = [], set()
        while iid:
            if iid in seen:
                raise IntentionError("cycle in intention tree")
            seen.add(iid)
            path.append(iid)
            iid = self.intention(iid).get("parent")
        return path[::-1]

    def children(self, iid: str | None) -> list[dict]:
        kids = [i for i in self.intentions().values() if i.get("parent") == iid]
        return sorted(kids, key=lambda i: i["created"])

    def resolve(self, ref: str | None, branch: str | None = None) -> str | None:
        """Resolve `@` (current head), `#N` (Nth intention on the run's path) or an id prefix."""
        if ref is None:
            return None
        run = None
        if ref in ("@", "HEAD") or ref.startswith("#"):
            run = self.get_run(branch) if branch else self.current_run()
            if run is None:
                raise IntentionError(f"no run on branch {branch}")
        if ref in ("@", "HEAD"):
            return run["head"]
        if ref.startswith("#"):
            path = self.path_to(run["head"]) + list(run.get("queue", []))
            try:
                n = int(ref[1:])
                if n < 1:
                    raise IndexError
                return path[n - 1]
            except (ValueError, IndexError):
                raise IntentionError(f"{ref} is not on the path of {run['branch']}") from None
        matches = [i for i in self.intentions() if i.startswith(ref)]
        if len(matches) != 1:
            raise IntentionError(f"{'ambiguous' if matches else 'unknown'} intention {ref}")
        return matches[0]

    # ================================================================== runs
    def get_run(self, branch: str) -> dict | None:
        run = self.store.read_json(run_file(branch))
        if run is None and rev_parse(f"refs/heads/{branch}", self.root):
            head = self.infer_head(branch)
            if head:
                run = self._blank_run(branch, head, inferred=True)
        return run

    def _blank_run(self, branch, head=None, **extra) -> dict:
        return {"branch": branch, "head": head, "queue": [], "model": None,
                "agent": None, "created": now(), **extra}

    def runs(self) -> list[dict]:
        runs = self.store.json_dir("runs/")
        return sorted(runs, key=lambda r: r["branch"])

    def current_branch(self) -> str:
        branch = current_branch(self.root)
        if not branch:
            raise IntentionError("HEAD is detached; check out a branch first")
        return branch

    def current_run(self) -> dict:
        branch = self.current_branch()
        return self.get_run(branch) or self._blank_run(branch)

    def save_run_changes(self, run: dict) -> dict:
        run = dict(run)
        run.pop("inferred", None)
        return {run_file(run["branch"]): run}

    def infer_head(self, ref: str) -> str | None:
        """Most recent intention trailer in the first-parent history of `ref`."""
        out = git("log", "--first-parent", "-n", "500",
                  f"--format=%(trailers:key={TRAILER},valueonly,separator=%x2C)", ref,
                  cwd=self.root, check=False)
        known = self.intentions()
        for line in out.splitlines():
            for value in reversed(line.split(",")):
                value = value.strip()
                if value in known:
                    return value
        return None

    def commits(self, branch: str, base: str | None) -> list[dict]:
        fmt = f"--format=%H%x1f%h%x1f%s%x1f%(trailers:key={TRAILER},valueonly,separator=%x2C)%x1e"
        rng = f"{base}..{branch}" if base else branch
        out = git("log", "--first-parent", "--reverse", fmt, rng, cwd=self.root, check=False)
        result = []
        for rec in out.split("\x1e"):
            rec = rec.strip("\n")
            if not rec:
                continue
            sha, short, subject, trailer = (rec.split("\x1f") + [""] * 4)[:4]
            ids = [t.strip() for t in trailer.split(",") if t.strip()]
            result.append({"sha": sha, "short": short, "subject": subject,
                           "intention": ids[-1] if ids else None})
        return result

    def path_commits(self, branch: str, path: list[str]) -> list[dict]:
        """Commits on `branch` since the path's base, with adopted commits attributed to the root."""
        base = self.base_of(path)
        commits = self.commits(branch, base)
        adopted = self.intention(path[0]).get("adopted") if path else None
        if adopted:
            rng = f"{base}..{adopted}" if base else adopted
            owned = set(git("rev-list", rng, cwd=self.root, check=False).split())
            for c in commits:
                if c["intention"] is None and c["sha"] in owned:
                    c["intention"], c["adopted"] = path[0], True
        return commits

    def base_of(self, path: list[str]) -> str | None:
        return self.intention(path[0]).get("base") if path else None

    def boundary(self, branch: str, iid: str) -> str:
        """Commit on `branch` where the work for intention `iid` ends."""
        run = self.get_run(branch)
        if not run or not run.get("head"):
            raise IntentionError(f"branch {branch} has no intentions")
        path = self.path_to(run["head"])
        if iid not in path:
            raise IntentionError(f"intention {iid} is not on the path of {branch}")
        upto = set(path[: path.index(iid) + 1])
        end = self.base_of(path)
        for c in self.path_commits(branch, path):
            if c["intention"] in upto:
                end = c["sha"]
        if iid == run["head"] and not run.get("queue"):
            end = rev_parse(branch, self.root)
        if not end:
            raise IntentionError(f"cannot find a commit for {iid} on {branch}")
        return end

    def commit_work(self, iid: str, message: str | None = None, cwd: str | None = None) -> bool:
        cwd = cwd or self.root
        if not is_dirty(cwd):
            return False
        git("add", "-A", cwd=cwd)
        msg = message or f"{self.intention(iid)['title']}"
        git("commit", "-q", "--no-verify", "-m", f"{msg}\n\n{TRAILER}: {iid}", cwd=cwd)
        return True

    # ======================================================= adding records
    def add_intention(self, prompt: str, title: str | None = None, root: bool = False,
                      source: str = "user", commit_leftovers: bool = False,
                      base: str | None = None) -> dict:
        """Append an intention after the run's head, or start a new tree (root).

        `base` makes a root whose replays start at that earlier commit. Existing commits
        between `base` and HEAD are adopted by the root, since they can't get trailers
        without rewriting history.
        """
        self.require_init()
        prompt = prompt.strip()
        if not prompt:
            raise IntentionError("empty prompt")
        run = self.current_run()
        if run.get("queue"):
            raise IntentionError(
                f"a replay is in progress on {run['branch']} ({len(run['queue'])} intentions left). "
                "Continue it with `git intention next`, or stop it with `git intention replay --abort`.")
        base_sha = None
        if base:
            root = True
            base_sha = rev_parse(f"{base}^{{commit}}", self.root)
            if not base_sha:
                raise IntentionError(f"unknown commit {base}")
            if not git_ok("merge-base", "--is-ancestor", base_sha, "HEAD", cwd=self.root):
                raise IntentionError(f"{base} is not an ancestor of HEAD")
        parent = None if root else run["head"]
        if parent and is_dirty(self.root):
            if not commit_leftovers:
                raise IntentionError(
                    "there are uncommitted changes that belong to the current intention "
                    f"({parent}). Commit them first, or pass --commit to commit them for you.")
            self.commit_work(parent)
        iid = new_id()
        rec = {"id": iid, "parent": parent, "title": title or title_of(prompt), "prompt": prompt,
               "created": now(), "author": user_name(self.root), "source": source,
               "branch": run["branch"]}
        if parent is None:
            head_sha = rev_parse("HEAD", self.root)
            rec["base"] = base_sha or head_sha
            if rec["base"] != head_sha:
                rec["adopted"] = head_sha
        run["head"] = iid
        self.write({f"intentions/{iid}.json": rec, **self.save_run_changes(run)},
                   f"intention {iid}: {rec['title']}")
        return rec

    def edit_intention(self, iid: str, prompt: str | None = None, title: str | None = None):
        rec = dict(self.intention(iid))
        if prompt is not None:
            rec["prompt"] = prompt.strip()
            rec["edited"] = now()
        if title is not None:
            rec["title"] = title
        self.write({f"intentions/{iid}.json": rec}, f"edit intention {iid}")
        return rec

    def clarifications(self, iid: str | None = None) -> list[dict]:
        recs = self.store.json_dir(f"clarifications/{iid}/" if iid else "clarifications/")
        return sorted(recs, key=lambda c: c["created"])

    def add_clarification(self, text: str, on: str = "@") -> dict:
        self.require_init()
        run = self.current_run()
        iid = self.resolve(on)
        if not iid:
            raise IntentionError("there is no current intention to clarify; add one with `git intention new`")
        cid = new_id()
        rec = {"id": cid, "intention": iid, "branch": run["branch"], "model": run.get("model"),
               "agent": run.get("agent"), "text": text.strip(), "created": now(),
               "author": user_name(self.root)}
        changes = {f"clarifications/{iid}/{cid}.json": rec}
        if run.get("inferred") or not self.store.read(run_file(run["branch"])):
            changes.update(self.save_run_changes(run))
        self.write(changes, f"clarify {iid} on {run['branch']}")
        return rec

    def set_run(self, **fields) -> dict:
        run = self.current_run()
        run.update({k: v for k, v in fields.items() if v is not None})
        self.write(self.save_run_changes(run), f"run {run['branch']}: update")
        return run

    # ======================================================= forks / replay
    def fork(self, new_branch: str, at: str = "@", worktree: str | None = None,
             checkout: bool = True) -> tuple[dict, str]:
        self.require_init()
        src = self.current_run()
        iid = self.resolve(at)
        if not iid:
            raise IntentionError("nothing to fork from: the current branch has no intentions")
        commit = self.boundary(src["branch"], iid)
        run = self._blank_run(new_branch, iid, model=src.get("model"), agent=src.get("agent"),
                              forked_from={"branch": src["branch"], "intention": iid, "commit": commit})
        cwd = self._make_branch(new_branch, commit, worktree, checkout)
        self.write(self.save_run_changes(run), f"fork {new_branch} from {src['branch']}@{iid}")
        return run, cwd

    def _make_branch(self, branch, commit, worktree, checkout) -> str:
        if rev_parse(f"refs/heads/{branch}", self.root):
            raise IntentionError(f"branch {branch} already exists")
        if worktree:
            git("worktree", "add", "-q", "-b", branch, worktree, commit, cwd=self.root)
            return os.path.abspath(worktree)
        if checkout:
            if is_dirty(self.root):
                raise IntentionError("working tree has uncommitted changes; commit or stash them first")
            git("checkout", "-q", "-b", branch, commit, cwd=self.root)
        else:
            git("branch", branch, commit, cwd=self.root)
        return self.root

    def default_worktree(self, branch: str) -> str:
        parent = os.path.dirname(self.root)
        return os.path.join(parent, f"{os.path.basename(self.root)}--{branch.replace('/', '-')}")

    def start_replay(self, new_branch: str, tip: str = "@", source: str | None = None,
                     agent: str | None = None, model: str | None = None,
                     worktree: str | None = None, here: bool = False) -> tuple[dict, str]:
        """Create `new_branch` and queue the intentions from the root (or `source`) to `tip`."""
        self.require_init()
        tip_id = self.resolve(tip)
        if not tip_id:
            raise IntentionError("nothing to replay: the current branch has no intentions")
        path = self.path_to(tip_id)
        forked_from = None
        if source:
            if "@" not in source:
                raise IntentionError("--from must look like BRANCH@INTENTION, e.g. run/opus@#2")
            src_branch, ref = source.rsplit("@", 1)
            x = self.resolve(ref, branch=src_branch)
            if x not in path:
                raise IntentionError(f"{x} is not on the path to {tip_id}")
            start = self.boundary(src_branch, x)
            head, queue = x, path[path.index(x) + 1:]
            forked_from = {"branch": src_branch, "intention": x, "commit": start}
        else:
            start = self.base_of(path)
            head, queue = None, path
        if not start:
            raise IntentionError("the root intention has no base commit to start from")
        if agent and agent not in self.config()["agents"]:
            raise IntentionError(f"unknown agent {agent}; configure it with `git intention config`")
        wt = None if here else (worktree or self.default_worktree(new_branch))
        cwd = self._make_branch(new_branch, start, wt, checkout=True)
        run = self._blank_run(new_branch, head, queue=queue, model=model, agent=agent,
                              replay_of=tip_id, forked_from=forked_from, worktree=wt)
        self.write(self.save_run_changes(run), f"replay {new_branch}: {len(queue)} intentions")
        return run, cwd

    def advance(self, commit_leftovers: bool = True) -> dict | None:
        """Close the current replay step and move to the next queued intention."""
        run = self.current_run()
        if not run.get("queue"):
            return None
        if run["head"] and is_dirty(self.root):
            if not commit_leftovers:
                raise IntentionError("uncommitted changes; commit them or drop --no-commit")
            self.commit_work(run["head"])
        run["head"] = run["queue"].pop(0)
        self.write(self.save_run_changes(run), f"replay {run['branch']}: next {run['head']}")
        return self.intention(run["head"])

    def abort_replay(self) -> int:
        run = self.current_run()
        n = len(run.get("queue", []))
        run["queue"] = []
        self.write(self.save_run_changes(run), f"replay {run['branch']}: abort")
        return n

    def agent_command(self, agent: str, model: str | None, prompt: str,
                      resume: bool = False) -> tuple[list[str], str | None]:
        spec = self.config()["agents"].get(agent)
        if not spec:
            raise IntentionError(f"unknown agent {agent}")
        if resume and spec.get("continue_cmd"):
            cmd = list(spec["continue_cmd"])
        else:
            cmd = list(spec["cmd"])
            if model:
                cmd += [a.replace("{model}", model) for a in spec.get("model_args", [])]
            if resume:
                cmd += spec.get("continue_args", [])
        if any("{prompt}" in a for a in cmd):
            return [a.replace("{prompt}", prompt) for a in cmd], None
        if spec.get("prompt", "stdin") == "arg":
            return cmd + [prompt], None
        return cmd, prompt

    def run_agent(self, agent: str, model: str | None, prompt: str, resume: bool = False) -> int:
        cmd, stdin = self.agent_command(agent, model, prompt, resume)
        env = {**os.environ, REPLAY_ENV: "1"}
        try:
            return subprocess.run(cmd, cwd=self.root, input=stdin, text=True, env=env).returncode
        except FileNotFoundError:
            raise IntentionError(f"agent command not found: {cmd[0]}") from None

    # ================================================================= specs
    def features(self) -> list[dict]:
        return (self.store.read_json("specs/features.json", {}) or {}).get("features", [])

    def _save_features(self, feats, message, extra=None):
        self.write({"specs/features.json": {"features": feats}, **(extra or {})}, message)

    def feature(self, slug: str) -> dict:
        for f in self.features():
            if f["id"] == slug:
                return f
        raise IntentionError(f"unknown feature {slug}")

    def add_feature(self, slug: str, title: str | None, description: str = "",
                    on: str | None = "@", command: str | None = None) -> dict:
        self.require_init()
        feats = self.features()
        if any(f["id"] == slug for f in feats):
            raise IntentionError(f"feature {slug} already exists")
        iid = self.resolve(on) if on else None
        rec = {"id": slug, "title": title or slug, "description": description.strip(),
               "intention": iid, "tests": [], "command": command, "created": now()}
        feats.append(rec)
        self._save_features(feats, f"spec: add feature {slug}")
        return rec

    def update_feature(self, slug: str, **fields) -> dict:
        feats = self.features()
        for f in feats:
            if f["id"] == slug:
                f.update(fields)
                self._save_features(feats, f"spec: update feature {slug}")
                return f
        raise IntentionError(f"unknown feature {slug}")

    def remove_feature(self, slug: str):
        feats = self.features()
        keep = [f for f in feats if f["id"] != slug]
        if len(keep) == len(feats):
            raise IntentionError(f"unknown feature {slug}")
        self._save_features(keep, f"spec: remove feature {slug}")

    def add_spec_tests(self, paths: list[str], slug: str, move: bool = False) -> list[str]:
        feats = self.features()
        feat = next((f for f in feats if f["id"] == slug), None)
        if not feat:
            raise IntentionError(f"unknown feature {slug}; add it with `git intention spec feature add`")
        extra, added = {}, []
        for p in paths:
            absolute = os.path.abspath(p)
            rel = os.path.relpath(absolute, self.root)
            if rel.startswith(".."):
                raise IntentionError(f"{p} is outside the repository")
            with open(absolute, "rb") as fh:
                extra[f"specs/files/{rel}"] = fh.read()
            if rel not in feat["tests"]:
                feat["tests"].append(rel)
            added.append(rel)
        self._save_features(feats, f"spec: tests for {slug}", extra)
        if move:
            for p in paths:
                os.remove(os.path.abspath(p))
        return added

    def remove_spec_test(self, rel: str):
        feats = self.features()
        for f in feats:
            if rel in f["tests"]:
                f["tests"].remove(rel)
        self._save_features(feats, f"spec: remove test {rel}", {f"specs/files/{rel}": None})

    def spec_files(self, rels: list[str]) -> dict[str, bytes]:
        data = self.store.read_many([f"specs/files/{r}" for r in rels])
        return {k[len("specs/files/"):]: v for k, v in data.items()}

    def apply_specs(self, dest: str | None = None, slugs: list[str] | None = None) -> list[str]:
        dest = dest or self.root
        rels = [t for f in self.features() if not slugs or f["id"] in slugs for t in f["tests"]]
        for rel, data in self.spec_files(rels).items():
            target = os.path.join(dest, rel)
            os.makedirs(os.path.dirname(target), exist_ok=True)
            with open(target, "wb") as fh:
                fh.write(data)
        return rels

    def run_tests(self, branches: list[str], at: str | None = None, each: bool = False,
                  progress=None) -> list[dict]:
        self.require_init()
        cfg = self.config()
        feats = self.features()
        results = []
        for branch in branches:
            run = self.get_run(branch)
            if not run or not run.get("head"):
                raise IntentionError(f"branch {branch} has no intentions")
            path = self.path_to(run["head"])
            if at:
                ids = [self.resolve(at, branch=branch)]
            elif each:
                ids = path
            else:
                ids = [run["head"]]
            for iid in ids:
                if iid not in path:
                    raise IntentionError(f"{iid} is not on the path of {branch}")
                idx = path.index(iid)
                upto = set(path[: idx + 1])
                commit = self.boundary(branch, iid)
                applicable = [f for f in feats if not f.get("intention") or f["intention"] in upto]
                if progress:
                    progress(branch, idx + 1, iid, commit)
                outcome = self._test_commit(commit, applicable, cfg)
                results.append({"branch": branch, "index": idx + 1, "intention": iid,
                                "commit": commit, "features": outcome,
                                "skipped": [f["id"] for f in feats if f not in applicable]})
        os.makedirs(self.local, exist_ok=True)
        with open(os.path.join(self.local, "last-test.json"), "w") as fh:
            json.dump({"at": now(), "results": results}, fh, indent=2)
        return results

    def _test_commit(self, commit: str, feats: list[dict], cfg: dict) -> dict:
        tmp = tempfile.mkdtemp(prefix="intention-test-")
        out: dict[str, dict] = {}
        try:
            git("worktree", "add", "-q", "--detach", tmp, commit, cwd=self.root)
            self.apply_specs(tmp, [f["id"] for f in feats])
            timeout = cfg.get("test_timeout") or 600
            if cfg.get("test_setup"):
                setup = _shell(cfg["test_setup"], tmp, timeout)
                if setup["status"] != "pass":
                    return {f["id"]: {**setup, "status": "setup-failed"} for f in feats}
            for f in feats:
                template = f.get("command") or cfg.get("test_command")
                if not template:
                    out[f["id"]] = {"status": "no-command", "output": ""}
                    continue
                cmd = template.replace("{tests}", " ".join(shlex.quote(t) for t in f["tests"]))
                out[f["id"]] = _shell(cmd, tmp, timeout)
        finally:
            git("worktree", "remove", "--force", tmp, cwd=self.root, check=False)
            shutil.rmtree(tmp, ignore_errors=True)
            git("worktree", "prune", cwd=self.root, check=False)
        return out

    # ================================================================= inbox
    def _inbox_file(self) -> str:
        return os.path.join(self.local, "inbox.json")

    def inbox(self) -> list[dict]:
        try:
            with open(self._inbox_file()) as fh:
                return json.load(fh)
        except (FileNotFoundError, json.JSONDecodeError):
            return []

    def _save_inbox(self, items):
        os.makedirs(self.local, exist_ok=True)
        tmp = self._inbox_file() + ".tmp"
        with open(tmp, "w") as fh:
            json.dump(items, fh, indent=2)
        os.replace(tmp, self._inbox_file())

    def capture(self, prompt: str, **meta) -> int:
        items = self.inbox()
        n = max((i["n"] for i in items), default=0) + 1
        branch = current_branch(self.root)
        items.append({"n": n, "prompt": prompt, "created": now(), "branch": branch, **meta})
        self._save_inbox(items)
        return n

    def take_inbox(self, n: int) -> dict:
        items = self.inbox()
        item = next((i for i in items if i["n"] == n), None)
        if not item:
            raise IntentionError(f"inbox item #{n} not found (see `git intention inbox`)")
        self._save_inbox([i for i in items if i["n"] != n])
        return item

    def peek_inbox(self, n: int) -> dict:
        item = next((i for i in self.inbox() if i["n"] == n), None)
        if not item:
            raise IntentionError(f"inbox item #{n} not found (see `git intention inbox`)")
        return item

    # ================================================================== sync
    def push(self, remote: str = "origin"):
        git("push", remote, f"{self.store.ref}:{self.store.ref}", cwd=self.root)

    def pull(self, remote: str = "origin") -> str:
        tracking = f"refs/remotes/{remote}/intentions"
        git("fetch", "-q", remote, f"+{self.store.ref}:{tracking}", cwd=self.root)
        theirs = rev_parse(tracking, self.root)
        ours = rev_parse(self.store.ref, self.root)
        if not ours or git_ok("merge-base", "--is-ancestor", ours, theirs, cwd=self.root):
            git("update-ref", self.store.ref, theirs, cwd=self.root)
            return "fast-forwarded"
        if git_ok("merge-base", "--is-ancestor", theirs, ours, cwd=self.root):
            return "already up to date"
        conflicts = self._merge_data(ours, theirs)
        return "merged" + (f" (kept local copy of: {', '.join(conflicts)})" if conflicts else "")

    def _merge_data(self, ours: str, theirs: str) -> list[str]:
        base = git("merge-base", ours, theirs, cwd=self.root, check=False).strip() or None

        def files(commit):
            if not commit:
                return {}
            names = git("ls-tree", "-r", "--name-only", commit, cwd=self.root).split()
            req = "".join(f"{commit}:{n}\n" for n in names).encode()
            raw = git("cat-file", "--batch", cwd=self.root, input=req, binary=True)
            res, pos = {}, 0
            for n in names:
                nl = raw.index(b"\n", pos)
                size = int(raw[pos:nl].split()[2])
                res[n] = raw[nl + 1: nl + 1 + size]
                pos = nl + 1 + size + 1
            return res

        b, o, t = files(base), files(ours), files(theirs)
        changes, conflicts = {}, []
        for path in set(o) | set(t):
            ov, tv, bv = o.get(path), t.get(path), b.get(path)
            if ov == tv or tv == bv:
                continue
            if ov == bv:
                changes[path] = tv
            else:
                conflicts.append(path)
        for path in set(o) - set(t):
            if path in b and o[path] == b[path]:
                changes[path] = None
        self.store.write(changes, f"merge intentions from {theirs[:8]}")
        # record the merge by giving the new commit both parents
        head = rev_parse(self.store.ref, self.root)
        tree = git("rev-parse", f"{head}^{{tree}}", cwd=self.root).strip()
        merged = git("commit-tree", tree, "-p", ours, "-p", theirs, "-m",
                     "merge intentions", cwd=self.root).strip()
        git("update-ref", self.store.ref, merged, head, cwd=self.root)
        return conflicts


def _shell(cmd: str, cwd: str, timeout: int) -> dict:
    env = {**os.environ, REPLAY_ENV: "1"}
    try:
        p = subprocess.run(cmd, shell=True, cwd=cwd, capture_output=True, text=True,
                           timeout=timeout, env=env)
    except subprocess.TimeoutExpired:
        return {"status": "timeout", "output": f"timed out after {timeout}s"}
    output = (p.stdout + p.stderr)[-4000:]
    return {"status": "pass" if p.returncode == 0 else "fail", "output": output,
            "code": p.returncode}
