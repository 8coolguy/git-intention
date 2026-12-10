"""`git intention` command line."""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import tempfile
import textwrap

from . import hooks
from .core import IntentionError, Repo
from .gitutil import GitError, git

# ---------------------------------------------------------------- styling
_TTY = sys.stdout.isatty() and not os.environ.get("NO_COLOR")


def c(text, code):
    return f"\033[{code}m{text}\033[0m" if _TTY else str(text)


def dim(t): return c(t, "2")
def bold(t): return c(t, "1")
def yellow(t): return c(t, "33")
def green(t): return c(t, "32")
def red(t): return c(t, "31")
def cyan(t): return c(t, "36")


def status_color(s):
    return {"pass": green, "fail": red}.get(s, yellow)(s)


def hint(text):
    print(dim(f"hint: {text}"))


# ------------------------------------------------------------------ input
def edit_text(initial: str = "", help_text: str = "") -> str:
    editor = git("var", "GIT_EDITOR").strip() or os.environ.get("EDITOR", "vi")
    with tempfile.NamedTemporaryFile("w+", suffix=".md", delete=False) as fh:
        fh.write(initial)
        if help_text:
            fh.write("\n" + "\n".join(f"# {ln}" for ln in help_text.splitlines()) + "\n")
        name = fh.name
    try:
        subprocess.run(f'{editor} "{name}"', shell=True, check=True)
        with open(name) as fh:
            lines = [ln for ln in fh.read().splitlines() if not ln.startswith("#")]
        return "\n".join(lines).strip()
    finally:
        os.remove(name)


def read_text(words: list[str], use_editor: bool, help_text: str, initial: str = "") -> str:
    if words == ["-"] or (not words and not use_editor and not sys.stdin.isatty()):
        return sys.stdin.read().strip()
    if words and not use_editor:
        return " ".join(words).strip()
    return edit_text(" ".join(words) or initial, help_text)


# ---------------------------------------------------------------- helpers
def label(repo: Repo, iid: str, path: list[str] | None = None) -> str:
    it = repo.intention(iid)
    n = (path or repo.path_to(iid)).index(iid) + 1
    if it.get("kind") == "merge":
        names = ", ".join(yellow(x) for x in repo.parents(iid))
        return f"{bold('#' + str(n))} {yellow(iid)} {cyan('⑂ merge of')} {names}"
    return f"{bold('#' + str(n))} {yellow(iid)} {it['title']}"


def print_prompt(repo: Repo, it: dict, header: str = ""):
    width = min(os.get_terminal_size().columns if _TTY else 80, 100)
    print(cyan("─" * width))
    if header:
        print(bold(header))
    print(label(repo, it["id"]))
    print()
    for para in it["prompt"].splitlines():
        print(textwrap.fill(para, width) if para.strip() else "")
    print(cyan("─" * width))


# =============================================================== commands
def cmd_init(repo: Repo, a):
    for note in repo.init():
        print(f"✓ {note}")
    hint("record your first goal with `git intention new \"...\"`, or let your agent do it: "
         "`git intention setup claude`")
    if int(git("rev-list", "--count", "HEAD", cwd=repo.root).strip() or 0) > 1:
        hint("existing project? `git intention new --base <commit> \"<what the code does>\"` lets "
             "replays rebuild it from that commit; the commits since are adopted as intention #1")


def cmd_status(repo: Repo, a):
    if not repo.initialized:
        print("git-intention is not set up here. Run `git intention init`.")
        return
    print(hooks.describe(repo))
    run = repo.current_run()
    if run.get("model") or run.get("agent"):
        print(dim(f"run: agent={run.get('agent')} model={run.get('model')}"))
    if run.get("queue"):
        hint("`git intention next` moves to the next queued intention")


def pr_text(info: dict, body: bool) -> str:
    text = info["title"].strip()
    if body and (info.get("body") or "").strip():
        text += "\n\n" + info["body"].strip()
    return text


