"""Any AI can do the work, and none of them gets to do more than name the next action."""
import argparse
import json
import os
import subprocess
import sys
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from minifactory import ais, backends, cli, llm, schemas, worktree   # noqa: E402
from minifactory.config import Budget                                # noqa: E402
from minifactory.ledger import BudgetReached, Ledger, Metered        # noqa: E402
from minifactory.tools import Workspace                              # noqa: E402

GOOD = json.dumps({"note": "n", "actions": [{"tool": "run_tests", "input": {"reason": "r"}}]})
ASK = dict(system="RULES", user=[{"role": "user", "content": "do it ₹"}], tools=schemas.CODER_TOOLS,
           effort="medium", who="coder:t")


class Choosing(unittest.TestCase):
    def test_every_ai_can_be_chosen_and_limited(self):
        for ai in ais.AIS.values():
            c = ais.choose(ai.id, strong="" if ai.strong else "some-model", url="https://x.example/v1", env={})
            b = Budget()
            ais.set_limits(b, c)
            self.assertTrue(c.strong and c.fast, ai.id)
            self.assertTrue(b.max_usd or b.max_calls, f"nothing can stop {ai.id}")

    def test_the_defaults_have_prices_wherever_dollars_are_promised(self):
        for ai in ais.AIS.values():
            if ai.counts != "calls":
                self.assertTrue(ais.choose(ai.id, env={}).in_dollars, ai.id)

    def test_an_unknown_price_means_a_limit_on_calls(self):
        b = Budget(max_usd=5)
        ais.set_limits(b, ais.choose("openai", strong="gpt-next", env={}), max_usd=5)
        self.assertEqual((b.max_usd, b.max_calls), (0, ais.DEFAULT_CALLS))
        ais.set_limits(b, ais.choose("claude"), max_usd=7)            # and back again
        self.assertEqual((b.max_usd, b.max_calls), (7, 0))

    def test_model_names_cannot_smuggle_anything_onto_a_command_line(self):
        for bad in ("--yolo", "a b", "a&calc", "a%PATH%", 'a"b', "a|b", "a\nb", "x" * 200):
            with self.assertRaises(ais.ChoiceError, msg=bad):
                ais.choose("codex", strong=bad)
        ais.choose("openrouter", strong="~z-ai/glm-latest", fast="qwen/qwen3:free")

    def test_a_key_only_travels_encrypted_or_stays_here(self):
        for bad in ("http://ai.example/v1", "https://u:p@ai.example", "ftp://x", "file:///etc", "ai.example",
                    "https://ai.example/v1?key=1", "http://localhost.evil.example/v1", "https://x:notaport/"):
            with self.assertRaises(ais.ChoiceError, msg=bad):
                ais.address(bad)
        self.assertEqual(ais.address("http://localhost:1234/v1/"), "http://localhost:1234/v1")
        self.assertEqual(ais.address("https://ai.example/v1/chat/completions"), "https://ai.example/v1")

    def test_a_key_lying_around_changes_nothing(self):
        env = {a.key: "k" for a in ais.AIS.values() if a.key}
        with mock.patch.object(ais, "find", side_effect=lambda exe: exe == "codex" and "codex"):
            self.assertEqual(ais.default(env), "codex")
        with mock.patch.object(ais, "find", return_value=""):
            self.assertEqual(ais.default(env), "claude")
        self.assertEqual(ais.default({"MINIFACTORY_BACKEND": "api"}), "anthropic")

    def test_a_run_from_before_there_was_a_choice_used_claude(self):
        with mock.patch.dict(os.environ, {"MINIFACTORY_AI": "codex"}):
            self.assertEqual(ais.from_config({}).id, "claude")

    def test_resume_keeps_the_ai_and_can_change_it(self):
        saved = {"ai": ais.choose("codex", fast="gpt-6-luna").to_json()}
        ask = lambda **k: argparse.Namespace(**{"ai": "", "model": "", "fast_model": "", "ai_url": "", **k})
        self.assertEqual(cli._choose(ask(), saved).to_json(), saved["ai"])
        self.assertEqual(cli._choose(ask(model="gpt-6.3-astra"), saved).fast, "gpt-6-luna")
        self.assertEqual(cli._choose(ask(ai="claude"), saved).strong, "claude-opus-5-6")

    def test_vs_codes_stand_in_for_copilot_does_not_count(self):
        with tempfile.TemporaryDirectory() as tmp:
            shim, real = Path(tmp, "copilot-shim"), Path(tmp, "bin")
            for d in (shim, real):
                d.mkdir()
                for name in ("copilot", "copilot.cmd"):
                    Path(d, name).write_text("")
                    Path(d, name).chmod(0o755)
            with mock.patch.dict(os.environ, {"PATH": str(shim)}):
                self.assertEqual(ais.find("copilot"), "")
            with mock.patch.dict(os.environ, {"PATH": f"{shim}{os.pathsep}{real}"}):
                self.assertEqual(Path(ais.find("copilot")).parent, real)

    def test_status_never_contains_a_key(self):
        env = {a.key: "sk-very-secret" for a in ais.AIS.values() if a.key}
        with mock.patch.object(ais, "find", return_value=""):
            rows = [ais.describe(a, env) for a in ais.AIS.values()]
        self.assertNotIn("sk-very-secret", json.dumps(rows))
        self.assertTrue(next(r for r in rows if r["id"] == "openai")["has_key"])


