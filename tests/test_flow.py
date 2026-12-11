"""End-to-end tests: each one drives `git intention` against a temporary repo."""

import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


class Flow(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="gi-test-")
        bindir = os.path.join(self.tmp, "bin")
        os.makedirs(bindir)
        shim = os.path.join(bindir, "git-intention")
        with open(shim, "w") as fh:
            fh.write(f'#!/bin/sh\nPYTHONPATH="{ROOT}" exec "{sys.executable}" -m git_intention "$@"\n')
        agent = os.path.join(bindir, "fakeagent")
        with open(agent, "w") as fh:
            # "model": writes <first word>.txt containing the prompt and $FAKE_MODEL
            fh.write('#!/bin/sh\np=$(cat); f=$(echo "$p" | head -1 | cut -d: -f1)\n'
                     'echo "$p $FAKE_MODEL" > "$f.txt"\n')
        os.chmod(shim, 0o755)
        os.chmod(agent, 0o755)
        self.env = {**os.environ, "PATH": f"{bindir}:{os.environ['PATH']}", "NO_COLOR": "1",
                    "HOME": self.tmp, "GIT_CONFIG_NOSYSTEM": "1"}
        self.repo = os.path.join(self.tmp, "proj")
        self.sh("git init -q proj && cd proj && git config user.email t@t && git config user.name t",
                cwd=self.tmp)
        self.gi("init")

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    # ------------------------------------------------------------ helpers
    def sh(self, cmd, cwd=None, input=None, check=True):
        p = subprocess.run(cmd, shell=True, cwd=cwd or self.repo, env=self.env, input=input,
                           capture_output=True, text=True)
        if check and p.returncode:
            self.fail(f"{cmd} failed:\n{p.stdout}\n{p.stderr}")
        return p.stdout

    def gi(self, *args, cwd=None, input=None, check=True):
        p = subprocess.run(["git-intention", *args], cwd=cwd or self.repo, env=self.env,
                           input=input, capture_output=True, text=True)
        if check and p.returncode:
            self.fail(f"git intention {' '.join(args)} failed:\n{p.stdout}\n{p.stderr}")
        return p

    def read_json(self, rel):
        with open(os.path.join(self.repo, rel)) as fh:
            return json.load(fh)

    def work(self, name, cwd=None):
        self.sh(f"echo {name} > {name}.txt && git add -A && git commit -qm 'add {name}'", cwd=cwd)

    def trailers(self, ref="HEAD", cwd=None):
        out = self.sh(f"git log --first-parent --format='%(trailers:key=Intention,valueonly)%x1e' {ref}",
                      cwd=cwd)
        return [x.strip() for x in out.split("\x1e") if x.strip()]

    def replay(self, branch, *args, agent="fakeagent"):
        """`git intention replay`, then drive it the way the docs say: a loop over `next --print`."""
        self.gi("replay", branch, *args)
        wt = self.repo + "--" + branch.replace("/", "-")
        self.sh(f'while p=$(git-intention next --print); do printf "%s\\n" "$p" | {agent}; done',
                cwd=wt)
        return wt

    def new(self, prompt, cwd=None, *extra):
        out = self.gi("new", prompt, *extra, cwd=cwd).stdout
        return out.split()[4]  # "✓ new intention #N <id> ..."

    # -------------------------------------------------------------- tests
    def test_commits_are_tagged_with_current_intention(self):
        a = self.new("alpha: first")
        self.work("alpha")
        b = self.new("beta: second")
        self.work("beta")
        self.assertEqual(self.trailers(), [b, a])
        # an explicit message with its own trailers keeps them and gains ours in the same block
        self.sh("echo x >> beta.txt && git commit -qam 'tweak' -m 'Signed-off-by: t <t@t>'")
        msg = self.sh("git log -1 --format=%B")
        self.assertIn(f"Signed-off-by: t <t@t>\nIntention: {b}", msg)

    def test_new_refuses_to_mix_uncommitted_work(self):
        a = self.new("alpha: first")
        self.sh("echo half > alpha.txt")
        p = self.gi("new", "beta: second", check=False)
        self.assertNotEqual(p.returncode, 0)
        self.assertIn("uncommitted", p.stderr)
        b = self.new("beta: second", None, "--commit")
        self.assertEqual(self.trailers(), [a])  # leftovers went to alpha
        self.assertIn(b, self.gi("status").stdout)

    def test_clarifications_are_stored_but_not_replayed(self):
        self.new("alpha: make alpha")
        self.work("alpha")
        self.gi("clarify", "use uppercase please")
        log = self.gi("log").stdout
        self.assertIn("clarified: use uppercase please", log)
        wt = self.replay("run/fake", "--agent", "fake", "--model", "m1")
        with open(os.path.join(wt, "alpha.txt")) as fh:
            content = fh.read()
        self.assertIn("alpha: make alpha", content)
        self.assertNotIn("uppercase", content)

    def test_replay_recreates_project_and_can_continue_into_a_tree(self):
        a = self.new("alpha: make alpha")
        self.work("alpha")
        b = self.new("beta: make beta")
        self.work("beta")
        wt = self.replay("run/x", "--agent", "fake", "--model", "mx")
        self.assertEqual(self.trailers(cwd=wt), [b, a])
        self.assertTrue(os.path.exists(os.path.join(wt, "beta.txt")))
        # continue working on the replayed branch: the tree branches after b
        c = self.new("gamma: only on x", wt)
        self.work("gamma", cwd=wt)
        d = self.new("delta: only on master")
        tree = self.gi("tree").stdout
        self.assertIn(c, tree)
        self.assertIn(d, tree)
        self.assertIn("├─", tree)  # b has two children
        # branching from a run made with plain git keeps the run's place in the tree
        self.sh("git checkout -q -b feature/y", cwd=wt)
        e = self.new("epsilon: after gamma", wt)
        show = self.gi("show", e, cwd=wt).stdout
        self.assertIn(f"parent:   #3 {c}", show)

    def test_replay_from_reuses_good_work(self):
        a = self.new("alpha: make alpha")
        self.work("alpha")
        self.new("beta: make beta")
        self.work("beta")
        self.new("gamma: make gamma")
        self.work("gamma")
        wt = self.replay("run/partial", "--from", "master@#2")
        def txt(n):
            with open(os.path.join(wt, f"{n}.txt")) as fh:
                return fh.read()
        self.assertEqual(txt("alpha"), "alpha\n")       # kept from master
        self.assertEqual(txt("beta"), "beta\n")         # kept from master
        self.assertIn("gamma: make gamma", txt("gamma"))  # replayed
        self.assertTrue(a)

    def test_manual_replay_with_next(self):
        self.new("alpha: make alpha")
        self.work("alpha")
        self.new("beta: make beta")
        self.work("beta")
        self.gi("replay", "run/hand", "--worktree", os.path.join(self.tmp, "hand"))
        wt = os.path.join(self.tmp, "hand")
        self.assertEqual(self.gi("next", "--print", cwd=wt).stdout.strip(), "alpha: make alpha")
        self.sh("echo mine > alpha.txt", cwd=wt)  # left uncommitted on purpose
        p = self.gi("new", "zeta", cwd=wt, check=False)
        self.assertIn("replay is in progress", p.stderr)
        self.assertIn("REPLAY in progress", self.gi("status", cwd=wt).stdout)
        out = self.gi("next", cwd=wt).stdout
        self.assertIn("REPLAY step 2 of 2", out)
        self.assertIn(">>> PROMPT\nbeta: make beta\n<<< END PROMPT", out)
        self.assertIn("commit your work and run `git intention next`", out)
        self.assertEqual(len(self.trailers(cwd=wt)), 1)  # leftovers auto-committed to alpha
        self.sh("echo b > beta.txt && git add -A && git commit -qm beta", cwd=wt)
        self.assertEqual(len(self.trailers(cwd=wt)), 2)  # the agent's own commit is tagged too
        self.assertIn("replay is complete", self.gi("next", cwd=wt).stdout)
        self.assertNotIn("REPLAY", self.gi("status", cwd=wt).stdout)

    def test_fork_at_earlier_intention(self):
        a = self.new("alpha: make alpha")
        self.work("alpha")
        self.new("beta: make beta")
        self.work("beta")
        self.gi("fork", "alt", "--at", "#1")
        self.assertFalse(os.path.exists(os.path.join(self.repo, "beta.txt")))
        alt = self.new("beta2: different second step")
        self.assertIn(f"parent:   #1 {a}", self.gi("show", alt).stdout)

    def test_specs_test_matrix_across_runs(self):
        a = self.new("alpha: make alpha")
        self.work("alpha")
        b = self.new("beta: make beta")
        self.work("beta")
        os.makedirs(os.path.join(self.repo, "spec"))
        with open(os.path.join(self.repo, "spec", "has_alpha.sh"), "w") as fh:
            fh.write("test -f alpha.txt\n")
        with open(os.path.join(self.repo, "spec", "has_beta.sh"), "w") as fh:
            fh.write("grep -q beta beta.txt\n")
        self.gi("spec", "feature", "add", "alpha", "-t", "alpha exists", "--on", a)
        self.gi("spec", "feature", "add", "beta", "-t", "beta exists", "--on", b)
        self.gi("spec", "test", "add", "spec/has_alpha.sh", "--feature", "alpha", "--move")
        self.gi("spec", "test", "add", "spec/has_beta.sh", "--feature", "beta", "--move")
        self.assertFalse(os.path.exists(os.path.join(self.repo, "spec", "has_alpha.sh")))
        self.gi("spec", "command", "sh {tests}")
        # a "model" that only does alpha
        self.replay("run/lazy", agent="sh -c 'cat >/dev/null; touch alpha.txt'")
        res = json.loads(self.gi("test", "master", "run/lazy", "--json").stdout)
        status = {r["branch"]: {k: v["status"] for k, v in r["features"].items()} for r in res}
        self.assertEqual(status["master"], {"alpha": "pass", "beta": "pass"})
        self.assertEqual(status["run/lazy"], {"alpha": "pass", "beta": "fail"})
        # --each: at intention #1 only the alpha feature applies
        res = json.loads(self.gi("test", "master", "--each", "--json").stdout)
        self.assertEqual(list(res[0]["features"]), ["alpha"])
        self.assertEqual(res[0]["skipped"], ["beta"])
        # spec tests never entered any branch's code
        self.assertNotIn("has_alpha", self.sh("git log master run/lazy --name-only --format="))

    def test_setup_writes_one_set_of_instructions(self):
        self.gi("setup")
        with open(os.path.join(self.repo, "AGENTS.md")) as fh:
            agents = fh.read()
        self.assertIn("git intention new --commit", agents)
        self.assertIn("If a replay is in progress", agents)
        with open(os.path.join(self.repo, "CLAUDE.md")) as fh:
            self.assertEqual(fh.read().strip(), "@AGENTS.md")
        self.gi("setup")  # idempotent
        with open(os.path.join(self.repo, "AGENTS.md")) as fh:
            self.assertEqual(fh.read().count("git-intention:begin"), 1)
        self.assertEqual(self.sh("git status --porcelain"), "")  # both excluded from git
        # replay worktrees get the (untracked) instructions too
        self.new("alpha: make alpha")
        self.gi("replay", "run/w")
        self.assertTrue(os.path.exists(self.repo + "--run-w/AGENTS.md"))
        # hooks from older versions do nothing and never fail
        p = self.gi("hook", "claude-prompt", input=json.dumps({"prompt": "x", "cwd": self.repo}))
        self.assertEqual(p.stdout, "")

    def test_setup_keeps_tracked_instruction_files(self):
        self.sh("printf '# Project rules\n' > AGENTS.md && printf 'Be brief.\n' > CLAUDE.md && "
                "git add -A && git commit -qm docs")
        self.gi("setup")
        with open(os.path.join(self.repo, "AGENTS.md")) as fh:
            text = fh.read()
        self.assertTrue(text.startswith("# Project rules\n"))
        self.assertIn("git-intention:begin", text)
        with open(os.path.join(self.repo, "CLAUDE.md")) as fh:
            self.assertEqual(fh.read(), "Be brief.\n\n@AGENTS.md\n")

    def test_replay_records_labels_for_comparison(self):
        self.new("alpha: make alpha")
        self.work("alpha")
        out = self.gi("replay", "run/ds", "--agent", "opencode", "--model", "deepseek-v3").stdout
        self.assertIn("git intention next` and follow its instructions", out)
        runs = {r["branch"]: r for r in json.loads(self.gi("runs", "--json").stdout)}
        self.assertEqual((runs["run/ds"]["agent"], runs["run/ds"]["model"]),
                         ("opencode", "deepseek-v3"))
        self.assertFalse(runs["run/ds"]["finished"])
        self.assertEqual(runs["run/ds"]["queued"], 1)
        self.assertTrue(runs["master"]["finished"])

    def test_data_survives_on_other_branches_and_pull_merges(self):
        self.new("alpha: make alpha")
        self.work("alpha")
        self.sh(f"git clone -q --bare {self.repo} {self.tmp}/remote.git && "
                f"git remote add origin {self.tmp}/remote.git")
        self.gi("push")
        self.sh(f"git clone -q {self.tmp}/remote.git clone", cwd=self.tmp)
        clone = os.path.join(self.tmp, "clone")
        self.sh("git config user.email t@t && git config user.name t", cwd=clone)
        self.gi("pull", cwd=clone)
        self.gi("init", cwd=clone)
        self.new("beta: from clone", clone)
        self.new("gamma: from origin")
        self.gi("push", cwd=clone)
        self.assertIn("merged", self.gi("pull").stdout)
        tree = self.gi("tree").stdout
        self.assertIn("beta: from clone", tree)
        self.assertIn("gamma: from origin", tree)

    def test_existing_project_adopts_history_with_base(self):
        # a project that existed before git-intention: base commit + two more
        self.work("readme")
        first = self.sh("git rev-parse HEAD").strip()
        self.work("app")
        self.work("lib")
        p = self.gi("new", "--base", "nope", "x", check=False)
        self.assertIn("unknown commit", p.stderr)
        out = self.gi("new", "--base", first, "app: build the app and lib").stdout
        root = out.split()[4]
        self.assertIn("adopted 2 existing commit(s)", out)
        self.work("extra")  # new work is tagged as usual
        log = self.gi("log").stdout
        self.assertIn("add app  (adopted)", log)
        self.assertIn("add lib  (adopted)", log)
        self.assertNotIn("untagged", log)
        # replay starts at the old commit, so the agent rebuilds app/lib from the prompt
        wt = self.replay("run/re")
        self.assertTrue(os.path.exists(os.path.join(wt, "readme.txt")))
        self.assertFalse(os.path.exists(os.path.join(wt, "lib.txt")))
        with open(os.path.join(wt, "app.txt")) as fh:
            self.assertIn("build the app", fh.read())
        # --from keeps the adopted work
        self.gi("replay", "run/keep", "--from", "master@#1")
        self.assertTrue(os.path.exists(self.repo + "--run-keep/lib.txt"))
        self.assertIn(root, self.gi("show", "#1").stdout)

    def test_base_must_be_an_ancestor(self):
        self.work("one")
        self.sh("git checkout -q -b side && echo s > s.txt && git add -A && git commit -qm side && git checkout -q -")
        p = self.gi("new", "--base", "side", "x", check=False)
        self.assertIn("not an ancestor", p.stderr)

    # ------------------------------------------------- open / close tagging
    def test_commits_are_tagged_only_while_open(self):
        a = self.new("alpha: first")
        self.work("alpha")
        self.assertIn("nothing open", self.gi("done").stdout + self.gi("status").stdout)
        self.work("chore")  # after `done`: untagged
        self.assertEqual(self.trailers(), [a])
        self.assertIn("add chore  (untagged)", self.gi("log").stdout)
        self.gi("reopen")
        self.work("more")
        self.assertEqual(self.trailers(), [a, a])

    def test_clarification_commits_and_late_clarifications(self):
        a = self.new("alpha: first")
        self.work("alpha")
        b = self.new("beta: second")
        self.work("beta")
        ends = lambda: [ln for ln in self.gi("show", a).stdout.splitlines() if "ends at" in ln]
        end_of_a = ends()
        out = self.gi("clarify", "--on", "#1", "alpha should shout").stdout
        cid = out.split()[2]
        self.sh("echo ALPHA > alpha.txt && git commit -qam 'shout alpha'")
        msg = self.sh("git log -1 --format=%B")
        self.assertIn(f"Clarification: {cid}", msg)
        self.assertNotIn("Intention:", msg)
        log = self.gi("log").stdout
        self.assertIn(f"shout alpha  clarification {cid}, landed after #2", log)
        # a late clarification doesn't move where #1 ended
        self.assertEqual(ends(), end_of_a)
        self.gi("fork", "alt", "--at", "#1")
        with open(os.path.join(self.repo, "alpha.txt")) as fh:
            self.assertEqual(fh.read(), "alpha\n")
        self.assertTrue(b)

    # ---------------------------------------------------------- merges / PRs
    def branch_with(self, name, prompt):
        """A feature branch off master with one intention and a commit."""
        self.sh(f"git checkout -q -b {name} master")
        iid = self.new(prompt)
        self.work(prompt.split(":")[0])
        self.sh("git checkout -q master")
        return iid

    def test_sibling_branches_merge_into_a_merge_node(self):
        a = self.new("alpha: make alpha")
        self.work("alpha")
        self.gi("done")
        ga = self.branch_with("fa", "ga: feature a")
        gb = self.branch_with("fb", "gb: feature b")
        self.sh("git merge -q fa")  # fast-forward: the post-merge hook moves the head
        self.assertIn(ga, self.gi("status").stdout)
        p = subprocess.run("git merge -q --no-ff fb -m 'Merge fb'", shell=True, cwd=self.repo,
                           env=self.env, capture_output=True, text=True)
        self.assertIn("merge node", p.stderr)
        self.assertNotIn("Intention:", self.sh("git log -1 --format=%B"))  # merge commit untagged
        tree = self.gi("tree").stdout
        self.assertIn(f"⑂ merge of {ga}, {gb}", tree)
        log = self.gi("log").stdout
        self.assertIn("Merge fb", log.split(gb)[1])  # the merge commit carries fb's work
        # ga ends where fb's merge begins
        fa_tip = self.sh("git rev-parse fa").strip()
        self.assertIn(f"master ends at {fa_tip[:10]}", self.gi("show", ga).stdout)
        # a replay rebuilds both, in merge order, and ends on the merge node
        wt = self.replay("run/m")
        self.assertEqual(self.trailers(cwd=wt), [gb, ga, a])
        self.assertTrue(os.path.exists(os.path.join(wt, "gb.txt")))
        self.assertIn("⑂ merge of", self.gi("status", cwd=wt).stdout + self.gi("log", cwd=wt).stdout)

    def test_squash_merge_is_noticed_on_the_next_command(self):
        self.new("alpha: make alpha")
        self.work("alpha")
        self.gi("done")
        ga = self.branch_with("fa", "ga: feature a")
        self.sh("git merge -q --squash fa && "
                f"git commit -qm 'Feature a (#5)' -m '* add ga' -m 'Intention: {ga}'")
        self.assertIn(f"Intention: {ga}", self.sh("git log -1 --format=%B"))
        status = self.gi("status")
        self.assertIn("continues with intention", status.stderr)
        self.assertIn(ga, status.stdout)
        self.assertIn("Feature a (#5)", self.gi("log").stdout.split(ga)[1])

    def test_unknown_intentions_suggest_a_pull(self):
        self.new("alpha: make alpha")
        self.sh("git commit -q --allow-empty -m x -m 'Intention: deadbeef'")
        self.assertIn("git intention pull", self.gi("status").stderr)

    def fake_gh(self, pr):
        path = os.path.join(self.tmp, "bin", "gh")
        with open(path, "w") as fh:
            fh.write(f"#!/bin/sh\ncat <<'JSON'\n{json.dumps(pr)}\nJSON\n")
        os.chmod(path, 0o755)

    def test_pull_request_without_intention_becomes_one(self):
        a = self.new("alpha: make alpha")
        self.work("alpha")
        self.gi("done")
        self.sh("git checkout -q -b pr")
        self.work("p1")
        self.work("p2")
        self.sh("git checkout -q master && git merge -q --no-ff pr -m 'Merge pull request #7'")
        merge = self.sh("git rev-parse HEAD").strip()
        self.fake_gh({"number": 7, "title": "pee: add p files", "body": "with care",
                      "state": "MERGED", "mergeCommit": {"oid": merge}, "baseRefName": "master",
                      "commits": [{"oid": "x", "messageHeadline": "add p1"},
                                  {"oid": "y", "messageHeadline": "add p2"}]})
        iid = self.new("", None, "--pr", "7", "--body")
        self.assertEqual(self.gi("prompt").stdout.strip(), "pee: add p files\n\nwith care")
        log = self.gi("log").stdout.split(iid)[1]
        self.assertIn("Merge pull request #7  (adopted)", log)
        self.assertIn("nothing open", self.gi("status").stdout)
        # a later PR that fixes intention #1: a clarification, attached to its commits
        self.work("fix")
        self.fake_gh({"number": 8, "title": "make alpha louder", "state": "MERGED",
                      "mergeCommit": {"oid": self.sh("git rev-parse HEAD").strip()},
                      "baseRefName": "master", "commits": [{"oid": "z", "messageHeadline": "squashed"}]})
        self.gi("clarify", "--pr", "8", "--on", "#1")
        log = self.gi("log").stdout
        self.assertIn("landed after #2", log.split(iid)[0])
        # a PR made with git-intention is already recorded
        self.fake_gh({"number": 9, "title": "t", "state": "MERGED",
                      "mergeCommit": {"oid": self.sh("git rev-parse HEAD~2").strip()},
                      "baseRefName": "master", "commits": []})
        p = self.gi("new", "--pr", "9", check=False)
        self.assertIn(f"already carries intention {a}", p.stderr)

    def test_commits_range_attaches_existing_work(self):
        self.new("alpha: make alpha")
        self.work("alpha")
        self.gi("done")
        start = self.sh("git rev-parse HEAD").strip()
        self.work("b1")
        self.work("b2")
        iid = self.new("beta: the b files", None, "--commits", f"{start}..HEAD")
        log = self.gi("log").stdout.split(iid)[1]
        self.assertIn("add b1  (adopted)", log)
        self.assertIn("add b2  (adopted)", log)
        p = self.gi("new", "--commits", "nope..HEAD", "x", check=False)
        self.assertIn("not a commit or range", p.stderr)

    def test_deleting_the_branch_turns_everything_off(self):
        self.gi("setup")
        self.new("alpha: make alpha")
        self.sh("git branch -D intentions")
        self.work("after")
        self.assertEqual(self.trailers()[:1], [])  # newest commit is untagged
        self.assertIn("not set up", self.gi("status").stdout)


if __name__ == "__main__":
    unittest.main()