def cmd_new(repo: Repo, a):
    item, commits = None, None
    if a.pr is not None:
        info = repo.pr_info(a.pr)
        commits = repo.pr_commits(info)
        prompt = pr_text(info, a.body)
    elif a.inbox is not None:
        item = repo.peek_inbox(a.inbox)
        prompt = item["prompt"]
    else:
        prompt = read_text(a.prompt, a.edit, "Write the prompt for this intention.\n"
                           "It is replayed verbatim to every model, so make it stand on its own.\n"
                           "Lines starting with # are ignored.")
    if a.commits:
        commits = repo.rev_range(a.commits)
    rec = repo.add_intention(prompt, title=a.title, root=a.root,
                             source=a.source or ("agent" if item else "pr" if a.pr else "user"),
                             commit_leftovers=a.commit, base=a.base, commits=commits, pr=a.pr,
                             session=item.get("session") if item else None)
    if item:
        repo.take_inbox(a.inbox)
    print(f"✓ new intention {label(repo, rec['id'])}")
    if rec.get("parent"):
        print(dim(f"  after {rec['parent']} on {rec['branch']}"))
    else:
        print(dim(f"  root: replays start at commit {rec['base'][:10]}"))
        if rec.get("adopted"):
            n = len(git("rev-list", f"{rec['base']}..{rec['adopted']}", cwd=repo.root).split())
            print(dim(f"  adopted {n} existing commit(s) after it as this intention's work"))
    if commits:
        print(dim(f"  attached {len(commits)} existing commit(s)"
                  + (f" from PR #{a.pr}" if a.pr else "")))
        hint("its work is already done, so nothing is open; new commits stay untagged")
    else:
        hint("open: commits on this branch are tagged with it until `git intention done`, "
             "the next `new`, or the end of the agent's turn")


def cmd_clarify(repo: Repo, a):
    item, commits = None, None
    if a.pr is not None:
        info = repo.pr_info(a.pr)
        commits = repo.pr_commits(info)
        text = pr_text(info, a.body)
    elif a.inbox is not None:
        item = repo.peek_inbox(a.inbox)
        text = item["prompt"]
    else:
        text = read_text(a.text, a.edit, "Clarification for the current intention (not replayed).")
    if a.commits:
        commits = repo.rev_range(a.commits)
    if not text:
        raise IntentionError("empty clarification")
    rec = repo.add_clarification(text, on=a.on, commits=commits, pr=a.pr,
                                 session=item.get("session") if item else None)
    if item:
        repo.take_inbox(a.inbox)
    print(f"✓ clarification {rec['id']} on {label(repo, rec['intention'])} ({rec['branch']})")
    if commits:
        print(dim(f"  attached {len(commits)} existing commit(s)"
                  + (f" from PR #{a.pr}" if a.pr else "")))
    else:
        hint("open: commits are tagged `Clarification: " + rec["id"] + "` until `git intention done`")
    if a.send:
        run = repo.current_run()
        agent = a.agent or run.get("agent")
        if not agent:
            raise IntentionError("no agent known for this run; pass --agent")
        code = repo.run_agent(agent, run.get("model"), text, resume=True)
        repo.commit_work(rec["id"], f"clarify: {text.splitlines()[0][:60]}", key="Clarification")
        print(f"agent exited with {code}")


def describe_item(repo: Repo, item: dict) -> str:
    if item["kind"] == "intention":
        return f"intention {label(repo, item['id'])}"
    return f"clarification {yellow(item['id'])} of {label(repo, item['intention'])}"


def cmd_done(repo: Repo, a):
    repo.require_init()
    item = repo.close()
    if not item:
        print("nothing is open; commits are not being tagged")
        return
    print(f"✓ closed {describe_item(repo, item)}")
    hint("new commits stay untagged until the next `new`, `clarify` or `reopen`")


def cmd_reopen(repo: Repo, a):
    repo.require_init()
    session = None
    if a.inbox is not None:
        session = repo.peek_inbox(a.inbox).get("session")
    item = repo.reopen(session=session)
    if a.inbox is not None:
        repo.take_inbox(a.inbox)
    print(f"✓ reopened {describe_item(repo, item)}")


def cmd_edit(repo: Repo, a):
    iid = repo.resolve(a.id)
    it = repo.intention(iid)
    prompt = None
    if not a.title or a.edit:
        prompt = edit_text(it["prompt"], "Edit the prompt. It changes future replays only.")
    rec = repo.edit_intention(iid, prompt=prompt, title=a.title)
    print(f"✓ updated {label(repo, rec['id'])}")


def cmd_prompt(repo: Repo, a):
    iid = repo.resolve(a.id or "@")
    if not iid:
        raise IntentionError("no current intention")
    print(repo.intention(iid)["prompt"])