class Credit(unittest.TestCase):
    def test_work_is_credited_to_the_ai_that_did_it(self):
        self.assertIn("Claude Opus 5.6 <noreply@anthropic.com>", ais.trailer(ais.choose("claude")))
        for id in ("codex", "gemini", "copilot", "openai"):
            c = ais.choose(id, env={})
            for text in (ais.trailer(c), ais.made_with(c)):
                self.assertIn(c.ai.name, text)
                self.assertNotIn("Claude", text)
                self.assertNotIn("@", text)          # a guessed address could be a stranger's

    def test_one_model_for_both_jobs_is_named_once(self):
        c = ais.choose("ollama", "m1", "m1", env={})
        self.assertEqual((ais.trailer(c) + ais.made_with(c)).count("m1"), 2)

    def test_commits_carry_it(self):
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            repo = Path(tmp)
            worktree.ensure_repo(repo, "factory/int")
            (repo / "a").write_text("1")
            with mock.patch.object(worktree, "credit", ais.trailer(ais.choose("codex"))):
                worktree.commit_all(repo, "work")
            self.assertIn("Assisted-by: OpenAI Codex", worktree.git(repo, "log", "-1", "--format=%B"))


class ReadingAnswers(unittest.TestCase):
    def read(self, text):
        return backends.read_actions(text, schemas.CODER_TOOLS)

    def test_json_is_found_in_what_models_wrap_around_it(self):
        for text in (GOOD, f"```json\n{GOOD}\n```", f"Sure! {{ok}} Here:\n{GOOD}\nDone.",
                     f'<think>{{"actions": []}} hmm</think>{GOOD}'):
            self.assertEqual(self.read(text)[0]["tool"], "run_tests", text)

    def test_what_cannot_be_carried_out_is_refused_with_a_reason(self):
        act = lambda tool, inp: json.dumps({"note": "", "actions": [{"tool": tool, "input": inp}]})
        for text, why in (
            ("no idea", "no complete JSON"), (GOOD[:-3], "no complete JSON"),
            ('{"note": "", "actions": []}', "at least one"), (act("shell", {}), "must be one of"),
            (act("write_file", {"path": "a"}), "missing content"),
            (act("write_file", {"path": 1, "content": ""}), "type string"),
            (act("run_tests", {"reason": "r", "cmd": "rm"}), "unknown cmd"),
            (act("read_file", {"path": "a", "start": True, "limit": 5}), "type integer"),
        ):
            with self.assertRaisesRegex(backends.BadReply, why, msg=text):
                self.read(text)


