"""The web interface: who may call it, what it will start, and what it reports."""
import http.client
import json
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from datetime import datetime
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from minifactory import ais, cli, locks                      # noqa: E402
from minifactory.ui import server                  # noqa: E402


class FakeGitHub:
    def accounts(self):
        return [{"login": "me", "active": True}, {"login": "other", "active": False}]

    require = server.GitHub.require

    def repos(self, account):
        self.require(account)
        return [{"slug": "me/app", "private": True}, {"slug": "team/lib", "private": False}]


    def issues(self, account, slug):
        return [{"number": 7, "title": "Crash", "body": "b", "author": "x", "labels": []}]

    def pulls(self, account, slug):
        self.require(account)
        return [{"number": 1, "state": "MERGED", "ours": True}, {"number": 2, "state": "CLOSED", "ours": False},
                {"number": 3, "state": "OPEN", "ours": False}]

    live = {}

    def pull_soon(self, account, slug, number):
        return self.live


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.root = Path(self.tmp.name) / "runs"
        self.runs = server.Runs(self.root, FakeGitHub())
        self.addCleanup(self.tmp.cleanup)
        found = mock.patch.object(ais, "find", return_value="claude")   # these tests start no AI
        found.start()
        self.addCleanup(found.stop)

    def ask(self, **kw):
        return {"account": "me", "repo": "me/app", "prompt": "add a dark theme", "max_usd": 5, **kw}

    def finished(self, verdict="approve", **job):
        run = self.runs.create(self.ask(**job))["id"]
        d = self.root / run
        j = self.runs.job(d)
        j["pending"] = None
        self.runs.save(d, j)
        (d / "state.json").write_text("{}")
        (d / "result.json").write_text('{"status": "done"}')
        if verdict:
            (d / "pr_review.json").write_text(json.dumps({"verdict": verdict, "findings": []}))
        return run, d


class Access(Base):
    def setUp(self):
        super().setUp()
        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), None)
        self.port = self.httpd.server_address[1]
        self.httpd.RequestHandlerClass = server.make_handler(self.runs, self.runs.gh, "secret", self.port)
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()
        self.addCleanup(self.httpd.server_close)
        self.addCleanup(self.httpd.shutdown)

    def call(self, method, path, body=None, **headers):
        c = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        c.request(method, path, body, {"Host": f"127.0.0.1:{self.port}", **headers})
        r = c.getresponse()
        out = r.status, r.read().decode(), r.headers
        c.close()
        return out

    def test_only_this_page_may_call_the_api(self):
        ok = {"X-Factory-Token": "secret"}
        self.assertEqual(self.call("GET", "/api/runs", **ok)[0], 200)
        self.assertEqual(self.call("GET", "/api/runs")[0], 403)
        self.assertEqual(self.call("POST", "/api/runs", "{}", **{"X-Factory-Token": "guess"})[0], 403)
        self.assertEqual(self.call("GET", "/", Host="evil.example")[0], 403)      # DNS rebinding
        self.assertEqual(self.call("GET", "/api/runs", Host="evil.example", **ok)[0], 403)
        self.assertEqual(list(self.root.iterdir()), [])

    def test_page_carries_the_token_and_a_strict_policy(self):
        code, body, headers = self.call("GET", "/")
        self.assertEqual(code, 200)
        self.assertIn('content="secret"', body)
        self.assertIn("script-src 'self'", headers["Content-Security-Policy"])
        self.assertIn("frame-ancestors 'none'", headers["Content-Security-Policy"])
        self.assertNotRegex(body, r"<style|\son\w+=|style=")            # the policy would block these
        for name in ("theme.js", "app.js", "style.css"):
            self.assertIn(f'"{name}"', body)
            self.assertEqual(self.call("GET", f"/{name}")[0], 200, name)

    def test_no_way_out_of_the_static_folder_or_runs_folder(self):
        for path in ("/../server.py", "/..%2fserver.py", "/server.py", "/..\\server.py"):
            self.assertEqual(self.call("GET", path)[0], 404, path)
        ok = {"X-Factory-Token": "secret"}
        for run in ("..", "%2e%2e", "a.b", "nope"):
            self.assertEqual(self.call("GET", f"/api/runs/{run}", **ok)[0], 400, run)

    def test_repository_view_shows_open_and_factory_pull_requests(self):
        ok = {"X-Factory-Token": "secret"}
        code, body, _ = self.call("GET", "/api/repo?account=me&repo=me/app", **ok)
        self.assertEqual(code, 200)
        self.assertEqual([p["number"] for p in json.loads(body)["pulls"]], [1, 3])
        self.assertEqual(self.call("GET", "/api/repo?account=stranger&repo=me/app", **ok)[0], 400)
        self.assertEqual(self.call("GET", "/api/repo?account=me&repo=--web", **ok)[0], 400)

    def test_bad_bodies_are_refused(self):
        ok = {"X-Factory-Token": "secret"}
        for body in ("[]", "{", "x" * 100_001, "x" * 700_000):
            self.assertEqual(self.call("POST", "/api/runs", body, **ok)[0], 400)

    def test_a_refusal_waits_for_the_whole_request(self):
        """Answering first and closing resets the connection, and the answer is lost."""
        with socket.create_connection(("127.0.0.1", self.port), timeout=10) as s:
            s.sendall(f"POST /api/runs HTTP/1.1\r\nHost: 127.0.0.1:{self.port}\r\n"
                      "X-Factory-Token: guess\r\nContent-Length: 2\r\n\r\n".encode())
            s.settimeout(0.5)
            with self.assertRaises(TimeoutError):
                s.recv(1)
            s.settimeout(10)
            s.sendall(b"{}")
            self.assertIn(b" 403 ", s.recv(100))