def cmd_log(repo: Repo, a):
    repo.require_init()
    branch = a.branch or repo.current_branch()
    run = repo.get_run(branch)
    path = repo.run_path(run)
    if not path:
        print(f"{branch} has no intentions yet.")
        return
    index = {iid: k for k, iid in enumerate(path)}
    clar = {}
    for cl in repo.clarifications():
        if cl["branch"] == branch or cl["intention"] in index:
            clar.setdefault(cl["intention"], []).append(cl)
    by = {}
    for cm in repo.attribute(branch, path, run):
        by.setdefault(cm["owner"], []).append(cm)
    meta = ", ".join(f"{k}={run[k]}" for k in ("agent", "model") if run.get(k))
    print(bold(branch) + (dim(f"  ({meta})") if meta else ""))
    if run.get("forked_from"):
        f = run["forked_from"]
        print(dim(f"forked from {f['branch']} at {f['intention']}"))
    item = repo.open_item(branch)
    for iid in path:
        marker = green(" ← head") if iid == run["head"] else ""
        if item and item["kind"] == "intention" and item["id"] == iid:
            marker += cyan(" (open)")
        print(f"{label(repo, iid, path)}{marker}")
        if a.prompts and not repo.is_merge(iid):
            for ln in repo.intention(iid)["prompt"].splitlines():
                print(dim(f"    │ {ln}"))
        for cm in by.get(iid, []):
            tag = ""
            if cm["kind"] == "adopted" or (cm["kind"] == "intention" and cm["sha"] in
                                           repo.intention(iid).get("commits", [])):
                tag = dim("  (adopted)")
            elif cm["kind"] == "clarification":
                tag = yellow(f"  clarification {cm['clarification']}")
                if cm["late"]:
                    tag += dim(f", landed after #{cm['span'] + 1}")
            elif cm["kind"] is None:
                tag = dim("  (untagged)")
            print(f"    {cyan(cm['short'])} {cm['subject']}{tag}")
        for cl in clar.get(iid, []):
            where = "" if cl["branch"] == branch else dim(f" (on {cl['branch']})")
            opened = cyan(" (open)") if item and item["id"] == cl["id"] else ""
            print(f"    {yellow('↳ clarified:')} {cl['text'].splitlines()[0]}{where}{opened}")
    if run.get("queue"):
        print(dim(f"queued for replay ({len(run['queue'])}):"))
        full = path + run["queue"]
        for iid in run["queue"]:
            print(dim(f"  #{full.index(iid) + 1} {iid} {repo.intention(iid)['title']}"))


def cmd_tree(repo: Repo, a):
    repo.require_init()
    runs = repo.runs()
    try:
        current = repo.current_branch()
    except IntentionError:
        current = None
    heads, members = {}, {}
    for r in runs:
        if not r.get("head"):
            continue
        heads.setdefault(r["head"], []).append(r["branch"])
        for iid in repo.run_path(r):
            members.setdefault(iid, set()).add(r["branch"])

    def walk(parent, prefix):
        kids = repo.children(parent)
        for i, it in enumerate(kids):
            last = i == len(kids) - 1
            branch_glyph = "" if parent is None else ("└─ " if last else "├─ ")
            tags = []
            for b in heads.get(it["id"], []):
                tags.append(green(b + ("*" if b == current else "")))
            line = f"{prefix}{branch_glyph}{label(repo, it['id'])}"
            if tags:
                line += "  ← " + ", ".join(tags)
            elif a.verbose and it["id"] in members:
                line += dim("  (" + ", ".join(sorted(members[it["id"]])) + ")")
            print(line)
            walk(it["id"], prefix + ("" if parent is None else ("   " if last else "│  ")))

    if not repo.intentions():
        print("no intentions yet")
    walk(None, "")


def cmd_show(repo: Repo, a):
    iid = repo.resolve(a.id)
    it = repo.intention(iid)
    print_prompt(repo, it)
    print(dim(f"created {it['created']} by {it.get('author')} ({it.get('source')}) on {it.get('branch')}"))
    if it.get("base"):
        adopted = f", adopted work up to {it['adopted'][:10]}" if it.get("adopted") else ""
        print(dim(f"replays start at {it['base'][:10]}{adopted}"))
    for p in repo.parents(iid):
        print(f"parent:   {label(repo, p)}")
    if it.get("pr"):
        print(dim(f"from pull request #{it['pr']}"))
    if it.get("commits"):
        print(dim(f"attached commits: {', '.join(x[:10] for x in it['commits'])}"))
    for k in repo.children(iid):
        print(f"child:    {label(repo, k['id'])}")
    for r in repo.runs():
        if iid in repo.run_path(r):
            try:
                end = repo.boundary(r["branch"], iid)[:10]
            except IntentionError:
                end = "?"
            print(f"run:      {green(r['branch'])} ends at {cyan(end)}"
                  + dim(f"  {r.get('agent') or ''} {r.get('model') or ''}"))
    for cl in repo.clarifications(iid):
        print(f"{yellow('clarification')} {cl['id']} on {cl['branch']}"
              + dim(f" ({cl.get('model') or 'unknown model'})"))
        for ln in cl["text"].splitlines():
            print(f"    {ln}")
    feats = [f for f in repo.features() if f.get("intention") == iid]
    for f in feats:
        print(f"feature:  {f['id']} - {f['title']} ({len(f['tests'])} test files)")