class Apps(unittest.TestCase):
    """Codex, Gemini CLI and Copilot, with the program itself replaced."""

    def setUp(self):
        for target, value in (("find", lambda exe: f"/bin/{exe}"),):
            p = mock.patch.object(ais, target, value)
            p.start()
            self.addCleanup(p.stop)
        p = mock.patch.object(backends.time, "sleep")
        p.start()
        self.addCleanup(p.stop)

    def call(self, provider, *outputs, model="some-model"):
        outs = [SimpleNamespace(stdout=o, stderr="", returncode=0) if isinstance(o, str) else o for o in outputs]
        with mock.patch.object(backends.subprocess, "run", side_effect=outs) as run:
            resp = provider.call(model=model, **ASK)
        self.runs = run.call_args_list
        return resp

    @staticmethod
    def codex(*items, usage=True):
        lines = [{"type": "thread.started", "thread_id": "x"}, *({"type": "item.completed", "item": i} for i in items)]
        if usage:
            lines.append({"type": "turn.completed", "usage": {"input_tokens": 1000, "cached_input_tokens": 900,
                                                             "output_tokens": 50}})
        return "\n".join(map(json.dumps, lines))

    def test_codex(self):
        resp = self.call(backends.CodexProvider(), self.codex({"type": "reasoning", "text": "…"},
                                                              {"type": "agent_message", "text": GOOD}))
        self.assertEqual([b.name for b in resp.content], ["run_tests"])
        self.assertEqual((resp.usage.input_tokens, resp.usage.cache_read_input_tokens), (100, 900))
        cmd, kw = self.runs[0][0][0], self.runs[0][1]
        for flag in ("read-only", "--ephemeral", "--ignore-user-config", "features.shell_tool=false", "web_search=disabled"):
            self.assertIn(flag, cmd)
        self.assertEqual(kw["input"], "do it ₹")
        self.assertEqual([p.suffix for p in Path(kw["cwd"]).iterdir() if p.suffix not in (".md", ".json")], [])

    def test_an_answer_that_did_its_own_work_is_thrown_away(self):
        did = self.codex({"type": "command_execution", "command": "cat ~/.ssh/id"}, {"type": "agent_message", "text": GOOD})
        with self.assertRaisesRegex(llm.LLMError, "tool of its own"):
            self.call(backends.CodexProvider(), did, did, did)
        did = json.dumps({"response": GOOD, "stats": {"tools": {"totalCalls": 1}}})
        with self.assertRaisesRegex(llm.LLMError, "tool of its own"):
            self.call(backends.GeminiProvider(), did, did, did)

    def test_a_bad_answer_is_sent_back_with_the_reason_and_both_are_charged(self):
        resp = self.call(backends.CodexProvider(), self.codex({"type": "agent_message", "text": "Sure, on it!"}),
                         self.codex({"type": "agent_message", "text": GOOD}))
        self.assertIn("no complete JSON", self.runs[1][1]["input"])
        self.assertEqual(resp.usage.output_tokens, 100)

    def test_the_apps_own_error_reaches_the_person(self):
        no = '{"type": "turn.failed", "error": {"message": "You have hit your usage limit"}}'
        with self.assertRaisesRegex(llm.LLMError, "usage limit"):
            self.call(backends.CodexProvider(), no, no, no)

    def test_gemini(self):
        out = json.dumps({"response": GOOD, "stats": {"tools": {"totalCalls": 0}, "models": {
            "gemini-x": {"tokens": {"prompt": 800, "cached": 300, "candidates": 40, "thoughts": 10}}}}})
        p = backends.GeminiProvider()
        resp = self.call(p, "Loaded cached credentials.\n" + out)
        self.assertEqual((resp.usage.input_tokens, resp.usage.output_tokens), (500, 50))
        env = self.runs[0][1]["env"]
        self.assertIn("RULES", Path(env["GEMINI_SYSTEM_MD"]).read_text(encoding="utf-8"))
        self.assertEqual(json.loads(Path(p.cwd, ".gemini/settings.json").read_text())["tools"]["core"], ["none"])

    def test_copilot_gets_the_runs_own_account_and_no_other_key(self):
        fake = SimpleNamespace(account="me", _env=lambda: {"GH_TOKEN": "gho_mine"})
        with mock.patch("minifactory.forge.GitHubForge", return_value=fake) as forge, \
                mock.patch.dict(os.environ, {"GH_TOKEN": "gho_work", "OPENAI_API_KEY": "k", "COPILOT_GITHUB_TOKEN": ""}):
            resp = self.call(backends.CopilotProvider("me"), GOOD)
        forge.assert_called_with(account="me")
        env = self.runs[0][1]["env"]
        self.assertEqual(env["COPILOT_GITHUB_TOKEN"], "gho_mine")
        self.assertNotIn("gho_work", env.values())
        self.assertNotIn("OPENAI_API_KEY", env)
        self.assertNotEqual(Path(env["COPILOT_HOME"]), Path.home() / ".copilot")
        self.assertIn("--available-tools=ask_user", self.runs[0][0][0])
        self.assertEqual(resp.usage.usd, 0.0)

    def test_copilot_never_falls_back_to_whichever_account_is_active(self):
        with mock.patch("minifactory.forge.GitHubForge", return_value=SimpleNamespace(account="")), \
                mock.patch.dict(os.environ, {"COPILOT_GITHUB_TOKEN": ""}):
            with self.assertRaisesRegex(llm.LLMError, "which GitHub account"):
                self.call(backends.CopilotProvider())
        self.assertEqual(backends.subprocess.run, subprocess.run)

    def test_a_missing_program_says_how_to_get_it(self):
        with mock.patch.object(ais, "find", return_value=""):
            with self.assertRaisesRegex(llm.LLMError, "npm install -g @openai/codex"):
                llm.make_provider(False, choice=ais.choose("codex"))