class Starting(Base):
    def refuses(self, part, **kw):
        with self.assertRaises(server.Bad) as e:
            self.runs.create(self.ask(**kw))
        self.assertIn(part, str(e.exception))

    def test_refuses_what_it_should(self):
        self.refuses("not signed in", account="stranger")
        self.refuses("cannot push", repo="me/unknown")
        self.refuses("belong to me", repo="team/new", new_repo=True)
        self.refuses("already exists", new_repo=True)
        self.refuses("trust", repo="team/lib")
        self.refuses("letters", repo="me/../x")
        self.refuses("letters", repo="--public/x")
        self.refuses("Describe", prompt="  ")
        self.refuses("8,000", prompt="x" * 8001)
        self.refuses("between", max_usd="nan")
        self.refuses("between", max_usd=1000)
        self.refuses("stack", stack="cobol")
        self.assertEqual(list(self.root.iterdir()), [])
        self.runs.create(self.ask(repo="team/lib", trusted=True))

    def test_a_prompt_can_never_become_an_option(self):
        run = self.runs.create(self.ask(prompt="--post --public"))["id"]
        argv = self.runs.job(self.root / run)["pending"]
        self.assertEqual(argv[-2:], ["--", "--post --public"])
        self.assertIn("--approve-spec", argv)
        self.assertNotIn("--post", argv[:-1])

    def test_an_issue_travels_with_the_run(self):
        run = self.runs.create(self.ask(issue={"number": 7, "title": "Crash", "body": "x"}))["id"]
        job = self.runs.job(self.root / run)
        self.assertEqual(job["issue"], {"number": 7, "title": "Crash"})
        self.assertIn("--issue 7", " ".join(job["pending"]))
        for bad in ("7", {"number": "7; rm"}, {"number": True}, {"number": 0}):
            self.refuses("not an issue", issue=bad)

    def test_one_run_per_repository_and_two_overall(self):
        started = []

        def start(d, job):
            job["pending"] = None
            self.runs.save(d, job)
            started.append(job["repo"])
            self.runs.procs[d.name] = mock.Mock(poll=lambda: None)

        ids = [self.runs.create(self.ask())["id"], self.runs.create(self.ask())["id"],
               self.runs.create(self.ask(repo="team/lib", trusted=True))["id"],
               self.runs.create(self.ask(repo="me/third", new_repo=True))["id"]]
        with mock.patch.object(self.runs, "start", start):
            self.runs.tick()
            self.runs.tick()
            self.assertEqual(started, ["me/app", "team/lib"])
            self.runs.procs[ids[0]] = mock.Mock(poll=lambda: 0, returncode=0)
            self.runs.tick()
        self.assertEqual(started, ["me/app", "team/lib", "me/app"])

    def test_runs_created_in_the_same_clock_tick_keep_their_order(self):
        with mock.patch.object(server.time, "time", return_value=1000.0), \
                mock.patch.object(server.secrets, "token_hex", side_effect=["ff", "aa", "55", "00"]), \
                mock.patch.object(server, "datetime") as clock:
            clock.now.return_value = datetime(2026, 1, 1)
            ids = [self.runs.create(self.ask(prompt=f"job {i}"))["id"] for i in range(5)]
        created = [self.runs.job(self.root / i)["created"] for i in ids]
        self.assertEqual(created, sorted(set(created)))
        self.assertNotEqual(ids, sorted(ids))           # the folder names alone would get it wrong

    def test_the_run_is_tied_to_its_account(self):
        run = self.runs.create(self.ask())["id"]
        d = self.root / run
        with mock.patch.object(server.subprocess, "Popen") as popen:
            self.runs.start(d, self.runs.job(d))
        self.assertEqual(popen.call_args.kwargs["env"]["MINIFACTORY_GH_ACCOUNT"], "me")
        self.assertIsNone(self.runs.job(d)["pending"])