def cmd_runs(repo: Repo, a):
    repo.require_init()
    if a.model or a.agent or a.note:
        run = repo.set_run(model=a.model, agent=a.agent, note=a.note)
        print(f"✓ {run['branch']}: agent={run.get('agent')} model={run.get('model')}")
        return
    try:
        current = repo.current_branch()
    except IntentionError:
        current = None
    for r in repo.runs():
        star = "*" if r["branch"] == current else " "
        where = ""
        if r.get("head"):
            where = f"at #{len(repo.run_path(r))} {r['head']}"
        q = f", {len(r['queue'])} queued" if r.get("queue") else ""
        meta = " ".join(str(r[k]) for k in ("agent", "model") if r.get(k))
        print(f"{star} {green(r['branch'].ljust(28))} {where}{q}  {dim(meta)}")


def cmd_fork(repo: Repo, a):
    run, cwd = repo.fork(a.branch, at=a.at, worktree=a.worktree, checkout=not a.no_checkout)
    print(f"✓ {a.branch} forked at {label(repo, run['head'])}")
    if cwd != repo.root:
        print(f"  worktree: {cwd}")
    hint("new intentions here branch the tree from this point")


def drive(cwd: str, agent: str, model: str | None):
    repo = Repo(cwd)
    while True:
        it = repo.advance()
        if not it:
            break
        print_prompt(repo, it, f"replaying on {repo.current_branch()} with {agent}"
                     + (f" ({model})" if model else ""))
        code = repo.run_agent(agent, model, it["prompt"])
        repo.commit_work(it["id"])
        if code != 0:
            raise IntentionError(
                f"{agent} exited with {code} during {it['id']}. Fix things up in {cwd}, then run "
                "`git intention replay --resume` there.")
    print(green(f"✓ replay finished on {repo.current_branch()}"))
    hint(f"compare runs with `git intention test --all`, or keep going in {cwd} "
         "with `git intention new`")


def cmd_replay(repo: Repo, a):
    if a.abort:
        n = repo.abort_replay()
        print(f"✓ dropped {n} queued intentions")
        return
    if a.resume:
        run = repo.current_run()
        agent = a.agent or run.get("agent")
        if not agent:
            raise IntentionError("this run has no agent; pass --agent, or use `git intention next`")
        drive(repo.root, agent, a.model or run.get("model"))
        return
    if not a.branch:
        raise IntentionError("give the new branch name, e.g. `git intention replay run/sonnet --agent claude --model sonnet`")
    run, cwd = repo.start_replay(a.branch, tip=a.tip, source=getattr(a, "from"),
                                 agent=a.agent, model=a.model, worktree=a.worktree, here=a.here)
    total = len(run["queue"])
    print(f"✓ created {green(a.branch)} with {total} intentions queued")
    if cwd != repo.root:
        print(f"  worktree: {cwd}")
    print(dim("  clarifications are not replayed; the model only sees the intention prompts"))
    if a.agent and not a.manual:
        drive(cwd, a.agent, a.model)
    else:
        print("\nNext:")
        if cwd != repo.root:
            print(f"  cd {cwd}")
        print("  git intention next          # shows intention #1; give it to your agent")
        print("  git intention next --print  # or pipe it: git intention next --print | claude -p")


def cmd_next(repo: Repo, a):
    it = repo.advance(commit_leftovers=not a.no_commit)
    if not it:
        if a.print:
            sys.exit(1)
        print("nothing queued: the replay is complete.")
        hint("continue the project with `git intention new`")
        return
    if a.print:
        print(it["prompt"])
        return
    run = repo.current_run()
    left = len(run["queue"])
    print_prompt(repo, it, f"next intention on {run['branch']} ({left} left after this)")
    hint("hand this prompt to the agent; commits are tagged automatically. "
         "Run `git intention next` when it is done.")


