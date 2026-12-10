"""Domain model: intentions (a tree), runs (branches), clarifications, specs, inbox."""

from __future__ import annotations

import copy
import json
import os
import re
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
CLAR_TRAILER = "Clarification"
REPLAY_ENV = "GIT_INTENTION_REPLAY"
# trailer lines, also found inside squash-merge bodies
REF_LINE = re.compile(r"^[ \t*-]*(Intention|Clarification):[ \t]*([0-9a-f]{6,40})[ \t]*$",
                      re.M | re.I)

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


def scan_refs(text: str) -> tuple[list[str], list[str]]:
    """Intention and clarification ids mentioned on trailer-style lines."""
    ints, clars = [], []
    for key, value in REF_LINE.findall(text):
        (ints if key.lower() == "intention" else clars).append(value.lower())
    return ints, clars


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

    def parents(self, iid: str) -> list[str]:
        it = self.intention(iid)
        return ([it["parent"]] if it.get("parent") else []) + list(it.get("merged", []))

    def is_merge(self, iid: str) -> bool:
        return self.intention(iid).get("kind") == "merge"

    def path_to(self, iid: str | None) -> list[str]:
        """Every intention `iid` builds on, in replay order, ending with `iid`.

        A merge node's first parent's ancestry comes first, then whatever the merged
        parents add, so siblings merged into one branch replay in merge order.
        """
        if not iid:
            return []
        order, done, active, stack = [], set(), set(), [(iid, False)]
        while stack:
            x, expanded = stack.pop()
            if expanded:
                active.discard(x)
                if x not in done:
                    done.add(x)
                    order.append(x)
                continue
            if x in done:
                continue
            if x in active:
                raise IntentionError("cycle in intention tree")
            active.add(x)
            stack.append((x, True))
            stack.extend((p, False) for p in reversed(self.parents(x)) if p not in done)
        return order

    def children(self, iid: str | None) -> list[dict]:
        kids = [i for i in self.intentions().values() if i.get("parent") == iid]
        return sorted(kids, key=lambda i: i["created"])

    def run_path(self, run: dict | None) -> list[str]:
        """The intentions a run has reached, in order (mid-replay: the ones done so far)."""
        if not run:
            return []
        if run.get("queue") and run.get("replay_of"):
            full = self.path_to(run["replay_of"])
            return full[: len(full) - len(run["queue"])]
        return self.path_to(run.get("head"))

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
            path = self.run_path(run) + list(run.get("queue", []))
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

    def _bodies(self, rng: str, *opts: str) -> list[tuple[str, str, str, list[str], str]]:
        fmt = "--format=%H%x1f%h%x1f%s%x1f%P%x1f%B%x1e"
        out = git("log", *opts, fmt, rng, cwd=self.root, check=False)
        result = []
        for rec in out.split("\x1e"):
            rec = rec.strip("\n")
            if rec:
                sha, short, subject, parents, body = (rec.split("\x1f") + [""] * 5)[:5]
                result.append((sha, short, subject, parents.split(), body))
        return result

    def _adoptions(self) -> tuple[dict, dict]:
        """Commits attached to intentions/clarifications after the fact (--commits, --pr)."""
        ints, clars = {}, {}
        for it in self.intentions().values():
            for sha in it.get("commits", []):
                ints.setdefault(sha, []).append(it["id"])
        for cl in self.clarifications():
            for sha in cl.get("commits", []):
                clars.setdefault(sha, []).append(cl["id"])
        return ints, clars

    def commits(self, branch: str, base: str | None) -> list[dict]:
        """First-parent commits with the intention/clarification ids they carry.

        A merge commit carries the ids of everything it brings in, and a squash
        commit the ids written in its body, so all three GitHub merge methods count.
        """
        rng = f"{base}..{branch}" if base else branch
        adopt_i, adopt_c = self._adoptions()
        result = []
        for sha, short, subject, parents, body in self._bodies(rng, "--first-parent", "--reverse"):
            ints, clars = scan_refs(body)
            shas = [sha]
            if len(parents) > 1:
                for s2, _, _, _, b2 in self._bodies(f"{parents[0]}..{sha}"):
                    if s2 != sha:
                        shas.append(s2)
                        i2, c2 = scan_refs(b2)
                        ints += i2
                        clars += c2
            for s in shas:
                ints += adopt_i.get(s, [])
                clars += adopt_c.get(s, [])
            result.append({"sha": sha, "short": short, "subject": subject, "merge": len(parents) > 1,
                           "intentions": ints, "clarifications": clars,
                           "intention": ints[-1] if ints else None})
        return result

    def attribute(self, branch: str, path: list[str], run: dict | None = None) -> list[dict]:
        """Place every commit since the path's base into the span of one intention.

        A span starts when its intention starts (its first tagged commit, or the commit
        it was created on) and runs until the next one starts. Untagged commits and
        clarifications belong to the span they land in; a clarification of an earlier
        intention is shown under that intention but never moves where it ended.
        """
        if not path:
            return []
        base = self.base_of(path)
        index = {iid: k for k, iid in enumerate(path)}
        clar = {c["id"]: c for c in self.clarifications()}
        root = self.intention(path[0])
        owned = set()
        if root.get("adopted"):
            rng = f"{base}..{root['adopted']}" if base else root["adopted"]
            owned = set(git("rev-list", rng, cwd=self.root, check=False).split())
        markers: dict[str, int] = {}
        for iid, sha in (run or {}).get("starts", {}).items():
            if iid in index:
                markers[sha] = max(markers.get(sha, 0), index[iid])
        current = markers.get(base, 0) if base else 0
        commits = self.commits(branch, base)
        for c in commits:
            hits = [index[i] for i in c["intentions"] if i in index]
            clars = [x for x in c["clarifications"] if x in clar and clar[x]["intention"] in index]
            kind, owner = None, None
            if hits:
                current = max(current, max(hits))
                kind, owner = "intention", path[max(hits)]
            elif clars:
                kind, owner = "clarification", clar[clars[-1]]["intention"]
                c["clarification"] = clars[-1]
            elif c["sha"] in owned:
                kind, owner = "adopted", path[0]
            c.update(span=current, kind=kind, owner=owner or path[current],
                     late=kind == "clarification" and index[owner] < current)
            current = max(current, markers.get(c["sha"], 0))
        return commits

    def base_of(self, path: list[str]) -> str | None:
        return self.intention(path[0]).get("base") if path else None

    def boundary(self, branch: str, iid: str) -> str:
        """Commit on `branch` where the work for intention `iid` ends."""
        run = self.get_run(branch)
        path = self.run_path(run)
        if not path:
            raise IntentionError(f"branch {branch} has no intentions")
        if iid not in path:
            raise IntentionError(f"intention {iid} is not on the path of {branch}")
        k = path.index(iid)
        if k == len(path) - 1:
            return rev_parse(branch, self.root)
        end = self.base_of(path)
        for c in self.attribute(branch, path, run):
            if c["span"] > k:
                break
            end = c["sha"]
        if not end:
            raise IntentionError(f"cannot find a commit for {iid} on {branch}")
        return end

    def commit_work(self, iid: str, message: str | None = None, cwd: str | None = None,
                    key: str = TRAILER) -> bool:
        """Commit everything with an explicit trailer (`key: iid`)."""
        cwd = cwd or self.root
        if not is_dirty(cwd):
            return False
        git("add", "-A", cwd=cwd)
        if message is None:
            message = self.intention(iid)["title"] if key == TRAILER else "clarification"
        git("commit", "-q", "--no-verify", "-m", f"{message}\n\n{key}: {iid}", cwd=cwd)
        return True

    # ======================================================= adding records
    def add_intention(self, prompt: str, title: str | None = None, root: bool = False,
                      source: str = "user", commit_leftovers: bool = False,
                      base: str | None = None, commits: list[str] | None = None,
                      pr: int | None = None, session: str | None = None) -> dict:
        """Append an intention after the run's head, or start a new tree (root).

        The new intention is *open*: commits on this branch are tagged with it until the
        agent's turn ends, `git intention done`, or the next `new`/`clarify`.

        `base` makes a root whose replays start at that earlier commit. Existing commits
        between `base` and HEAD are adopted by the root, since they can't get trailers
        without rewriting history. `commits` attaches existing commits (a merged pull
        request, say) instead; that intention's work is already done, so it isn't opened.
        """
        self.require_init()
        prompt = prompt.strip()
        if not prompt:
            raise IntentionError("empty prompt")
        run = self.current_run()
        if run.get("queue") or run.get("replaying"):
            raise IntentionError(
                f"a replay is in progress on {run['branch']} ({len(run.get('queue', []))} intentions left). "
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
        if parent and not commits and is_dirty(self.root):
            if not commit_leftovers:
                raise IntentionError(
                    "there are uncommitted changes that belong to the current work. Commit them "
                    "first, or pass --commit to commit them for you.")
            self._commit_open(run["branch"], parent)
        self.close(run["branch"])
        iid = new_id()
        rec = {"id": iid, "parent": parent, "title": title or title_of(prompt), "prompt": prompt,
               "created": now(), "author": user_name(self.root), "source": source,
               "branch": run["branch"]}
        if commits:
            rec["commits"] = commits
        if pr:
            rec["pr"] = pr
        head_sha = rev_parse("HEAD", self.root)
        if parent is None:
            rec["base"] = base_sha or head_sha
            if rec["base"] != head_sha:
                rec["adopted"] = head_sha
        run["head"] = iid
        run.setdefault("starts", {})[iid] = head_sha
        self.write({f"intentions/{iid}.json": rec, **self.save_run_changes(run)},
                   f"intention {iid}: {rec['title']}")
        if not commits:
            self.set_open("intention", iid, iid, run["branch"], session)
        return rec

    def _commit_open(self, branch: str, fallback: str | None):
        """Commit leftovers to whatever is open (or `fallback`, an intention)."""
        item = self.open_item(branch)
        if item:
            key = TRAILER if item["kind"] == "intention" else CLAR_TRAILER
            self.commit_work(item["id"], key=key,
                             message=None if key == TRAILER else "clarification: leftovers")
        elif fallback:
            self.commit_work(fallback)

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

    def clarification(self, cid: str) -> dict:
        for c in self.clarifications():
            if c["id"] == cid:
                return c
        raise IntentionError(f"unknown clarification {cid}")

    def add_clarification(self, text: str, on: str = "@", commits: list[str] | None = None,
                          pr: int | None = None, session: str | None = None) -> dict:
        """Attach a clarification and open it: commits are tagged `Clarification: <id>`."""
        self.require_init()
        run = self.current_run()
        iid = self.resolve(on)
        if not iid:
            raise IntentionError("there is no current intention to clarify; add one with `git intention new`")
        if self.is_merge(iid):
            raise IntentionError(f"{iid} is a merge; clarify one of the intentions it merges")
        cid = new_id()
        rec = {"id": cid, "intention": iid, "branch": run["branch"], "model": run.get("model"),
               "agent": run.get("agent"), "text": text.strip(), "created": now(),
               "author": user_name(self.root)}
        if commits:
            rec["commits"] = commits
        if pr:
            rec["pr"] = pr
        changes = {f"clarifications/{iid}/{cid}.json": rec}
        if run.get("inferred") or not self.store.read(run_file(run["branch"])):
            changes.update(self.save_run_changes(run))
        self.write(changes, f"clarify {iid} on {run['branch']}")
        if not commits:
            self.close(run["branch"])
            self.set_open("clarification", cid, iid, run["branch"], session)
        return rec

    def set_run(self, **fields) -> dict:
        run = self.current_run()
        run.update({k: v for k, v in fields.items() if v is not None})
        self.write(self.save_run_changes(run), f"run {run['branch']}: update")
        return run

    # ============================================================ open / close
    # Which intention or clarification new commits belong to. Local to this clone
    # (.git/intention/state.json): it changes every agent turn and means nothing elsewhere.
    def _state_file(self) -> str:
        return os.path.join(self.local, "state.json")

    def _state(self) -> dict:
        try:
            with open(self._state_file()) as fh:
                st = json.load(fh)
        except (FileNotFoundError, json.JSONDecodeError):
            st = {}
        for key in ("open", "last", "seen"):
            st.setdefault(key, {})
        return st

    def _save_state(self, st: dict):
        os.makedirs(self.local, exist_ok=True)
        tmp = self._state_file() + f".{os.getpid()}.tmp"
        with open(tmp, "w") as fh:
            json.dump(st, fh, indent=2)
        os.replace(tmp, self._state_file())

    def _branch(self, branch: str | None) -> str | None:
        return branch or current_branch(self.root)

    def open_item(self, branch: str | None = None) -> dict | None:
        branch = self._branch(branch)
        return self._state()["open"].get(branch) if branch else None

    def set_open(self, kind: str, xid: str, iid: str, branch: str | None = None,
                 session: str | None = None):
        branch = self._branch(branch)
        if not branch:
            return
        st = self._state()
        st["open"][branch] = {"kind": kind, "id": xid, "intention": iid, "session": session,
                              "opened": now()}
        self._save_state(st)

    def close(self, branch: str | None = None, session: str | None = None) -> dict | None:
        """Stop tagging commits. With `session`, only close what that agent session opened."""
        branch = self._branch(branch)
        st = self._state()
        item = st["open"].get(branch) if branch else None
        if not item or (session is not None and item.get("session") != session):
            return None
        st["last"][branch] = st["open"].pop(branch)
        self._save_state(st)
        return item

    def reopen(self, branch: str | None = None, session: str | None = None) -> dict:
        branch = self._branch(branch)
        st = self._state()
        if branch in st["open"]:
            item = st["open"][branch]
        else:
            item = st["last"].get(branch)
            if not item:
                raise IntentionError("nothing to reopen on this branch")
        item = {**item, "session": session, "opened": now()}
        st["open"][branch] = item
        self._save_state(st)
        return item

    # ========================================================= adopting work
    def rev_range(self, spec: str) -> list[str]:
        """Commits in `A..B` (or the single commit `A`), oldest first; must be on HEAD."""
        try:
            if ".." in spec:
                shas = git("rev-list", "--reverse", spec, cwd=self.root).split()
            else:
                shas = [git("rev-parse", "--verify", f"{spec}^{{commit}}", cwd=self.root).strip()]
        except GitError:
            raise IntentionError(f"not a commit or range: {spec}") from None
        if not shas:
            raise IntentionError(f"{spec} contains no commits")
        if not git_ok("merge-base", "--is-ancestor", shas[-1], "HEAD", cwd=self.root):
            raise IntentionError(f"{spec} is not part of the checked-out branch")
        return shas

    def pr_info(self, number: int) -> dict:
        fields = "number,title,body,state,mergeCommit,commits,baseRefName"
        try:
            p = subprocess.run(["gh", "pr", "view", str(number), "--json", fields],
                               cwd=self.root, capture_output=True, text=True)
        except FileNotFoundError:
            raise IntentionError("--pr needs the GitHub CLI (gh). Without it, use --commits A..B") from None
        if p.returncode:
            raise IntentionError(f"gh pr view {number} failed: {p.stderr.strip()}")
        return json.loads(p.stdout)

    def pr_commits(self, info: dict) -> list[str]:
        """The commits a merged pull request left on this branch, for any merge method."""
        n = info["number"]
        mc = (info.get("mergeCommit") or {}).get("oid")
        if info.get("state") != "MERGED" or not mc:
            raise IntentionError(f"PR #{n} is not merged yet. Record it once it is merged "
                                 "(or attach commits now with --commits A..B)")
        if not git_ok("cat-file", "-e", f"{mc}^{{commit}}", cwd=self.root):
            raise IntentionError(f"PR #{n}'s merge commit {mc[:10]} isn't here yet; run `git pull` first")
        if not git_ok("merge-base", "--is-ancestor", mc, "HEAD", cwd=self.root):
            raise IntentionError(f"PR #{n} was merged into {info.get('baseRefName')}, which isn't "
                                 "checked out here (or needs a `git pull`)")
        parents = git("rev-list", "--parents", "-n", "1", mc, cwd=self.root).split()[1:]
        if len(parents) > 1:  # merge commit: it and everything it brought in
            shas = git("rev-list", "--reverse", f"{parents[0]}..{mc}", cwd=self.root).split()
        else:
            pr_shas = [c["oid"] for c in info.get("commits", [])]
            heads = [c.get("messageHeadline") for c in info.get("commits", [])]
            shas = [mc]  # squash
            if mc in pr_shas:  # fast-forward
                shas = [s for s in pr_shas if git_ok("cat-file", "-e", s, cwd=self.root)]
            elif len(pr_shas) > 1:  # rebase: same subjects, new hashes
                out = git("log", "--first-parent", "-n", str(len(pr_shas)), "--format=%H%x1f%s",
                          mc, cwd=self.root)
                recent = [ln.split("\x1f", 1) for ln in out.splitlines()][::-1]
                if [s for _, s in recent] == heads:
                    shas = [h for h, _ in recent]
        mentioned = set()
        for s in shas:
            ints, _ = scan_refs(git("log", "-1", "--format=%B", s, cwd=self.root))
            mentioned |= {i for i in ints if i in self.intentions()}
        if mentioned:
            raise IntentionError(f"PR #{n} already carries intention {', '.join(sorted(mentioned))}; "
                                 "it was recorded when it was made")
        return shas

    # ============================================================== merges
    def reconcile(self, branch: str | None = None) -> list[str]:
        """Bring a branch's run up to date with intentions merged into it.

        Finds intention ids in commits that arrived by merge, squash or rebase. If one
        continues the run's head, the head moves forward; if it is a sibling, a merge
        node joins the two so replays rebuild both, in merge order.
        """
        branch = self._branch(branch)
        if not branch or not self.initialized:
            return []
        tip = rev_parse(f"refs/heads/{branch}", self.root)
        if not tip:
            return []
        run = self.get_run(branch)
        if run and (run.get("queue") or run.get("replaying")):
            return []
        st = self._state()
        seen = st["seen"].get(branch)
        if seen == tip:
            return []
        path = self.run_path(run)
        if seen and git_ok("cat-file", "-e", f"{seen}^{{commit}}", cwd=self.root):
            rng, opts = f"{seen}..{tip}", ()
        elif path and self.base_of(path):
            rng, opts = f"{self.base_of(path)}..{tip}", ()
        else:
            rng, opts = tip, ("--max-count=2000",)
        known = self.intentions()
        adopt_i, _ = self._adoptions()
        found, unknown = [], set()
        for sha, _, _, _, body in self._bodies(rng, "--reverse", *opts):
            ints, _ = scan_refs(body)
            for i in ints + adopt_i.get(sha, []):
                if i not in known:
                    unknown.add(i)
                elif i not in found:
                    found.append(i)
        notes = []
        covered = set(path)
        cands = [y for y in found if y not in covered]
        anc = {y: set(self.path_to(y)) for y in cands}
        tips = [y for y in cands if not any(z != y and y in anc[z] for z in cands)]
        if tips:
            run = run or self._blank_run(branch)
            changes = {}
            head = run.get("head")
            for y in tips:
                if head and y in set(self.path_to(head)):
                    continue
                if not head or head in anc[y]:
                    head = y
                    notes.append(f"{branch} continues with intention {y} \"{known[y]['title']}\"")
                    continue
                mid = new_id()
                title = title_of(f"merge {known[head]['title']} + {known[y]['title']}")
                rec = {"id": mid, "kind": "merge", "parent": head, "merged": [y], "title": title,
                       "prompt": "", "created": now(), "author": user_name(self.root),
                       "source": "merge", "branch": branch}
                changes[f"intentions/{mid}.json"] = rec
                known[mid] = rec  # the cache, so path_to() sees it before it is written
                head = mid
                notes.append(f"{branch} merged intention {y} \"{known[y]['title']}\" "
                             f"(merge node {mid})")
            if head != run.get("head"):
                run["head"] = head
                run.setdefault("starts", {})[head] = tip
                changes.update(self.save_run_changes(run))
            if changes:
                self.write(changes, f"{branch}: take in merged intentions")
                closed = self.close(branch)
                if closed:
                    notes.append(f"closed {closed['kind']} {closed['id']}; commits are untagged "
                                 "until the next `new`, `clarify` or `reopen`")
        if unknown:
            notes.append(f"commits on {branch} mention intention(s) {', '.join(sorted(unknown))} that "
                         "aren't in your intentions branch; run `git intention pull`")
        else:
            st = self._state()
            st["seen"][branch] = tip
            self._save_state(st)
        return notes

    def forget_seen(self):
        st = self._state()
        st["seen"] = {}
        self._save_state(st)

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
                              forked_from={"branch": src["branch"], "intention": iid, "commit": commit},
                              starts=self._starts_upto(src, iid))
        cwd = self._make_branch(new_branch, commit, worktree, checkout)
        self.write(self.save_run_changes(run), f"fork {new_branch} from {src['branch']}@{iid}")
        return run, cwd

    def _starts_upto(self, run: dict | None, iid: str) -> dict:
        """The start markers of `run` for the path up to `iid` (they stay valid on a fork)."""
        keep = set(self.path_to(iid))
        return {k: v for k, v in ((run or {}).get("starts") or {}).items() if k in keep}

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
            starts = self._starts_upto(self.get_run(src_branch), x)
        else:
            start = self.base_of(path)
            head, queue, starts = None, path, {}
        if not start:
            raise IntentionError("the root intention has no base commit to start from")
        if agent and agent not in self.config()["agents"]:
            raise IntentionError(f"unknown agent {agent}; configure it with `git intention config`")
        wt = None if here else (worktree or self.default_worktree(new_branch))
        cwd = self._make_branch(new_branch, start, wt, checkout=True)
        run = self._blank_run(new_branch, head, queue=queue, model=model, agent=agent,
                              replay_of=tip_id, forked_from=forked_from, worktree=wt,
                              starts=starts, replaying=bool(queue))
        self.write(self.save_run_changes(run), f"replay {new_branch}: {len(queue)} intentions")
        return run, cwd

    def advance(self, commit_leftovers: bool = True) -> dict | None:
        """Finish the current replay step and move to the next queued intention.

        Merge nodes have no prompt: the replay passes through them. Returns None when
        the replay is over (and marks it finished).
        """
        run = self.current_run()
        if not run.get("queue") and not run.get("replaying"):
            return None
        if run.get("head") and is_dirty(self.root):
            if not commit_leftovers:
                raise IntentionError("uncommitted changes; commit them or drop --no-commit")
            self.commit_work(run["head"])
        while run.get("queue"):
            run["head"] = run["queue"].pop(0)
            run.setdefault("starts", {})[run["head"]] = rev_parse("HEAD", self.root)
            if not self.is_merge(run["head"]):
                self.write(self.save_run_changes(run), f"replay {run['branch']}: next {run['head']}")
                return self.intention(run["head"])
        run.pop("replaying", None)
        self.write(self.save_run_changes(run), f"replay {run['branch']}: finished")
        return None

    def abort_replay(self) -> int:
        run = self.current_run()
        n = len(run.get("queue", []))
        run["queue"] = []
        run.pop("replaying", None)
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
            path = self.run_path(run)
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
        self.forget_seen()
        self._intentions = None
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