class Acting(Base):
    def refuses(self, part, run, action, **body):
        with self.assertRaises(server.Bad) as e:
            self.runs.act(run, action, body)
        self.assertIn(part, str(e.exception))

    def test_publish_is_bound_to_what_the_button_said(self):
        run, d = self.finished()
        self.refuses("out of date", run, "publish", account="other", repo="me/app")
        self.refuses("out of date", run, "publish", account="me", repo="me/else")
        self.runs.act(run, "publish", {"account": "me", "repo": "me/app"})
        self.assertEqual(self.runs.job(d)["pending"], ["publish", "--repo=me/app", "--", run])

    def test_publish_needs_a_finished_check(self):
        run, _ = self.finished(verdict=None)
        self.refuses("has not finished", run, "publish", account="me", repo="me/app")
        run, _ = self.finished(verdict="request_changes")
        self.refuses("asked for changes", run, "publish", account="me", repo="me/app")
        self.runs.act(run, "publish", {"account": "me", "repo": "me/app", "override": True})

    def test_demo_is_never_published(self):
        run, _ = self.finished(demo=True)
        self.refuses("Demo", run, "publish", account="demo", repo="demo/calculator")

    def test_fixing_takes_only_what_the_check_found(self):
        run, d = self.finished()
        found = {"id": "F-2", "lens": "security", "severity": "important", "claim": "c"}
        (d / "pr_review.json").write_text(json.dumps({"verdict": "comment", "findings": [found]}))
        (d / "ledger.jsonl").write_text('{"kind": "llm_call", "total_usd": 3}\n')
        for bad in (["F-9"], ["F-2,F-9"], "F-2", None, [["F-2"]]):
            self.refuses("has changed", run, "fix", findings=bad, max_usd=9)
        self.refuses("Tick something", run, "fix", findings=[], note="  ", max_usd=9)
        self.refuses("already spent", run, "fix", findings=["F-2"], max_usd=2)
        self.runs.act(run, "fix", {"findings": ["F-2", "F-2"], "note": "--post", "max_usd": 9})
        argv = self.runs.job(d)["pending"]
        self.assertEqual(argv[-5:], ["--max-usd=9.0", "--fix=F-2", "--note=--post", "--", run])
        self.refuses("not finished", run, "fix", findings=["F-2"], max_usd=9)       # already queued
        self.refuses("Wait", run, "undo")

    def test_a_published_run_can_be_fixed_until_it_is_merged(self):
        run, d = self.finished()
        (d / "published.json").write_text('{"url": "https://github.com/me/app/pull/4", "number": 4}')
        with mock.patch.object(FakeGitHub, "live", {"state": "MERGED"}):
            self.refuses("open or unpublished", run, "fix", findings=[], note="more", max_usd=9)
        self.refuses("no earlier version", run, "undo")
        (d / "update.json").write_text("{}")                  # fixed, not sent yet
        self.assertEqual(self.runs.summary(d)["status"], "ready")
        self.assertNotEqual(self.runs.detail(run)["stages"][-1]["state"], "done")

    def test_an_unsettled_question_is_not_ready_to_publish(self):
        _, d = self.finished()
        (d / "result.json").write_text('{"status": "needs_human", "gates": [{"gate": "G3", "pass": false}]}')
        self.assertEqual(self.runs.summary(d)["status"], "blocked")

    def test_a_check_that_asks_for_changes_is_not_a_failed_step(self):
        run, d = self.finished(verdict="request_changes")
        (d / "console.log").write_text("trace")
        for action, shown in (("fix", ""), ("publish", "trace")):
            self.runs.save(d, {**self.runs.job(d), "last_exit": 1, "last_action": action})
            self.assertEqual(self.runs.detail(run)["error"], shown)

    def test_continue_needs_more_than_was_spent(self):
        run, d = self.finished()
        (d / "result.json").write_text('{"status": "budget_exhausted"}')
        (d / "ledger.jsonl").write_text('{"kind": "llm", "total_usd": 5.2}\n{"kind": "half')
        self.refuses("already spent", run, "resume", max_usd=5)
        self.runs.act(run, "resume", {"max_usd": 8, "note": "--public"})
        self.assertIn("--note=--public", self.runs.job(d)["pending"])

    def test_a_published_run_shows_what_happened_to_its_pull_request(self):
        _, d = self.finished()
        (d / "published.json").write_text('{"url": "https://github.com/me/app/pull/4", "number": 4}')
        for live, status in (({}, "published"), ({"state": "MERGED"}, "merged"), ({"state": "CLOSED"}, "closed"),
                             ({"state": "OPEN", "checks": "failing"}, "pr_failing"),
                             ({"state": "OPEN", "review": "CHANGES_REQUESTED"}, "pr_changes")):
            with mock.patch.object(FakeGitHub, "live", live):
                self.assertEqual(self.runs.summary(d)["status"], status)

    def test_check_results_become_one_word(self):
        self.assertEqual(server.rollup([]), "")
        self.assertEqual(server.rollup([{"status": "COMPLETED", "conclusion": "SUCCESS"}, {"state": "SUCCESS"}]), "passing")
        self.assertEqual(server.rollup([{"status": "IN_PROGRESS", "conclusion": ""}, {"state": "SUCCESS"}]), "running")
        self.assertEqual(server.rollup([{"status": "QUEUED", "conclusion": ""}, {"conclusion": "FAILURE"}]), "failing")

    def test_actions_only_when_they_make_sense(self):
        run, d = self.finished()
        self.refuses("no spec", run, "approve")
        self.refuses("before building", run, "revise", text="more")
        self.refuses("not active", run, "stop")
        self.refuses("Unknown", run, "__class__")
        queued = self.runs.create(self.ask())["id"]
        self.runs.act(queued, "stop", {})
        self.assertEqual(self.runs.summary(self.root / queued)["status"], "cancelled")

    def test_status_follows_the_lock_not_the_file(self):
        run, d = self.finished()
        self.assertEqual(self.runs.summary(d)["status"], "ready")
        with locks.hold(d / "lock"):
            self.assertEqual(self.runs.summary(d)["status"], "running")
            self.runs.act(run, "stop", {})
            self.assertTrue((d / "stop").exists())
        (d / "result.json").unlink()
        self.assertEqual(self.runs.summary(d)["status"], "interrupted")