def cmd_inbox(repo: Repo, a):
    if a.action == "drop":
        for n in a.n:
            repo.take_inbox(n)
        print(f"✓ dropped {', '.join('#' + str(n) for n in a.n)}")
        return
    if a.action == "clear":
        items = repo.inbox()
        for i in items:
            repo.take_inbox(i["n"])
        print(f"✓ cleared {len(items)}")
        return
    if a.action == "show":
        print(repo.peek_inbox(a.n[0])["prompt"])
        return
    items = repo.inbox()
    if not items:
        print("inbox is empty")
        return
    for i in items:
        print(f"{bold('#' + str(i['n']))} {dim(i['created'])} {dim(i.get('branch') or '')}")
        for ln in i["prompt"].splitlines()[:6]:
            print(f"    {ln}")
    hint("file each one with `new --inbox N`, `clarify --inbox N`, "
         "`spec feature add SLUG --inbox N` or `inbox drop N`")


def cmd_capture(repo: Repo, a):
    repo.require_init()
    text = read_text(a.text, False, "")
    if not text:
        raise IntentionError("empty prompt")
    n = repo.capture(text, agent=a.agent)
    print(n)


def cmd_spec(repo: Repo, a):
    repo.require_init()
    act = a.spec_action
    if act in (None, "list"):
        feats = repo.features()
        if not feats:
            print("no features yet")
            hint("`git intention spec feature add SLUG -t TITLE` then `git intention spec test add FILE --feature SLUG`")
        for f in feats:
            where = ""
            if f.get("intention") and f["intention"] in repo.intentions():
                where = f" from {f['intention']} {repo.intention(f['intention'])['title']}"
            print(f"{bold(f['id'])}  {f['title']}{dim(where)}")
            if f.get("description"):
                print(dim(textwrap.indent(f["description"], "    ")))
            for t in f["tests"]:
                print(f"    {cyan(t)}")
            if f.get("command"):
                print(dim(f"    command: {f['command']}"))
        cfg = repo.config()
        print(dim(f"test command: {cfg.get('test_command') or '(not set)'}"))
    elif act == "feature":
        if a.feature_action == "add":
            desc = a.description or ""
            if a.inbox is not None:
                desc = (desc + "\n" if desc else "") + repo.peek_inbox(a.inbox)["prompt"]
            on = None if a.always else a.on
            f = repo.add_feature(a.slug, a.title, desc, on=on, command=a.command)
            if a.inbox is not None:
                repo.take_inbox(a.inbox)
            print(f"✓ feature {f['id']}" + (dim(f" (applies from {f['intention']})") if f["intention"] else ""))
        elif a.feature_action == "rm":
            repo.remove_feature(a.slug)
            print(f"✓ removed {a.slug}")
        elif a.feature_action == "set":
            fields = {}
            if a.title:
                fields["title"] = a.title
            if a.description is not None:
                fields["description"] = a.description
            if a.command is not None:
                fields["command"] = a.command or None
            if a.on:
                fields["intention"] = repo.resolve(a.on)
            if a.always:
                fields["intention"] = None
            repo.update_feature(a.slug, **fields)
            print(f"✓ updated {a.slug}")
    elif act == "test":
        if a.test_action == "add":
            added = repo.add_spec_tests(a.paths, a.feature, move=a.move)
            for rel in added:
                print(f"✓ {rel} → {a.feature}")
        else:
            for rel in a.paths:
                repo.remove_spec_test(rel)
                print(f"✓ removed {rel}")
    elif act == "apply":
        rels = repo.apply_specs(slugs=a.features or None)
        for rel in rels:
            print(f"✓ wrote {rel}")
    elif act == "command":
        if a.feature:
            repo.update_feature(a.feature, command=a.command_text or None)
        else:
            repo.set_config("test_command", a.command_text or None)
        print(f"✓ test command: {a.command_text or '(cleared)'}")


