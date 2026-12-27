"""The Claude Code backend and the Android stack - the parts a model cannot vouch for."""
import json
import os
import shlex
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from minifactory import checks, gates, knowledge, llm, schemas   # noqa: E402
from minifactory.tools import Workspace                          # noqa: E402


class TestClaudeCodeProvider(unittest.TestCase):
    def provider(self):
        with mock.patch.object(llm.ClaudeCodeProvider, "_find", return_value="claude"):
            return llm.ClaudeCodeProvider()

    def reply(self, **kw):
        body = {"is_error": False, "total_cost_usd": 0.01, "usage": {"output_tokens": 5},
                "structured_output": {"note": "n", "actions": [
                    {"tool": "read_file", "input": {"path": "a", "start": 1, "limit": 5}},
                    {"tool": "run_tests", "input": {"reason": "r"}}]}}
        body.update(kw)
        return SimpleNamespace(stdout=json.dumps(body), stderr="")

    def call(self, p):
        return p.call(model="m", system="s", user=[{"role": "user", "content": "hi ₹"}],
                      tools=schemas.CODER_TOOLS, effort="medium", who="coder:t")

    def test_model_gets_no_tools_of_its_own(self):
        with mock.patch.object(llm.subprocess, "run", return_value=self.reply()) as run:
            self.call(self.provider())
        cmd = run.call_args[0][0]
        self.assertEqual(cmd[cmd.index("--tools") + 1], "")
        for flag in ("--restricted", "--strict-mcp-config"):
            self.assertIn(flag, cmd)

    def test_actions_become_ordered_uniquely_identified_calls(self):
        with mock.patch.object(llm.subprocess, "run", return_value=self.reply()):
            resp = self.call(self.provider())
        self.assertEqual([b.name for b in resp.content], ["read_file", "run_tests"])
        self.assertEqual(len({b.id for b in resp.content}), 2)
        self.assertEqual(resp.usage.usd, 0.01)

    def test_an_app_that_is_updating_itself_is_waited_for(self):
        gone = FileNotFoundError(2, "The system cannot find the file specified")
        with mock.patch.object(llm.subprocess, "run", side_effect=[gone, gone, self.reply()]), \
                mock.patch.object(llm.time, "sleep") as sleep:
            self.assertEqual(len(self.call(self.provider()).content), 2)
        self.assertEqual(sleep.call_count, 2)
        with mock.patch.object(llm.subprocess, "run", side_effect=gone), mock.patch.object(llm.time, "sleep"):
            with self.assertRaisesRegex(llm.LLMError, "could not be started"):   # a stopped run, not a crash
                self.call(self.provider())

    def test_persistent_failure_is_an_llm_error_not_an_empty_answer(self):
        bad = self.reply(is_error=True, result="limit reached")
        with mock.patch.object(llm.subprocess, "run", return_value=bad), \
                mock.patch.object(llm.time, "sleep"):
            with self.assertRaisesRegex(llm.LLMError, "limit reached"):
                self.call(self.provider())


class TestBackendChoice(unittest.TestCase):
    def test_an_api_key_in_the_environment_does_not_switch_backend(self):
        env = {"ANTHROPIC_API_KEY": "x", "MINIFACTORY_BACKEND": ""}
        with mock.patch.dict(os.environ, env), \
                mock.patch.object(llm.ClaudeCodeProvider, "_find", return_value="claude"):
            self.assertIsInstance(llm.make_provider(False).provider, llm.ClaudeCodeProvider)


class TestRedFirst(unittest.TestCase):
    def test_a_build_error_is_not_a_red_test(self):
        st = SimpleNamespace(red_proof={"ran": True, "failed": True, "detail": "x",
                                        "compile_error": True})
        self.assertFalse(gates.gate_red_first(st)[0])


class TestMustFixCanBeClosed(unittest.TestCase):
    """Without this path the first real must_fix deadlocks every run."""

    def verify(self, verdicts):
        from minifactory import review
        from minifactory.config import Budget
        from minifactory.state import RunState
        st = RunState(run_id="r", intent="i")
        st.record_finding("edge", "a.py:1", "boom", "must_fix", "a long enough scenario")
        fid = st.findings[0].id
        call = SimpleNamespace(type="tool_use", id="1", name="report_verdicts",
                               input={"verdicts": [{**v, "id": fid} for v in verdicts]})
        prov = SimpleNamespace(call=lambda **k: SimpleNamespace(content=[call], usage=None))
        led = SimpleNamespace(charge=lambda *a: 0, event=lambda *a, **k: None)
        review.verify_fixes(state=st, repo=Path("."), provider=prov, ledger=led, budget=Budget())
        return st.open_must_fix()

    def test_evidence_closes_it(self):
        self.assertEqual(self.verify([{"resolved": True, "evidence": "a.py:1 now rejects None"}]), [])

    def test_silence_and_bare_assertion_do_not(self):
        self.assertEqual(len(self.verify([])), 1)
        self.assertEqual(len(self.verify([{"resolved": True, "evidence": "fixed"}])), 1)
        self.assertEqual(len(self.verify([{"resolved": False, "evidence": "still there at a.py:1"}])), 1)


class TestAndroidStack(unittest.TestCase):
    def test_verifier_path_resolves(self):
        cmd = shlex.split(knowledge.stacks()["android"].meta["test_cmd"])
        self.assertTrue(Path(cmd[1]).is_file(), cmd)

    def test_only_gradle_dependency_lines_are_dependencies(self):
        d = ("diff --git a/app/build.gradle b/app/build.gradle\n--- /dev/null\n"
             "+++ b/app/build.gradle\n@@ -0,0 +1,3 @@\n+    minSdk 26\n"
             "+    testImplementation 'junit:junit:4.13.2'\n+    versionName '1.0'\n")
        deps = [s for s in checks.scan(d) if s.kind == "dependency_added"]
        self.assertEqual(len(deps), 1, deps)


class TestPartialProgress(unittest.TestCase):
    """One task of several is judged by the suite without having to finish it."""

    def ws(self, printed, before):
        with tempfile.TemporaryDirectory() as t:
            w = Workspace(Path(t), False, [sys.executable, "-c", f"print({printed!r}); exit(1)"])
            w.baseline_failing = set(before)
            w.run_tests()
            return w

    def test_fewer_failures_is_progress(self):
        self.assertTrue(self.ws("FAILED-TEST b", ["a", "b"]).made_progress())

    def test_a_new_failure_is_not(self):
        self.assertFalse(self.ws("FAILED-TEST c", ["a", "b"]).made_progress())

    def test_the_same_failures_are_not(self):
        self.assertFalse(self.ws("FAILED-TEST a\nFAILED-TEST b", ["a", "b"]).made_progress())

    def test_a_build_error_is_not(self):
        self.assertFalse(self.ws("COMPILE ERROR", ["a"]).made_progress())
        self.assertFalse(self.ws("COMPILE ERROR\nFAILED-TEST a", ["a", "b"]).made_progress())


class TestUnicodeOutput(unittest.TestCase):
    def test_rupee_sign_survives_the_test_runner(self):
        with tempfile.TemporaryDirectory() as t:
            ok, out = Workspace(Path(t), False, [sys.executable, "-c", "print('\\u20b9250')"]).run_tests()
        self.assertTrue(ok)
        self.assertIn("₹250", out)


if __name__ == "__main__":
    unittest.main()