class ChoosingAnAI(Base):
    def config(self, d, **kw):
        (d / "config.json").write_text(json.dumps({"budget": {"max_usd": 5}, **kw}))

    def refuses(self, part, fn, *a, **k):
        with self.assertRaises(server.Bad) as e:
            fn(*a, **k)
        self.assertIn(part, str(e.exception))

    def test_the_choice_reaches_the_run_and_stays_with_it(self):
        run = self.runs.create(self.ask(ai={"id": "copilot", "fast": "auto"}, max_calls=150))["id"]
        job = self.runs.job(self.root / run)
        for flag in ("--ai=copilot", "--model=gpt-6-astra", "--fast-model=auto", "--max-calls=150"):
            self.assertIn(flag, job["pending"])
        self.assertFalse([a for a in job["pending"] if a.startswith("--max-usd")])
        s = self.runs.summary(self.root / run)
        self.assertEqual((s["ai"]["name"], s["ai"]["in_dollars"], s["max_calls"]), ("GitHub Copilot", False, 150))

    def test_what_cannot_work_is_refused_before_a_run_exists(self):
        make = lambda ai, **k: self.runs.create(self.ask(ai=ai, **k))
        with mock.patch.dict("os.environ", {"OPENAI_API_KEY": ""}):
            self.refuses("needs its key", make, {"id": "openai"})
        self.refuses("no AI called", make, {"id": "skynet"})
        self.refuses("not a model name", make, {"id": "codex", "strong": "--post"})
        self.refuses("https://", make, {"id": "custom", "strong": "m", "url": "http://ai.example"})
        self.refuses("Name the model", make, {"id": "ollama"})
        self.refuses("between 20", make, {"id": "copilot"}, max_calls=1)
        with mock.patch.object(ais, "find", return_value=""):
            self.refuses("not installed", make, {"id": "codex"})
        self.assertEqual(list(self.root.iterdir()), [])

    def test_a_typed_key_goes_to_its_own_run_and_nowhere_else(self):
        key = "sk-typed-into-the-page"
        self.refuses("without spaces", self.runs.ais.set_key, {"id": "openai", "key": "two words"})
        self.refuses("does not use a key", self.runs.ais.set_key, {"id": "claude", "key": key})
        self.assertEqual(self.runs.ais.set_key({"id": "openai", "key": key}), {"ok": True})
        started = {}
        for ai in ("openai", "claude"):
            run = self.runs.create(self.ask(ai={"id": ai}))["id"]
            d = self.root / run
            with mock.patch.dict("os.environ", {"OPENAI_API_KEY": ""}), \
                    mock.patch.object(server.subprocess, "Popen") as popen:
                self.runs.start(d, self.runs.job(d))
            started[ai] = popen.call_args
        self.assertEqual(started["openai"][1]["env"]["OPENAI_API_KEY"], key)
        self.assertNotIn(key, started["claude"][1]["env"].values())
        self.assertNotIn(key, str(started["openai"][0]))                 # nor on the command line
        with mock.patch.object(ais, "_local_models", return_value=None), mock.patch.object(ais, "_run", return_value=(0, "{}")):
            self.assertNotIn(key, json.dumps(self.runs.ais.all()))
        for f in self.root.rglob("*"):
            self.assertNotIn(key, f.read_text(errors="replace") if f.is_file() else "", f)

    def test_a_stopped_run_can_go_on_with_another_ai(self):
        run, d = self.finished(ai={"id": "claude"})
        self.config(d, ai=ais.choose("claude").to_json())
        (d / "result.json").write_text('{"status": "budget_exhausted"}')
        (d / "ledger.jsonl").write_text('{"kind": "llm_call", "total_usd": 5}\n' * 30)
        other = {"id": "copilot"}
        self.refuses("already used", self.runs.act, run, "resume", {"ai": other, "max_calls": 25})
        self.runs.act(run, "resume", {"ai": other, "max_calls": 90})
        self.assertIn("--ai=copilot", self.runs.job(d)["pending"])
        self.assertIn("--max-calls=90", self.runs.job(d)["pending"])
        self.assertEqual(self.runs.summary(d)["ai"]["id"], "copilot")     # before the run has started

    def test_a_forgotten_key_is_reported_at_once(self):
        with mock.patch.dict("os.environ", {"OPENAI_API_KEY": "k"}):
            run, d = self.finished(ai={"id": "openai"})
        (d / "result.json").write_text('{"status": "awaiting_approval"}')
        with mock.patch.dict("os.environ", {"OPENAI_API_KEY": ""}):
            self.refuses("needs its key", self.runs.act, run, "approve", {})
        self.assertIsNone(self.runs.job(d)["pending"])

    def test_older_runs_show_claude(self):
        run, d = self.finished()
        job = self.runs.job(d)
        del job["ai"]
        self.runs.save(d, job)
        self.config(d)
        self.assertEqual(self.runs.summary(d)["ai"]["name"], "Claude Code")

    def test_copilot_is_only_tested_with_a_signed_in_account(self):
        self.refuses("not signed in", self.runs.ais.test, {"id": "copilot", "account": "stranger"}, self.runs.gh)