def cmd_test(repo: Repo, a):
    branches = a.branches
    if a.all or not branches:
        branches = [r["branch"] for r in repo.runs() if r.get("head") and not r.get("queue")] \
            if a.all else [repo.current_branch()]

    def progress(branch, n, iid, commit):
        print(dim(f"testing {branch} #{n} {iid} at {commit[:10]}..."), file=sys.stderr)

    results = repo.run_tests(branches, at=a.at, each=a.each, progress=progress)
    if a.json:
        print(json.dumps(results, indent=2))
        return
    cols = [f"{r['branch']}" + (f"@#{r['index']}" if a.each or a.at else "") for r in results]
    feats = [f["id"] for f in repo.features()]
    if not feats:
        print("no features to test; add some with `git intention spec feature add`")
        return
    w0 = max(len(f) for f in feats + ["feature"])
    widths = [max(len(col), 11) for col in cols]
    print(bold("feature".ljust(w0)) + "  " + "  ".join(bold(col.ljust(w)) for col, w in zip(cols, widths)))
    for f in feats:
        cells = []
        for r, w in zip(results, widths):
            st = r["features"].get(f, {}).get("status", "n/a")
            cells.append(status_color(st) + " " * (w - len(st)))
        print(f.ljust(w0) + "  " + "  ".join(cells))
    totals = []
    for r in results:
        sts = [v["status"] for v in r["features"].values()]
        totals.append(f"{sts.count('pass')}/{len(sts)}")
    print(dim("passed".ljust(w0)) + "  " + "  ".join(dim(t.ljust(w)) for t, w in zip(totals, widths)))
    if a.verbose:
        for r in results:
            for fid, v in r["features"].items():
                if v["status"] != "pass" and v.get("output"):
                    print(cyan(f"\n── {r['branch']} #{r['index']} {fid} ({v['status']})"))
                    print(v["output"].rstrip())
    elif any(v["status"] not in ("pass",) for r in results for v in r["features"].values()):
        hint("-v shows the output of failing tests")


def cmd_config(repo: Repo, a):
    repo.require_init()
    if a.key is None:
        print(json.dumps(repo.config(), indent=2))
        return
    if a.value is None:
        node = repo.config()
        for part in a.key.split("."):
            node = node.get(part) if isinstance(node, dict) else None
        print(json.dumps(node, indent=2))
        return
    try:
        value = json.loads(a.value)
    except json.JSONDecodeError:
        value = a.value
    repo.set_config(a.key, value)
    print(f"✓ {a.key} = {json.dumps(value)}")


def cmd_push(repo: Repo, a):
    repo.require_init()
    repo.push(a.remote)
    print(f"✓ pushed intentions to {a.remote}")


def cmd_pull(repo: Repo, a):
    print(f"✓ {repo.pull(a.remote)}")
    for note in repo.reconcile():
        print(f"✓ {note}")


def cmd_setup(repo: Repo, a):
    if a.target == "claude":
        if not a.global_ and not repo.initialized:
            for note in repo.init():
                print(f"✓ {note}")
        notes = hooks.setup_claude(repo.root if repo else None, a.global_)
    else:
        notes = hooks.setup_agents_md(repo.root)
    for note in notes:
        print(f"✓ {note}")


def cmd_hook(a):
    if a.name == "commit-msg":
        hooks.commit_msg_hook(a.args[0])
    elif a.name == "claude-prompt":
        hooks.claude_prompt_hook()
    elif a.name == "claude-session":
        hooks.claude_session_hook()
    elif a.name == "claude-stop":
        hooks.claude_stop_hook()
    elif a.name == "post-merge":
        hooks.post_merge_hook()