class OverHttp(unittest.TestCase):
    def setUp(self):
        test = self
        self.asked, self.answers = [], []

        class Service(BaseHTTPRequestHandler):
            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                test.asked.append((self.path, self.headers, body))
                code, out, *head = test.answers.pop(0)
                self.send_response(code)
                for k, v in (head[0] if head else {}).items():
                    self.send_header(k, v)
                self.end_headers()
                self.wfile.write(out.encode())

            def log_message(self, *a):
                pass

        self.httpd = HTTPServer(("127.0.0.1", 0), Service)
        threading.Thread(target=self.httpd.serve_forever, args=(0.02,), daemon=True).start()
        self.addCleanup(self.httpd.server_close)
        self.addCleanup(self.httpd.shutdown)
        self.url = f"http://127.0.0.1:{self.httpd.server_address[1]}/v1"
        p = mock.patch.object(backends.time, "sleep")
        self.slept = p.start()
        self.addCleanup(p.stop)

    @staticmethod
    def says(text, reason="stop", **usage):
        return 200, json.dumps({"choices": [{"message": {"content": text}, "finish_reason": reason}],
                                "usage": {"prompt_tokens": 100, "completion_tokens": 10, **usage}})

    def call(self, *answers, key="sk-secret-key", **kw):
        self.answers[:] = answers
        self.provider = backends.ChatProvider("Service", self.url, key, **kw)
        return self.provider.call(model="m", **ASK)

    def test_the_request_and_the_answer(self):
        resp = self.call(self.says(GOOD, prompt_tokens_details={"cached_tokens": 60}, cost=0.25))
        path, headers, body = self.asked[0]
        self.assertEqual((path, headers["Authorization"]), ("/v1/chat/completions", "Bearer sk-secret-key"))
        self.assertTrue(body["response_format"]["json_schema"]["strict"])
        self.assertNotIn("tools", body)
        self.assertEqual((resp.usage.usd, resp.usage.input_tokens), (0.25, 40))

    def test_an_option_the_model_lacks_is_dropped_once_and_remembered(self):
        resp = self.call((400, '{"error": {"message": "Unsupported parameter: reasoning_effort"}}'),
                         (400, '{"error": {"message": "response_format json_schema not supported"}}'), self.says(GOOD))
        self.assertEqual(resp.content[0].name, "run_tests")
        self.answers[:] = [self.says(GOOD)]
        self.provider.call(model="m", **ASK)
        self.assertEqual(set(self.asked[-1][2]), {"model", "messages"})
        self.assertEqual(len(self.asked), 4)

    def test_it_waits_when_busy_but_not_when_waiting_is_useless(self):
        self.call((429, "slow down", {"Retry-After": "7"}), (503, "busy"), self.says(GOOD))
        self.assertEqual([c[0][0] for c in self.slept.call_args_list], [7, 5])
        for code, text in ((401, "bad key sk-secret-key"), (404, "no such model"), (429, "insufficient_quota")):
            self.asked.clear()
            with self.assertRaises(llm.LLMError) as e:
                self.call((code, text))
            self.assertEqual(len(self.asked), 1, text)
            self.assertNotIn("sk-secret-key", str(e.exception))

    def test_the_key_does_not_follow_a_redirect(self):
        with self.assertRaisesRegex(llm.LLMError, "307"):
            self.call((307, "", {"Location": self.url + "/elsewhere"}))
        self.assertEqual(len(self.asked), 1)

    def test_a_cut_off_answer_is_not_half_used(self):
        cut = self.says(GOOD, reason="length")
        with self.assertRaisesRegex(llm.LLMError, "cut off"):
            self.call(cut, cut, cut)

    def test_a_free_model_costs_nothing(self):
        self.assertEqual(self.call(self.says(GOOD), key="", free=True).usage.usd, 0.0)
        self.assertNotIn("Authorization", self.asked[0][1])