class Reporting(Base):
    """What the factory floor, the crew panel and the code tab are drawn from."""

    def ledger(self, d, *events):
        (d / "ledger.jsonl").write_text("".join(json.dumps(e) + "\n" for e in events), encoding="utf-8")

    def test_every_cent_lands_on_one_role(self):
        run, d = self.finished()
        roles = ["intake", "spec", "test_author", "explorer", "coder", "lens:security", "verify_fix",
                 "triage", "pr_lens:regressions", "orchestrator", "something_new", ""]
        self.ledger(d, *({"kind": "llm_call", "who": w, "usd": 0.5, "total_usd": 0.5 * (i + 1)}
                         for i, w in enumerate(roles)))
        crew = {c["key"]: c for c in self.runs.detail(run)["crew"]}
        self.assertEqual(sum(c["usd"] for c in crew.values()), self.runs.detail(run)["cost"])
        self.assertEqual((crew["planner"]["calls"], crew["reviewer"]["calls"], crew["checker"]["calls"]), (2, 3, 1))
        self.assertFalse(any(c["working"] for c in crew.values()))     # nobody works on a finished run

    def test_the_floor_shows_who_is_working_and_on_what(self):
        run, d = self.finished()
        (d / "result.json").unlink()
        (d / "state.json").write_text(json.dumps({"spec": "# Spec: Pin notes\n", "acs": [{"id": "AC-1"}]}))
        self.ledger(d, {"kind": "llm_call", "who": "spec", "usd": 1, "total_usd": 1},
                    {"kind": "dispatch", "role": "coder", "title": "Store the flag"},
                    {"kind": "tool", "tool": "edit_file", "target": "a.py"})
        with locks.hold(d / "lock"):
            row, detail = self.runs.list()[0], self.runs.detail(run)
        self.assertEqual((row["title"], row["stage"], row["doing"]), ("Pin notes", "tests", "Edited a.py"))
        self.assertEqual([c["key"] for c in detail["crew"] if c["working"]], ["coder"])
        self.assertEqual(self.runs.list()[0]["doing"], "")

    def test_a_growing_file_is_read_again(self):
        run, d = self.finished()
        self.ledger(d, {"kind": "llm_call", "who": "spec", "usd": 1, "total_usd": 1})
        self.assertEqual(self.runs.detail(run)["cost"], 1)
        self.ledger(d, {"kind": "llm_call", "who": "spec", "usd": 1, "total_usd": 1},
                    {"kind": "llm_call", "who": "spec", "usd": 1, "total_usd": 2})
        self.assertEqual(self.runs.detail(run)["cost"], 2)

    def test_code_changes_come_from_the_run_and_nowhere_else(self):
        run, d = self.finished()
        self.assertEqual(self.runs.diff(run), {"diff": "", "cut": False})
        repo = Path(self.tmp.name) / "clone"
        repo.mkdir()
        git = lambda *a: subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", *a], cwd=repo,
                                        check=True, capture_output=True, text=True).stdout.strip()
        git("init", "-q")
        (repo / "a.txt").write_text("one\n")
        git("add", "."), git("commit", "-qm", "base")
        base = git("rev-parse", "HEAD")
        git("checkout", "-qb", f"factory/int-{run}")
        (repo / "a.txt").write_text("two\n")
        git("commit", "-qam", "change")
        (d / "config.json").write_text(json.dumps({"repo": str(repo)}))
        (d / "state.json").write_text(json.dumps({"baseline_rev": base, "run_id": run}))
        self.assertIn("+two", self.runs.diff(run)["diff"])
        # A revision that is really an option must never reach git.
        (d / "state.json").write_text(json.dumps({"baseline_rev": f"--output={d / 'x'}", "run_id": run}))
        self.assertEqual(self.runs.diff(run)["diff"], "")
        self.assertFalse((d / "x").exists())
        (d / "staged.diff").write_text("x" * (server.MAX_DIFF + 1))
        cut = self.runs.diff(run)
        self.assertEqual((len(cut["diff"]), cut["cut"]), (server.MAX_DIFF, True))
        with self.assertRaises(server.Bad):
            self.runs.diff("../../etc")