# ================================================================= parser
def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="git intention",
                                description="Save the prompts behind your code and replay them with any model.")
    sub = p.add_subparsers(dest="cmd")

    sub.add_parser("init", help="set up git-intention in this repo")
    sub.add_parser("status", help="where you are")

    s = sub.add_parser("new", help="record a new intention (prompt) after the current one")
    s.add_argument("prompt", nargs="*", help="prompt text; omit to open your editor, '-' for stdin")
    s.add_argument("-t", "--title")
    s.add_argument("-e", "--edit", action="store_true", help="open the editor")
    s.add_argument("--inbox", type=int, metavar="N", help="use captured inbox prompt N")
    s.add_argument("--root", action="store_true", help="start a new tree instead of following the current intention")
    s.add_argument("--base", metavar="COMMIT",
                   help="start a new tree whose replays begin at this earlier commit; commits after it "
                        "are adopted as this intention's work (implies --root)")
    s.add_argument("--commit", action="store_true", help="commit leftover changes to what is open first")
    s.add_argument("--pr", type=int, metavar="N",
                   help="record merged pull request N: its title is the prompt, its commits the work (needs gh)")
    s.add_argument("--body", action="store_true", help="with --pr: add the PR description to the prompt")
    s.add_argument("--commits", metavar="RANGE",
                   help="attach existing commits (A..B, or one commit) as this intention's work")
    s.add_argument("--source", help=argparse.SUPPRESS)

    s = sub.add_parser("clarify", help="attach a model-specific clarification (never replayed)")
    s.add_argument("text", nargs="*")
    s.add_argument("-e", "--edit", action="store_true")
    s.add_argument("--on", default="@", help="intention (default: current), e.g. #1 for a late fix")
    s.add_argument("--inbox", type=int, metavar="N")
    s.add_argument("--pr", type=int, metavar="N", help="merged pull request N is this clarification")
    s.add_argument("--body", action="store_true", help="with --pr: include the PR description")
    s.add_argument("--commits", metavar="RANGE", help="attach existing commits (A..B, or one commit)")
    s.add_argument("--send", action="store_true", help="also send it to this run's agent (resumes its session)")
    s.add_argument("--agent")

    sub.add_parser("done", help="close the open intention or clarification; later commits stay untagged")
    s = sub.add_parser("reopen", help="tag commits with what was last closed again")
    s.add_argument("--inbox", type=int, metavar="N", help="drop inbox prompt N (a \"keep going\")")

    s = sub.add_parser("edit", help="edit an intention's prompt or title")
    s.add_argument("id")
    s.add_argument("-t", "--title")
    s.add_argument("-e", "--edit", action="store_true", help="edit the prompt as well as the title")

    s = sub.add_parser("prompt", help="print an intention's raw prompt")
    s.add_argument("id", nargs="?")

    s = sub.add_parser("log", help="intentions on a branch with their commits and clarifications")
    s.add_argument("branch", nargs="?")
    s.add_argument("-p", "--prompts", action="store_true", help="show full prompts")

    s = sub.add_parser("tree", help="the whole intention tree with run heads")
    s.add_argument("-v", "--verbose", action="store_true")

    s = sub.add_parser("show", help="one intention in detail")
    s.add_argument("id", nargs="?", default="@")

    s = sub.add_parser("runs", help="list runs; with flags, label the current run")
    s.add_argument("--model")
    s.add_argument("--agent")
    s.add_argument("--note")

    s = sub.add_parser("fork", help="branch the tree: new branch at the end of an intention")
    s.add_argument("branch")
    s.add_argument("--at", default="@", help="intention to fork after (default: current)")
    s.add_argument("--worktree", metavar="DIR")
    s.add_argument("--no-checkout", action="store_true")

    s = sub.add_parser("replay", help="recreate the project on a new branch by replaying intentions")
    s.add_argument("branch", nargs="?")
    s.add_argument("--tip", default="@", help="replay up to this intention (default: current)")
    s.add_argument("--from", metavar="BRANCH@INTENTION",
                   help="reuse that branch's work up to INTENTION and replay only the rest")
    s.add_argument("--agent", help="agent to drive automatically (claude, codex, ...)")
    s.add_argument("--model")
    s.add_argument("--worktree", metavar="DIR", help="where to check it out (default: sibling directory)")
    s.add_argument("--here", action="store_true", help="check out in this working tree instead of a worktree")
    s.add_argument("--manual", action="store_true", help="queue only; step with `git intention next`")
    s.add_argument("--resume", action="store_true", help="continue an automatic replay on this branch")
    s.add_argument("--abort", action="store_true", help="drop the remaining queue on this branch")

    s = sub.add_parser("next", help="move a replay to its next intention")
    s.add_argument("--print", action="store_true", help="print only the raw prompt (for piping to an agent)")
    s.add_argument("--no-commit", action="store_true")

    s = sub.add_parser("inbox", help="prompts captured by agent hooks, waiting to be filed")
    s.add_argument("action", nargs="?", choices=["list", "show", "drop", "clear"], default="list")
    s.add_argument("n", nargs="*", type=int)

    s = sub.add_parser("capture", help="add a prompt to the inbox (for custom agent hooks)")
    s.add_argument("text", nargs="*")
    s.add_argument("--agent")

    s = sub.add_parser("spec", help="feature map and tests shared by all runs")
    ss = s.add_subparsers(dest="spec_action")
    ss.add_parser("list")
    f = ss.add_parser("feature")
    fs = f.add_subparsers(dest="feature_action", required=True)
    fa = fs.add_parser("add")
    fa.add_argument("slug")
    fa.add_argument("-t", "--title")
    fa.add_argument("-d", "--description")
    fa.add_argument("--on", default="@", help="intention it applies from (default: current)")
    fa.add_argument("--always", action="store_true", help="applies to every intention")
    fa.add_argument("--command", help="test command for this feature ({tests} = its test files)")
    fa.add_argument("--inbox", type=int, metavar="N")
    fr = fs.add_parser("rm")
    fr.add_argument("slug")
    fset = fs.add_parser("set")
    fset.add_argument("slug")
    fset.add_argument("-t", "--title")
    fset.add_argument("-d", "--description")
    fset.add_argument("--on")
    fset.add_argument("--always", action="store_true")
    fset.add_argument("--command")
    t = ss.add_parser("test")
    ts = t.add_subparsers(dest="test_action", required=True)
    ta = ts.add_parser("add")
    ta.add_argument("paths", nargs="+")
    ta.add_argument("--feature", required=True)
    ta.add_argument("--move", action="store_true", help="remove the files from the working tree afterwards")
    tr = ts.add_parser("rm")
    tr.add_argument("paths", nargs="+")
    ap = ss.add_parser("apply", help="write the spec test files into the working tree")
    ap.add_argument("features", nargs="*")
    cm = ss.add_parser("command", help="set the default (or a feature's) test command")
    cm.add_argument("command_text", metavar="CMD", help="e.g. 'pytest -q {tests}'; empty string clears")
    cm.add_argument("--feature")

    s = sub.add_parser("test", help="run the spec tests against runs")
    s.add_argument("branches", nargs="*")
    s.add_argument("--all", action="store_true", help="every finished run")
    s.add_argument("--each", action="store_true", help="test at the end of every intention")
    s.add_argument("--at", help="test at the end of this intention")
    s.add_argument("-v", "--verbose", action="store_true")
    s.add_argument("--json", action="store_true")

    s = sub.add_parser("config", help="show or set config (e.g. agents.aider)")
    s.add_argument("key", nargs="?")
    s.add_argument("value", nargs="?", help="JSON value")

    for name in ("push", "pull"):
        s = sub.add_parser(name, help=f"{name} the intentions branch")
        s.add_argument("remote", nargs="?", default="origin")

    s = sub.add_parser("setup", help="connect an agent so it files intentions for you")
    s.add_argument("target", choices=["claude", "agents-md"])
    s.add_argument("--global", dest="global_", action="store_true",
                   help="install for every repo (~/.claude) instead of this one")

    sub.metavar = "{" + ",".join(c for c in sub.choices) + "}"  # before `hook`: keep it unlisted
    s = sub.add_parser("hook")
    s.add_argument("name", choices=["commit-msg", "post-merge", "claude-prompt", "claude-session",
                                    "claude-stop"])
    s.add_argument("args", nargs="*")
    return p


