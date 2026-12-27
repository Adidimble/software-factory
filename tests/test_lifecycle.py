"""Pause, approve, revise, stop, resume, lock - end to end on scripted runs."""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from minifactory import cli, fixes, forge, ledger, llm, locks, prcheck, worktree   # noqa: E402
from minifactory.state import RunState   # noqa: E402


class Runs(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.t = Path(self.tmp.name)
        self.run = self.t / "runs" / "r1"

    def tearDown(self):
        self.tmp.cleanup()

    def cli(self, *args):
        with open(os.devnull, "w") as null, mock.patch("sys.stdout", null), \
                mock.patch("sys.stderr", null):
            return cli.main(["--runs-dir", str(self.t / "runs"), *args])

    def build(self, *extra):
        return self.cli("build", "make me a calculator", "--repo", "me/calc", "--new-repo",
                        "--mock", "--quiet", "--run-id", "r1", "--work-dir", str(self.t / "w"), *extra)

    def status(self):
        return json.loads((self.run / "result.json").read_text())["status"]


class Lifecycle(Runs):
    def test_approval_pauses_before_any_work_then_builds(self):
        self.build("--approve-spec", "--check")
        self.assertEqual(self.status(), "awaiting_approval")
        self.assertEqual(json.loads((self.run / "state.json").read_text())["tasks"], [])
        self.cli("resume", "r1", "--approve-spec", "--quiet")
        self.assertEqual(self.status(), "done")
        self.assertTrue((self.run / "pr_review_0.md").exists())      # --check survived the pause

    def test_limit_is_checked_before_every_call_and_can_be_raised(self):
        self.build("--max-usd", "0.1")
        self.assertEqual(self.status(), "budget_exhausted")
        calls = [json.loads(l) for l in (self.run / "ledger.jsonl").read_text(encoding="utf-8").splitlines()]
        spent = [c["total_usd"] for c in calls if "total_usd" in c]
        self.assertLess(spent[-2], 0.1)             # nothing was started once it was used up
        self.cli("resume", "r1", "--max-usd", "5", "--quiet")
        self.assertEqual(self.status(), "done")

    def test_a_run_killed_mid_write_can_be_continued(self):
        self.build("--approve-spec")
        log = self.run / "ledger.jsonl"
        whole = log.read_bytes()
        log.write_bytes(whole + '{"t": 9, "kind": "tool", "x": "caf\u00e9'.encode()[:-1])
        with mock.patch("os.replace", side_effect=OSError("killed")), self.assertRaises(OSError):
            RunState.load(self.run / "state.json").save(self.run / "state.json")
        self.cli("resume", "r1", "--approve-spec", "--quiet")
        self.assertEqual(self.status(), "done")
        bad = [l for l in log.read_bytes()[len(whole):].splitlines() if not l.endswith(b"}")]
        self.assertEqual(len(bad), 1)                                # only the cut line; the next event is whole

    def test_revise_rewrites_the_spec_and_pauses_again(self):
        self.build("--approve-spec")
        self.cli("resume", "r1", "--revise", "with a history feature", "--quiet")
        self.assertEqual(self.status(), "awaiting_approval")
        state = json.loads((self.run / "state.json").read_text())
        self.assertTrue(any("history" in r["quote"] for r in state["requirements"]))

    def test_stop_is_clean_and_resumable(self):
        self.build("--approve-spec")
        (self.run / "stop").touch()
        with mock.patch.object(Path, "unlink"):          # keep the stop file through resume
            self.cli("resume", "r1", "--approve-spec", "--quiet")
        self.assertEqual(self.status(), "stopped")
        repo = json.loads((self.run / "config.json").read_text())["repo"]
        trees = subprocess.run(["git", "worktree", "list"], cwd=repo, capture_output=True, text=True)
        self.assertEqual(len(trees.stdout.splitlines()), 1, trees.stdout)
        self.cli("resume", "r1", "--quiet")
        self.assertEqual(self.status(), "done")

    def cut_off(self, wrote=None):
        """Use up the money right after the coder has written its file."""
        real = llm.MockProvider.call

        def call(provider, **kw):
            n = provider.counters.get(kw["who"], 0)
            if kw["who"].startswith("coder:") and n == 2:
                raise ledger.BudgetReached("the limit is used up")
            resp = real(provider, **kw)
            if wrote is not None and kw["who"].startswith("coder:") and n == 1:
                resp.content[0].input = {**resp.content[0].input, "content": wrote}
            return resp
        with mock.patch.object(llm.MockProvider, "call", call):
            self.build()
        self.assertEqual(self.status(), "budget_exhausted")
        state = RunState.load(self.run / "state.json")
        repo = json.loads((self.run / "config.json").read_text())["repo"]
        self.assertEqual(len(worktree.git(repo, "worktree", "list").splitlines()), 1)
        code = worktree.git(repo, "show", "factory/int-r1:src/calculator/__init__.py")
        return state.tasks[-1], code

    def test_work_that_was_cut_off_is_kept_when_the_tests_improved(self):
        task, code = self.cut_off()
        self.assertEqual((task.kind, task.status), ("coder", "done"), task.note)
        self.assertIn("cut off", task.note)
        self.assertIn("cannot divide by zero", code)
        self.cli("resume", "r1", "--quiet")
        self.assertEqual(self.status(), "done")

    def test_work_that_was_cut_off_is_dropped_when_they_did_not(self):
        task, code = self.cut_off(wrote="broken = True\n")
        self.assertNotEqual(task.status, "done")
        self.assertIn("NotImplementedError", code)
        self.cli("resume", "r1", "--quiet")
        self.assertEqual(self.status(), "done")

    def test_a_demo_is_never_published(self):
        self.build()
        with mock.patch.object(forge, "GitHubForge") as gh:
            self.assertEqual(self.cli("publish", "r1", "--quiet"), 1)
        gh.assert_not_called()

    def test_second_process_on_the_same_run_is_refused(self):
        self.build()
        with locks.hold(self.run / "lock"):
            self.assertTrue(locks.is_held(self.run / "lock"))
            self.assertEqual(self.cli("resume", "r1", "--quiet"), 4)
        self.assertFalse(locks.is_held(self.run / "lock"))


class Example(Runs):
    """The bundled library: code that exists, changed for real by a scripted model."""

    def setUp(self):
        super().setUp()
        self.repo = self.t / "example"
        shutil.copytree(ROOT / "example", self.repo, ignore=shutil.ignore_patterns(".git", "__pycache__"))

    def divide(self, *extra):
        self.cli("run", "Add division to the calc library, with a clear error when dividing by zero",
                 "--repo", str(self.repo), "--mock", "--quiet", *extra)
        self.run = next(d for d in (self.t / "runs").iterdir() if d.is_dir())
        return json.loads((self.run / "result.json").read_text(encoding="utf-8"))

    def tasks(self, result):
        return [t["title"] for t in result["tasks"]]

    def test_division_is_added_to_the_library_itself(self):
        result = self.divide()
        self.assertEqual([g["gate"] for g in result["gates"] if not g["pass"]], [], result["reason"])
        self.assertEqual(len(result["gates"]), 5)
        self.assertIn("3 new failing test(s)", result["gates"][2]["detail"])
        self.assertEqual(len(result["stated_requirements"]), 2)
        branch = f"factory/int-{result['run_id']}"
        changed = worktree.git(self.repo, "diff", "--name-only", f"HEAD...{branch}").split()
        self.assertEqual(changed, ["calc/__init__.py", "tests/acceptance/__init__.py",
                                   "tests/acceptance/test_division.py"])
        worktree.git(self.repo, "checkout", "-q", branch)       # and the library's own tests agree
        own = subprocess.run([sys.executable, "tests/run_tests.py"], cwd=self.repo, capture_output=True)
        self.assertEqual(own.returncode, 0, own.stdout)

    def test_new_tests_that_never_run_stop_the_build(self):
        """Red because of old failures, and red because no test is found."""
        for command in ("python tests/run_tests.py", "python -m unittest discover -s tests -p none_*.py"):
            with self.subTest(command):
                shutil.rmtree(self.t / "runs", ignore_errors=True)
                result = self.divide("--test-cmd", command)
                self.assertEqual(result["status"], "blocked")
                self.assertIn("G2a-redfirst", result["reason"])
                self.assertNotIn("Add divide to calc", self.tasks(result))      # no code was paid for

    def test_a_rewritten_suite_is_still_compared_with_the_original_code(self):
        self.divide("--test-cmd", "python tests/run_tests.py")
        state = RunState.load(self.run / "state.json")
        self.assertEqual(state.acceptance_files, [])
        before = state.tests_before
        self.assertTrue(before["finished"])
        with mock.patch("minifactory.tools.Workspace.run_tests", return_value=(True, "ok")):
            self.cli("resume", self.run.name, "--quiet")
        self.assertEqual(RunState.load(self.run / "state.json").tests_before, before)


class SpecRepair(Runs):
    """A spec that misses something the person said."""

    def forgetful(self, times):
        """The scripted planner, dropping one stated requirement the first `times` times."""
        real, asked = llm.MockProvider.call, []

        def call(provider, **kw):
            if kw["who"] == "spec":
                asked.append(str(kw["user"][0]["content"]))
                provider.counters.pop("spec", None)
            resp = real(provider, **kw)
            if kw["who"] == "spec" and len(asked) <= times:
                block = resp.content[0]
                block.input = json.loads(json.dumps(block.input))
                for ac in block.input["acceptance_criteria"]:
                    ac["covers"] = []
            return resp
        return mock.patch.object(llm.MockProvider, "call", call), asked

    def start(self):
        return self.cli("build", "make me a calculator with a history feature", "--repo", "me/calc", "--new-repo",
                        "--mock", "--quiet", "--run-id", "r1", "--work-dir", str(self.t / "w"), "--approve-spec")

    def test_it_is_sent_back_with_the_reason(self):
        patch, asked = self.forgetful(1)
        with patch:
            self.start()
        self.assertEqual(self.status(), "awaiting_approval")
        self.assertEqual(len(asked), 2)
        self.assertIn("stated but uncovered: REQ-1", asked[1])
        ids = [a["id"] for a in json.loads((self.run / "state.json").read_text())["assumptions"]]
        self.assertEqual(len(ids), len(set(ids)))               # nothing left over from the refused one

    def test_trying_again_never_builds_from_a_refused_spec(self):
        patch, asked = self.forgetful(3)
        with patch:
            self.start()
            self.assertEqual((self.status(), len(asked)), ("blocked", 3))
            self.cli("resume", "r1", "--quiet")
        self.assertEqual((self.status(), len(asked)), ("awaiting_approval", 4))


class Fixing(Runs):
    """PR check findings go back to the builder, and come back confirmed."""

    def setUp(self):
        super().setUp()
        self.build("--check")
        self.repo = Path(self.json("config.json")["repo"])

    def json(self, name):
        return json.loads((self.run / name).read_text(encoding="utf-8"))

    def rev(self):
        return worktree.git(self.repo, "rev-parse", "factory/int-r1")

    def nan(self):
        return next(f["id"] for f in self.json("pr_review.json")["findings"] if "NaN" in f["claim"])

    def test_a_fix_changes_the_code_and_undo_restores_everything(self):
        before, first, review = self.rev(), self.json("state.json"), self.json("pr_review.json")
        self.assertEqual(review["verdict"], "comment")
        self.assertEqual(self.cli("resume", "r1", "--fix", self.nan(), "--quiet"), 0)

        self.assertEqual(self.status(), "done")
        source = worktree.git(self.repo, "show", "factory/int-r1:src/calculator/__init__.py")
        self.assertIn("value != value", source)
        state, after = self.json("state.json"), self.json("pr_review.json")
        self.assertEqual([(f["lens"], f["status"]) for f in state["findings"] if f["verdict"] == "must_fix"],
                         [("pr:correctness", "fixed")])
        # What was left unticked is not raised again, but the review says so.
        self.assertEqual((after["verdict"], after["findings"], len(after["accepted"])), ("approve", [], 2))
        self.assertIn("Left as is by the owner (2)", (self.run / "pr_review_0.md").read_text(encoding="utf-8"))
        self.assertIn("must_fix, fixed, pr:correctness", (self.run / "pull_request.md").read_text(encoding="utf-8"))

        fixed = self.rev()
        self.assertEqual(self.cli("undo-fix", "r1", "--quiet"), 0)
        self.assertEqual((self.rev(), self.json("state.json"), self.json("pr_review.json")), (before, first, review))
        self.assertEqual(worktree.git(self.repo, "rev-parse", f"factory/undone-r1-{fixed[:8]}"), fixed)
        self.assertEqual(self.cli("undo-fix", "r1", "--quiet"), 1)            # only one step back

    def test_a_bad_request_changes_nothing(self):
        kept = {f.name: f.read_bytes() for f in self.run.iterdir() if f.is_file()}
        self.assertEqual(self.cli("resume", "r1", "--fix", "F-99", "--quiet"), 2)
        self.assertEqual(self.cli("resume", "r1", "--fix=", "--quiet"), 2)
        self.assertEqual(kept, {f.name: f.read_bytes() for f in self.run.iterdir() if f.is_file()})

    def test_fixes_go_to_the_pull_request_that_is_open(self):
        pr = {"url": "https://github.com/me/calc/pull/4", "number": 4, "account": "me", "slug": "me/calc"}
        (self.run / "published.json").write_text(json.dumps(pr))
        cfg = self.json("config.json")
        with mock.patch.object(forge, "GitHubForge") as gh:
            live = gh.return_value.pull_request.return_value
            live.state = "MERGED"
            self.assertEqual(self.cli("resume", "r1", "--fix", self.nan(), "--quiet"), 2)
            self.assertFalse((self.run / fixes.PENDING).exists())
            live.state = "OPEN"
            self.cli("resume", "r1", "--fix", self.nan(), "--quiet")
            gh.return_value.catch_up.assert_called_with(self.repo, "factory/int-r1")
            self.assertTrue((self.run / fixes.PENDING).exists())
            gh.return_value.push.assert_not_called()             # nothing is sent until the owner says so

            (self.run / "config.json").write_text(json.dumps({**cfg, "mock": False}))
            self.assertEqual(self.cli("publish", "r1", "--quiet"), 0)
            gh.return_value.push.assert_called_once_with(self.repo, "factory/int-r1")
            gh.return_value.update_pr.assert_called_once()
            gh.return_value.open_pr.assert_not_called()
            gh.return_value.create_repo.assert_not_called()
        self.assertFalse((self.run / fixes.PENDING).exists())
        self.assertFalse((self.run / fixes.SNAPSHOT).exists())    # it is on GitHub: no quiet way back


class Accepting(unittest.TestCase):
    def finding(self, **kw):
        base = dict(id="F-1", lens="x", location="a.py:9", claim="c", failure_scenario="s",
                    severity="important", confidence="certain")
        return prcheck.Finding(**{**base, **kw})

    def test_only_the_same_thing_is_silenced_and_never_a_blocker(self):
        left = [{"location": "a.py:3", "claim": "c", "failure_scenario": "other words", "severity": "important"}]
        self.assertTrue(fixes.was_accepted(self.finding(), left))                   # the line moved
        self.assertFalse(fixes.was_accepted(self.finding(location="b.py:3"), left))
        self.assertFalse(fixes.was_accepted(self.finding(severity="blocker"), left))
        # Accepting one new dependency does not accept the next one.
        self.assertFalse(fixes.was_accepted(self.finding(source="scan"), left))

    def test_a_question_with_gates_closed_is_not_a_finished_run(self):
        gate = lambda ok: {"status": "needs_human", "gates": [{"gate": "G3-review", "pass": ok, "detail": ""}]}
        self.assertTrue(cli._mergeable(gate(True)))
        self.assertFalse(cli._mergeable(gate(False)))


class Commit(unittest.TestCase):
    def test_a_rewrite_with_the_same_content_is_not_a_change(self):
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            repo = Path(tmp)
            worktree.git(repo, "init", "-q")
            for k, v in (("user.name", "t"), ("user.email", "t@t"), ("core.autocrlf", "true")):
                worktree.git(repo, "config", k, v)
            (repo / "a.txt").write_bytes(b"one\ntwo\n")
            self.assertTrue(worktree.commit_all(repo, "first"))
            (repo / "a.txt").write_bytes(b"one\r\ntwo\r\n")
            self.assertFalse(worktree.commit_all(repo, "nothing new"))


class Refresh(unittest.TestCase):
    """Never build on a stale copy; never discard work to avoid one."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        t = Path(self.tmp.name)
        self.up, self.local = t / "up", t / "local"
        self.up.mkdir()
        self.git(self.up, "init", "-q", "-b", "main")
        self.commit(self.up, "a")
        self.git(t, "clone", "-q", str(self.up), str(self.local))
        self.fg = object.__new__(forge.GitHubForge)
        self.fg.ledger, self.fg.account = None, ""

    def tearDown(self):
        self.tmp.cleanup()

    def git(self, d, *a):
        return subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", *a], cwd=d,
                              capture_output=True, text=True, check=True).stdout.strip()

    def commit(self, d, name):
        (d / name).write_text(name)
        self.git(d, "add", "-A")
        self.git(d, "commit", "-q", "-m", name)

    def test_moves_to_the_latest_remote_commit(self):
        self.commit(self.up, "b")
        self.fg.clone("x/y", self.local)
        self.fg.refresh(self.local, "main")
        self.assertTrue((self.local / "b").exists())

    def test_refuses_to_drop_local_commits_or_edits(self):
        self.commit(self.local, "mine")
        with self.assertRaisesRegex(forge.ForgeError, "not on GitHub"):
            self.fg.refresh(self.local, "main")
        (self.local / "a").write_text("edited")
        with self.assertRaisesRegex(forge.ForgeError, "uncommitted"):
            self.fg.refresh(self.local, "main")


    def test_commits_someone_pushed_to_our_branch_are_kept(self):
        self.git(self.up, "checkout", "-q", "-b", "work")
        self.commit(self.up, "ours")
        self.git(self.local, "fetch", "-q")
        self.git(self.local, "branch", "work", "origin/work")
        self.commit(self.up, "theirs")
        self.fg.catch_up(self.local, "work")
        self.assertEqual(self.git(self.local, "rev-parse", "work"), self.git(self.up, "rev-parse", "work"))
        self.commit(self.local, "mine")
        self.fg.catch_up(self.local, "work")                       # ahead of GitHub is fine
        self.commit(self.up, "more")
        with self.assertRaisesRegex(forge.ForgeError, "different commits"):
            self.fg.catch_up(self.local, "work")


if __name__ == "__main__":
    unittest.main()