class EndToEnd(Base):
    def test_demo_from_prompt_to_result(self):
        run = self.runs.create({"demo": True, "prompt": "make me a calculator", "max_usd": 5})["id"]

        def until(status, limit=240):        # generous: a busy computer is not a fault
            end = time.time() + limit
            while time.time() < end:
                self.runs.tick()
                now = self.runs.summary(self.root / run)["status"]
                if now == status and not self.runs.procs:
                    return
                time.sleep(0.2)
            self.fail(f"still {now}: " + server.read_text(self.root / run / "console.log")[-800:])

        until("awaiting_approval")
        self.assertEqual(self.runs.detail(run)["tasks"], [])
        self.runs.act(run, "approve", {})
        until("ready")
        d = self.runs.detail(run)
        self.assertTrue(d["review"]["verdict"])
        self.assertEqual([s["state"] for s in d["stages"]], ["done"] * 5 + ["waiting"])

        # Continuing really reaches the command line, and drops the old verdict first.
        (self.root / run / "pr_review.json").write_text('{"verdict": "stale", "findings": []}')
        self.runs.act(run, "resume", {"max_usd": 6, "note": "--public"})
        until("ready")
        d = self.runs.detail(run)
        self.assertEqual(d["max_usd"], 6)
        self.assertNotEqual(d["review"]["verdict"], "stale")
        with mock.patch("sys.stderr"):                     # parsed, then refused as a demo
            self.assertEqual(cli.main(["--runs-dir", str(self.root), "publish",
                                       "--repo=me/app", "--new-repo", "--", run]), 1)


if __name__ == "__main__":
    unittest.main()