class Limits(unittest.TestCase):
    def test_a_sleeping_laptop_does_not_use_up_the_time_limit(self):
        import time
        with tempfile.TemporaryDirectory() as tmp:
            ledger = Ledger(Path(tmp), quiet=True)
            later = time.time() + 2 * 86400
            with mock.patch("time.time", return_value=later):
                self.assertLess(ledger.elapsed, 60)

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.ledger = Ledger(Path(self.tmp.name), quiet=True)

    def test_calls_stop_a_run_whose_cost_nobody_knows(self):
        answer = SimpleNamespace(content=[], usage=backends._usage(10_000, 10_000), model="mystery")
        p = Metered(SimpleNamespace(call=lambda **k: answer), self.ledger, Budget(max_usd=0, max_calls=2))
        for _ in range(2):
            self.ledger.charge(p.call(), "x")
        with self.assertRaisesRegex(BudgetReached, "2 of 2"):
            p.call()
        self.assertEqual((self.ledger.usage.usd, self.ledger.usage.text), (0, "2 AI calls"))

    def test_each_call_is_recorded_under_the_model_that_answered(self):
        fake = SimpleNamespace(call=lambda **k: SimpleNamespace(content=[], usage=backends._usage(1_000_000)))
        p = llm.Chosen(fake, ais.choose("openai", env={}))
        self.ledger.charge(p.call(model="fast"), "x")
        event = json.loads(self.ledger.path.read_text())
        self.assertEqual((event["model"], event["usd"]), ("gpt-6.1-terra", 1.0))

    def test_no_cost_is_invented_for_an_ai_without_prices(self):
        fake = SimpleNamespace(call=lambda **k: SimpleNamespace(content=[], usage=backends._usage(1_000_000)))
        p = llm.Chosen(fake, ais.choose("custom", strong="gpt-6.2-sol", url="https://x.example/v1"))
        self.ledger.charge(p.call(model="strong"), "x")
        self.assertEqual(self.ledger.usage.text, "1 AI calls")

    def test_the_projects_own_tests_see_no_keys(self):
        code = "import os; print(sorted(k for k in os.environ if 'KEY' in k or 'TOKEN' in k), 'HOME_OK' in os.environ)"
        with mock.patch.dict(os.environ, {"OPENAI_API_KEY": "k", "GH_TOKEN": "t", "HOME_OK": "1"}):
            _, out = Workspace(Path(self.tmp.name), writable=False, test_cmd=[sys.executable, "-c", code]).run_tests()
        for name in ("OPENAI_API_KEY", "GH_TOKEN"):
            self.assertNotIn(name, out)
        self.assertIn("True", out)


if __name__ == "__main__":
    unittest.main()