COMMANDS = {
    "init": cmd_init, "status": cmd_status, None: cmd_status, "new": cmd_new,
    "clarify": cmd_clarify, "done": cmd_done, "reopen": cmd_reopen, "edit": cmd_edit, "prompt": cmd_prompt, "log": cmd_log,
    "tree": cmd_tree, "show": cmd_show, "runs": cmd_runs, "fork": cmd_fork,
    "replay": cmd_replay, "next": cmd_next, "inbox": cmd_inbox, "capture": cmd_capture,
    "spec": cmd_spec, "test": cmd_test, "config": cmd_config, "push": cmd_push,
    "pull": cmd_pull, "setup": cmd_setup,
}

# commands that skip the check for intentions that arrived by merge
NO_RECONCILE = {"init", "setup", "push", "pull", "capture", "inbox", "config", "prompt"}


def main(argv=None):
    a = build_parser().parse_args(argv)
    if a.cmd == "hook":
        try:
            cmd_hook(a)
        except Exception:  # hooks must never break git or the agent
            pass
        return 0
    try:
        if a.cmd == "setup" and a.global_:
            if a.target != "claude":
                raise IntentionError("--global only applies to `setup claude`")
            for note in hooks.setup_claude(None, True):
                print(f"✓ {note}")
            return 0
        repo = Repo()
        if a.cmd not in NO_RECONCILE and repo.initialized:
            try:
                for note in repo.reconcile():
                    print(dim(f"git-intention: {note}"), file=sys.stderr)
            except (IntentionError, GitError):
                pass
        COMMANDS[a.cmd](repo, a)
        return 0
    except (IntentionError, GitError) as e:
        print(red(f"error: {e}"), file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        return 130
