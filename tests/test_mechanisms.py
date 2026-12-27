"""Tests for the mechanisms that are supposed to be un-talk-past-able.

Every one of these corresponds to a failure mode that costs real money when it
is only enforced by a prompt.
"""
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from minifactory import gates, knowledge          # noqa: E402
from minifactory.config import GatePolicy          # noqa: E402
from minifactory.state import RunState             # noqa: E402
from minifactory.tools import ToolError, Workspace, could_not_load, failing_tests  # noqa: E402


class TestFrozenAcceptanceSuite(unittest.TestCase):
    """An implementer must not be able to edit the tests that judge it."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        (self.root / "tests").mkdir()
        (self.root / "tests" / "t.py").write_text("assert 1 == 2\n", encoding="utf-8")
        (self.root / "impl.py").write_text("x = 1\n", encoding="utf-8")

    def tearDown(self):
        self.tmp.cleanup()

    def test_coder_cannot_overwrite_a_frozen_file(self):
        ws = Workspace(self.root, writable=True, frozen=["tests/t.py"])
        with self.assertRaises(ToolError) as ctx:
            ws.write_file("tests/t.py", "assert True\n")
        self.assertIn("FROZEN", str(ctx.exception))
        self.assertEqual((self.root / "tests" / "t.py").read_text(), "assert 1 == 2\n")

    def test_coder_cannot_edit_a_frozen_file(self):
        ws = Workspace(self.root, writable=True, frozen=["tests/t.py"])
        with self.assertRaises(ToolError):
            ws.edit_file("tests/t.py", "1 == 2", "1 == 1")

    def test_the_test_author_can_write_it(self):
        ws = Workspace(self.root, writable=True, frozen=[])
        self.assertIn("wrote", ws.write_file("tests/t.py", "assert True\n"))

    def test_unfrozen_files_are_still_writable(self):
        ws = Workspace(self.root, writable=True, frozen=["tests/t.py"])
        self.assertIn("wrote", ws.write_file("impl.py", "x = 2\n"))

    def test_explorer_cannot_write_anything(self):
        ws = Workspace(self.root, writable=False)
        with self.assertRaises(ToolError):
            ws.write_file("impl.py", "x = 3\n")

    def test_paths_cannot_escape_the_workspace(self):
        ws = Workspace(self.root, writable=True)
        with self.assertRaises(ToolError):
            ws.write_file("../escaped.py", "nope\n")


class TestAgentComputerInterface(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.ws = Workspace(self.root, writable=True)

    def tearDown(self):
        self.tmp.cleanup()

    def test_a_syntax_error_comes_back_in_the_tool_result(self):
        out = self.ws.write_file("broken.py", "def f(:\n    pass\n")
        self.assertIn("SYNTAX ERROR", out)

    def test_valid_python_lints_clean(self):
        self.assertIn("lint: OK", self.ws.write_file("fine.py", "def f():\n    return 1\n"))

    def test_an_ambiguous_edit_is_refused_rather_than_guessed(self):
        self.ws.write_file("dup.py", "x = 1\nx = 1\n")
        with self.assertRaises(ToolError) as ctx:
            self.ws.edit_file("dup.py", "x = 1", "x = 2")
        self.assertIn("exactly one", str(ctx.exception))
        self.assertEqual((self.root / "dup.py").read_text(), "x = 1\nx = 1\n")


class TestCoverageGate(unittest.TestCase):
    """G0: anything the user stated must be covered by an acceptance criterion."""

    def _state(self):
        s = RunState(run_id="t", intent="a calculator with history")
        s.public_surface = ["add(a, b)"]
        return s

    def test_a_bare_request_passes_with_nothing_to_cover(self):
        ok, detail = gates.gate_coverage(self._state())
        self.assertTrue(ok)
        self.assertIn("no specifics", detail)

    def test_a_covered_requirement_passes(self):
        s = self._state()
        r = s.add_requirement("with history", "records operations")
        r.covered_by.append("AC-6")
        ok, _ = gates.gate_coverage(s)
        self.assertTrue(ok)

    def test_an_uncovered_requirement_blocks_the_run(self):
        s = self._state()
        s.add_requirement("with history", "records operations")
        ok, detail = gates.gate_coverage(s)
        self.assertFalse(ok)
        self.assertIn("REQ-1", detail)


class TestRedFirstGate(unittest.TestCase):
    """G2a: a suite that passes against stubs asserts nothing."""

    def test_not_running_the_proof_is_a_failure(self):
        ok, _ = gates.gate_red_first(RunState(run_id="t", intent="i"))
        self.assertFalse(ok)

    def test_a_suite_that_passes_against_stubs_is_rejected(self):
        s = RunState(run_id="t", intent="i")
        s.red_proof = {"ran": True, "failed": False, "detail": "OK"}
        ok, detail = gates.gate_red_first(s)
        self.assertFalse(ok)
        self.assertIn("proves nothing", detail)

    def test_a_suite_that_fails_against_stubs_is_accepted(self):
        s = RunState(run_id="t", intent="i")
        s.red_proof = self.proof(new_failures=["test_a (t.T.test_a)"])
        self.assertTrue(gates.gate_red_first(s)[0])

    @staticmethod
    def proof(**kw):
        return {"ran": True, "failed": True, "detail": "d", "compile_error": False,
                "finished": True, "new_failures": [], "was_green": False, **kw}

    def refused(self, mode="greenfield", **kw):
        s = RunState(run_id="t", intent="i", mode=mode)
        s.red_proof = self.proof(**kw)
        ok, detail = gates.gate_red_first(s)
        self.assertFalse(ok, detail)
        return detail

    def test_a_command_that_was_red_already_proves_nothing(self):
        """No tests found, or only old failures: both look like this."""
        self.assertIn("NO TESTS RAN", self.refused(detail="NO TESTS RAN"))
        self.refused(mode="brownfield")

    def test_a_command_that_hung_or_never_started_proves_nothing(self):
        self.assertIn("timed out", self.refused(finished=False, was_green=True,
                                                detail="tests timed out after 240s"))

    def test_an_unreadable_runner_counts_when_the_suite_turned_it_red(self):
        s = RunState(run_id="t", intent="i")
        s.red_proof = self.proof(was_green=True)
        self.assertTrue(gates.gate_red_first(s)[0])

    def test_a_suite_that_cannot_load_is_broken_only_where_stubs_exist(self):
        broken = ["acceptance.test_a (unittest.loader._FailedTest.acceptance.test_a)"]
        self.assertIn("could not be loaded", self.refused(new_failures=broken))
        s = RunState(run_id="t", intent="i", mode="brownfield")
        s.red_proof = self.proof(new_failures=broken)
        self.assertTrue(gates.gate_red_first(s)[0])

    def test_a_proof_from_an_earlier_version_says_so(self):
        s = RunState(run_id="t", intent="i")
        s.red_proof = {"ran": True, "failed": True, "detail": "FAILED (errors=5)"}
        ok, detail = gates.gate_red_first(s)
        self.assertTrue(ok)
        self.assertIn("earlier version", detail)


class TestReadingTestRunners(unittest.TestCase):
    """Copied from the real programs. A name must be the same on every run."""

    def test_node(self):
        out = ("\u25b6 group\n  \u2716 adds things (1.7648ms)\n  \u2714 fine (0.2796ms)\n"
               "\u2716 group (3.4171ms)\n\u2716 tests\\b.test.js (56.7147ms)\n\u2139 fail 2\n"
               "\n\u2716 failing tests:\n\n\u2716 adds things (1.7648ms)\n")
        names = failing_tests(out)
        self.assertEqual(names, {"adds things", "group", "tests\\b.test.js"})
        self.assertEqual({n for n in names if could_not_load(n)}, {"tests\\b.test.js"})

    def test_pytest(self):
        out = ("FAILED tests/test_p.py::test_x - AssertionError: a - b\n"
               "FAILED tests/test_p.py::T::test_y[a b]\nERROR tests/test_q.py\n1 error in 0.27s\n")
        names = failing_tests(out)
        self.assertEqual(names, {"tests/test_p.py::test_x", "tests/test_p.py::T::test_y[a b]",
                                 "tests/test_q.py"})
        self.assertEqual({n for n in names if could_not_load(n)}, {"tests/test_q.py"})

    def test_unittest(self):
        out = ("ERROR: acceptance.test_a (unittest.loader._FailedTest.acceptance.test_a)\n"
               "FAIL: test_b (test_a.T.test_b)\n")
        self.assertEqual([could_not_load(n) for n in sorted(failing_tests(out))], [True, False])

    def test_a_run_that_did_not_finish_forgets_the_one_before(self):
        with tempfile.TemporaryDirectory() as t:
            ws = Workspace(Path(t), False, [sys.executable, "-c", "print('FAIL: a'); exit(1)"])
            ws.run_tests()
            self.assertEqual((ws.last_finished, ws.last_failing), (True, {"a"}))
            ws.test_cmd = [sys.executable, "-c", "import time; time.sleep(30)"]
            ws.run_tests(timeout=1)
            self.assertEqual((ws.last_finished, ws.last_failing), (False, set()))
            ws.test_cmd = ["no-such-program-here"]
            ws.run_tests()
            self.assertFalse(ws.last_finished)


class TestSpecGate(unittest.TestCase):
    def _state(self, acs, surface=("add(a, b)",)):
        s = RunState(run_id="t", intent="i")
        s.acs = acs
        s.public_surface = list(surface)
        return s

    def test_no_criteria_is_rejected(self):
        self.assertFalse(gates.gate_spec(self._state([]))[0])

    def test_criteria_not_in_ears_form_are_rejected(self):
        s = self._state([{"id": "AC-1", "text": "the code is clean", "provenance": "assumed"}])
        ok, detail = gates.gate_spec(s)
        self.assertFalse(ok)
        self.assertIn("AC-1", detail)

    def test_a_spec_with_no_public_surface_is_rejected(self):
        s = self._state([{"id": "AC-1", "text": "WHEN x, THEN it shall y.",
                          "provenance": "assumed"}], surface=())
        self.assertFalse(gates.gate_spec(s)[0])

    def test_a_good_spec_reports_its_provenance_mix(self):
        s = self._state([
            {"id": "AC-1", "text": "WHEN x, THEN it shall y.", "provenance": "assumed"},
            {"id": "AC-2", "text": "WHEN p, THEN it shall q.", "provenance": "stated"},
        ])
        ok, detail = gates.gate_spec(s)
        self.assertTrue(ok)
        self.assertIn("1 assumed", detail)
        self.assertIn("1 stated", detail)


class TestTriageDeduplication(unittest.TestCase):
    """Four lenses reporting the same defect must produce one row, or review
    loops never terminate."""

    def test_the_same_finding_from_two_lenses_is_recorded_once(self):
        s = RunState(run_id="t", intent="i")
        a = s.record_finding("edge_cases", "f.py:1", "off by one", "must_fix", "n+1")
        b = s.record_finding("spec_coverage", "f.py:1", "Off By One", "must_fix", "n+1")
        self.assertIs(a, b)
        self.assertEqual(len(s.findings), 1)

    def test_distinct_findings_are_kept_apart(self):
        s = RunState(run_id="t", intent="i")
        s.record_finding("edge_cases", "f.py:1", "off by one", "must_fix", "n+1")
        s.record_finding("edge_cases", "f.py:9", "null deref", "must_fix", "none")
        self.assertEqual(len(s.findings), 2)


class TestKnowledgeBase(unittest.TestCase):
    def test_every_archetype_parses_and_declares_a_default_stack(self):
        arch = knowledge.archetypes()
        self.assertIn("calculator", arch)
        self.assertIn("library", arch, "the generic fallback must exist")
        for name, doc in arch.items():
            self.assertTrue(doc.meta.get("summary"), f"{name} has no summary")
            self.assertIn(doc.meta.get("stack_default"), knowledge.stacks(),
                          f"{name} defaults to an unknown stack")
            self.assertGreater(len(doc.body), 200, f"{name} carries no guidance")

    def test_every_stack_declares_a_runnable_test_command(self):
        for name, doc in knowledge.stacks().items():
            for key in ("test_cmd", "acceptance_file", "source_dir"):
                self.assertIn(key, doc.meta, f"{name} is missing {key}")

    def test_the_fallback_archetype_has_no_triggers(self):
        self.assertEqual(knowledge.archetypes()["library"].triggers, [],
                         "the fallback must never win on keywords")


class TestGatePolicyWiring(unittest.TestCase):
    def test_all_five_gates_are_evaluated_by_default(self):
        s = RunState(run_id="t", intent="i")
        names = [g for g, _, _ in gates.evaluate(s, GatePolicy())]
        self.assertEqual(names, ["G0-coverage", "G1-spec", "G2a-redfirst",
                                 "G2-verify", "G3-review"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
