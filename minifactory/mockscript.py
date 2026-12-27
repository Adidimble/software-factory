"""A scripted trace that reacts to the request, so `--mock` demonstrates the
thing this factory is actually about: what happens when a request is vague,
and what changes when it is not.

It fakes the MODEL and nothing else. Worktrees are real, the acceptance suite
is really written to disk and really executed, the red-first proof really runs,
the gates really evaluate. Ask for a bare calculator and you get an all-assumed
spec; ask for one "with a history feature" and a REQ appears, an AC covers it,
and the generated code and tests both grow to match.

It generates a calculator from scratch, whatever repository it is pointed at.
The one exception is the bundled example/ library asked for division: that has
its own trace (the end of this file), which changes existing code. For any other
brownfield repo, run without --mock.
"""
from __future__ import annotations

import re
from pathlib import Path

# ---------------------------------------------------------------------------
# What did the request actually ask for?
# ---------------------------------------------------------------------------
FEATURE_PATTERNS = {
    "history": (r"\b(history|past operations|previous calculations|audit|log of)\b",
                "the calculator remembers the operations performed and can return them"),
    "percent": (r"(percent|percentage|%)",
                "the calculator can compute a percentage of a value"),
    "memory": (r"\bmemory\b|\bM\+\b",
               "the calculator can store one value and recall it"),
}
INTERFACE_PATTERNS = {
    "gui": r"\b(gui|graphical|desktop app|window)\b",
    "web": r"\b(web|browser|website|web app|webpage)\b",
    "cli": r"\b(cli|command.?line|terminal)\b",
}


def features(intent: str) -> dict:
    t = intent.lower()
    return {k: bool(re.search(p, t)) for k, (p, _) in FEATURE_PATTERNS.items()}


def stated(intent: str) -> list[dict]:
    """Quote back only what is really there. An empty list is the right answer
    for 'make me a calculator', and the whole pipeline is built for that case."""
    out, t = [], intent.lower()
    for key, (pattern, reading) in FEATURE_PATTERNS.items():
        m = re.search(pattern, t)
        if m:
            out.append({"quote": _phrase(intent, m), "reading": reading})
    for name, pattern in INTERFACE_PATTERNS.items():
        m = re.search(pattern, t)
        if m:
            out.append({"quote": _phrase(intent, m),
                        "reading": f"the interface must be {name}"})
    return out


def _phrase(intent: str, m: re.Match) -> str:
    """A few words of the user's own text around the match - never a paraphrase."""
    words = intent.split()
    lowered = intent.lower()
    idx = len(lowered[:m.start()].split())
    return " ".join(words[max(0, idx - 2): idx + 3])


# ---------------------------------------------------------------------------
# Generated project
# ---------------------------------------------------------------------------
SURFACE_BASE = ["add(a, b)", "subtract(a, b)", "multiply(a, b)", "divide(a, b)"]
SURFACE_EXTRA = {
    "history": ["Calculator()", "Calculator.compute(op, a, b)", "Calculator.history()"],
    "percent": ["percent_of(value, percent)"],
    "memory": ["Calculator.store(value)", "Calculator.recall()"],
}

_STUB = '''"""Calculator - public surface. Stubs only; nothing is implemented yet."""


def add(a, b):
    """Return a + b."""
    raise NotImplementedError


def subtract(a, b):
    """Return a - b."""
    raise NotImplementedError


def multiply(a, b):
    """Return a * b."""
    raise NotImplementedError


def divide(a, b):
    """Return a / b. Raises ValueError when b is zero."""
    raise NotImplementedError
'''

_STUB_PERCENT = '''

def percent_of(value, percent):
    """Return `percent` percent of `value`."""
    raise NotImplementedError
'''

_STUB_HISTORY = '''

class Calculator:
    """Stateful calculator that records what it computed."""

    def __init__(self):
        raise NotImplementedError

    def compute(self, op, a, b):
        """Apply a named operation and record it."""
        raise NotImplementedError

    def history(self):
        """Return the recorded operations, oldest first."""
        raise NotImplementedError
'''

_IMPL = '''"""Calculator - four operations on real numbers, with loud failures."""

_NUMBER = (int, float)


def _check(a, b):
    """Reject non-numeric operands rather than silently concatenating them."""
    for name, value in (("a", a), ("b", b)):
        if isinstance(value, bool) or not isinstance(value, _NUMBER):
            raise TypeError(f"{name} must be a number, got {type(value).__name__}")


def add(a, b):
    """Return a + b."""
    _check(a, b)
    return a + b


def subtract(a, b):
    """Return a - b."""
    _check(a, b)
    return a - b


def multiply(a, b):
    """Return a * b."""
    _check(a, b)
    return a * b


def divide(a, b):
    """Return a / b. Raises ValueError when b is zero."""
    _check(a, b)
    if b == 0:
        raise ValueError("cannot divide by zero")
    return a / b
'''

_IMPL_PERCENT = '''

def percent_of(value, percent):
    """Return `percent` percent of `value`."""
    _check(value, percent)
    return value * percent / 100
'''

_IMPL_HISTORY = '''

_OPS = {"add": add, "subtract": subtract, "multiply": multiply, "divide": divide}


class Calculator:
    """Stateful calculator that records what it computed."""

    def __init__(self):
        self._history = []

    def compute(self, op, a, b):
        """Apply a named operation, record it, and return the result."""
        if op not in _OPS:
            raise ValueError(f"unknown operation: {op}")
        result = _OPS[op](a, b)
        self._history.append((op, a, b, result))
        return result

    def history(self):
        """Return the recorded operations, oldest first, as a copy."""
        return list(self._history)
'''

_TESTS_HEAD = '''"""Acceptance suite. FROZEN - generated from the spec before any code existed.

Each test names the acceptance criterion it proves. No implementer may edit
this file; the factory's tooling refuses the write.
"""
import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "src"))

import calculator  # noqa: E402


class TestArithmetic(unittest.TestCase):
    def test_AC_1_add_returns_the_sum(self):
        """AC-1: WHEN two numbers are added, THEN the result shall be their sum."""
        self.assertEqual(calculator.add(2, 3), 5)
        self.assertAlmostEqual(calculator.add(0.1, 0.2), 0.3)
        self.assertEqual(calculator.add(-4, 1), -3)

    def test_AC_2_subtract_and_multiply(self):
        """AC-2: WHEN two numbers are subtracted or multiplied, THEN likewise."""
        self.assertEqual(calculator.subtract(5, 3), 2)
        self.assertEqual(calculator.multiply(4, 2.5), 10)

    def test_AC_3_divide_by_zero_raises_value_error(self):
        """AC-3: WHEN the divisor is zero, THEN a named error shall be raised."""
        with self.assertRaises(ValueError):
            calculator.divide(1, 0)

    def test_AC_4_division_keeps_the_fractional_part(self):
        """AC-4: WHEN the result is not whole, THEN the fraction shall be kept."""
        self.assertAlmostEqual(calculator.divide(7, 2), 3.5)
        self.assertAlmostEqual(calculator.divide(1, 3), 0.333333333, places=6)

    def test_AC_5_non_numeric_operands_raise_type_error(self):
        """AC-5: WHEN an operand is not numeric, THEN a type error shall be raised."""
        with self.assertRaises(TypeError):
            calculator.add("2", 3)
        with self.assertRaises(TypeError):
            calculator.multiply(None, 3)
'''

_TESTS_PERCENT = '''

class TestPercentage(unittest.TestCase):
    def test_AC_percent_of_a_value(self):
        """Covers the stated percentage requirement."""
        self.assertAlmostEqual(calculator.percent_of(200, 15), 30.0)
        self.assertAlmostEqual(calculator.percent_of(50, 0), 0.0)

    def test_AC_percent_rejects_non_numeric(self):
        with self.assertRaises(TypeError):
            calculator.percent_of("200", 15)
'''

_TESTS_HISTORY = '''

class TestHistory(unittest.TestCase):
    def test_AC_history_records_each_operation_in_order(self):
        """Covers the stated history requirement."""
        c = calculator.Calculator()
        c.compute("add", 2, 3)
        c.compute("divide", 9, 3)
        self.assertEqual([row[0] for row in c.history()], ["add", "divide"])
        self.assertEqual(c.history()[0][3], 5)

    def test_AC_history_starts_empty_and_is_per_instance(self):
        a, b = calculator.Calculator(), calculator.Calculator()
        self.assertEqual(a.history(), [])
        a.compute("add", 1, 1)
        self.assertEqual(b.history(), [], "history leaked between instances")

    def test_AC_history_is_a_copy_not_the_live_list(self):
        c = calculator.Calculator()
        c.compute("add", 1, 1)
        c.history().clear()
        self.assertEqual(len(c.history()), 1, "caller mutated internal state")

    def test_AC_unknown_operation_raises(self):
        c = calculator.Calculator()
        with self.assertRaises(ValueError):
            c.compute("exponentiate", 2, 8)
'''

_TESTS_TAIL = '''

if __name__ == "__main__":
    unittest.main()
'''


def _surface(f: dict) -> list[str]:
    out = list(SURFACE_BASE)
    for key, names in SURFACE_EXTRA.items():
        if f.get(key) and key != "memory":
            out += names
    return out


def _stub_src(f): return _STUB + (_STUB_PERCENT if f["percent"] else "") + (_STUB_HISTORY if f["history"] else "")
def _impl_src(f): return _IMPL + (_IMPL_PERCENT if f["percent"] else "") + (_IMPL_HISTORY if f["history"] else "")
def _tests_src(f):
    return (_TESTS_HEAD + (_TESTS_PERCENT if f["percent"] else "")
            + (_TESTS_HISTORY if f["history"] else "") + _TESTS_TAIL)


# ---------------------------------------------------------------------------
# The scripted turns
# ---------------------------------------------------------------------------
def _intake(ctx):
    reqs = stated(ctx["intent"])
    return [[("intake_result", {
        "archetype": "calculator",
        "archetype_reason": "the request names a calculator; the archetype supplies the "
                            "conventional shape nobody states",
        "stack": "python",
        "stack_reason": "no language was named; python is the archetype default",
        "stated_requirements": reqs,
        "summary": f"{len(reqs)} stated requirement(s); everything else is convention.",
    })]]


def _spec(ctx):
    f = features(ctx["intent"])
    reqs = stated(ctx["intent"])
    acs = [
        {"text": "WHEN two numbers are added, THEN the result shall be their sum.",
         "provenance": "assumed", "covers": []},
        {"text": "WHEN two numbers are subtracted or multiplied, THEN the result shall be "
                 "their difference or product.", "provenance": "assumed", "covers": []},
        {"text": "WHEN the divisor is zero, THEN divide shall raise ValueError rather than "
                 "returning infinity or NaN.", "provenance": "assumed", "covers": []},
        {"text": "WHEN a division result is not a whole number, THEN the fractional part "
                 "shall be preserved.", "provenance": "assumed", "covers": []},
        {"text": "WHEN an operand is not numeric, THEN the operation shall raise TypeError "
                 "rather than coercing it.", "provenance": "assumed", "covers": []},
    ]
    # Anything stated gets its own criterion, carrying the REQ id. This is what
    # the coverage gate checks.
    for i, r in enumerate(reqs, 1):
        rid = f"REQ-{i}"
        if "history" in r["reading"]:
            acs.append({"text": "WHEN operations are performed on a Calculator, THEN history() "
                                "shall return them oldest first, as a copy.",
                        "provenance": "stated", "covers": [rid]})
        elif "percentage" in r["reading"]:
            acs.append({"text": "WHEN percent_of(value, percent) is called, THEN it shall return "
                                "that percentage of the value.",
                        "provenance": "stated", "covers": [rid]})
        else:
            acs.append({"text": f"WHEN the deliverable is inspected, THEN it shall satisfy: "
                                f"{r['reading']}.", "provenance": "stated", "covers": [rid]})

    assumptions = [
        {"claim": "A library plus a CLI, not a GUI or a web app.",
         "because": "no interface was named, and a GUI is a different project rather than a "
                    "bigger one", "load_bearing": True},
        {"claim": "Individual operations, not a string expression parser.",
         "because": "parsing '2 + 3 * 4' is an order of magnitude more work and nobody asking "
                    "for a calculator expects to wait for it", "load_bearing": True},
        {"claim": "IEEE double precision; no rounding or decimal policy.",
         "because": "nothing in the request mentions money or accounting", "load_bearing": False},
        {"claim": "Nothing is persisted to disk.",
         "because": "no storage was mentioned", "load_bearing": False},
    ]
    if not f["history"]:
        assumptions.append({"claim": "No history, memory or undo.",
                            "because": "not mentioned in the request", "load_bearing": False})
    if not f["percent"]:
        assumptions.append({"claim": "No scientific functions: no powers, roots, trig or logs.",
                            "because": "not mentioned in the request", "load_bearing": False})

    return [[("emit_spec", {
        "title": "calculator",
        "scope": "A Python library exposing the four arithmetic operations on real numbers, "
                 "with explicit errors for division by zero and non-numeric operands."
                 + (" It also records the operations performed." if f["history"] else ""),
        "acceptance_criteria": acs,
        "assumptions": assumptions,
        "open_questions": [
            {"question": "Command-line only, or does this need a GUI?",
             "default_taken": "library + CLI", "material": True},
            {"question": "Should it parse whole expressions like '2 + 3 * 4'?",
             "default_taken": "no - individual operations only", "material": True},
        ],
        "out_of_scope": ["expression parsing and operator precedence",
                         "scientific and statistical functions",
                         "persistence, packaging and deployment"],
        "public_surface": _surface(f),
        "risks": ["integer division used where true division was meant",
                  "ZeroDivisionError left to propagate instead of ValueError",
                  "float equality asserted exactly in tests"],
    })]]


def _scaffold(ctx):
    f = features(ctx["intent"])
    return [
        [("write_file", {"path": "src/calculator/__init__.py", "content": _stub_src(f)})],
        [("write_file", {"path": "tests/__init__.py", "content": ""}),
         ("write_file", {"path": "tests/acceptance/__init__.py", "content": ""})],
        [("write_file", {"path": ".gitignore", "content": "__pycache__/\n*.pyc\n.venv/\n"}),
         ("write_file", {"path": "README.md",
                         "content": f"# calculator\n\n{ctx['intent']}\n\nBuilt by minifactory.\n"
                                    "Run the suite with `python -m unittest discover -s tests -v`.\n"})],
        [("report", {"done": True,
                     "summary": "Layout created; every public name importable and raising "
                                "NotImplementedError.",
                     "artifacts": [{"name": "layout",
                                    "body": "src/calculator/__init__.py holds the public surface. "
                                            "tests/ and tests/acceptance/ both carry __init__.py so "
                                            "`unittest discover` finds the suite."}]})],
    ]


def _test_author(ctx):
    f = features(ctx["intent"])
    return [
        [("write_file", {"path": "tests/acceptance/__init__.py", "content": ""}),
         ("write_file", {"path": "tests/acceptance/test_acceptance.py", "content": _tests_src(f)})],
        [("run_tests", {"reason": "confirm the suite fails against the stubs, as it must"})],
        [("report", {"done": True,
                     "summary": "Acceptance suite written from the spec. It fails against the "
                                "stubs, which is the proof that it asserts something.",
                     "files": ["tests/acceptance/test_acceptance.py"],
                     "artifacts": [{"name": "test_map",
                                    "body": "One test per acceptance criterion, named "
                                            "test_AC_<n>_<behaviour>. Floats compared with "
                                            "assertAlmostEqual; errors asserted by type."}]})],
    ]


#: The PR check's one real complaint about the demo, and what a fix round changes.
NAN_CLAIM = "NaN passes the number check, so it spreads silently through every result"
_NAN_CHECK = '''            raise TypeError(f"{name} must be a number, got {type(value).__name__}")
        if value != value:
            raise ValueError(f"{name} is NaN, which is not a usable number")
'''
_NAN_TESTS = '''"""Added after the PR check: NaN must not spread silently."""
import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "src"))

import calculator  # noqa: E402


class TestNotANumber(unittest.TestCase):
    def test_every_operation_refuses_nan(self):
        for op in (calculator.add, calculator.subtract, calculator.multiply, calculator.divide):
            with self.subTest(op=op.__name__), self.assertRaises(ValueError):
                op(float("nan"), 1)
'''


def _fix(ctx):
    src = _impl_src(features(ctx["intent"])).replace(_NAN_CHECK.split("\n")[0] + "\n", _NAN_CHECK)
    return [
        [("read_file", {"path": "src/calculator/__init__.py", "start": 1, "limit": 200})],
        [("write_file", {"path": "src/calculator/__init__.py", "content": src}),
         ("write_file", {"path": "tests/test_not_a_number.py", "content": _NAN_TESTS})],
        [("run_tests", {"reason": "the fix must not break the frozen suite"})],
        [("report", {"done": True, "summary": "NaN operands now raise ValueError, with a test.",
                     "artifacts": [{"name": "change_summary", "body": "_check refuses NaN; "
                                    "tests/test_not_a_number.py covers all four operations."}]})],
    ]


def _verify_fix(ctx):
    ids = re.findall(r"^### (\S+) at", ctx["brief"], re.M)
    return [
        [("read_file", {"path": "src/calculator/__init__.py", "start": 1, "limit": 40})],
        [("report_verdicts", {"verdicts": [
            {"id": i, "resolved": True, "evidence": "_check raises ValueError when value != value, "
             "and tests/test_not_a_number.py asserts it for all four operations."} for i in ids]})],
    ]


def _coder(ctx):
    if ctx.get("fixing"):
        return _fix(ctx)
    f = features(ctx["intent"])
    return [
        [("read_file", {"path": "src/calculator/__init__.py", "start": 1, "limit": 200})],
        [("write_file", {"path": "src/calculator/__init__.py", "content": _impl_src(f)})],
        [("run_tests", {"reason": "prove every acceptance criterion before reporting"})],
        [("report", {"done": True,
                     "summary": "Implemented the public surface; the frozen acceptance suite is green.",
                     "artifacts": [{"name": "change_summary",
                                    "body": "src/calculator/__init__.py implemented. True division "
                                            "throughout, ValueError on a zero divisor, TypeError on "
                                            "non-numeric operands (bool excluded explicitly, since "
                                            "bool is a subclass of int)."}]})],
    ]


def _orchestrator(ctx):
    if not ctx.get("fixing"):
        return ORCH
    return [
        [("dispatch_coder", {
            "title": "Fix what the owner ticked in the PR check",
            "instructions": "Refuse NaN operands, and cover it with a test in a new file.",
            "acceptance": "the full suite is green and the new test fails without the fix",
            "artifacts_required": ["change_summary"], "context_refs": []})],
        *ORCH[1:3],
        [("finish", {"status": "done", "summary": "Every finding the owner ticked is fixed and "
                                                  "verified, and the suite is green."})],
    ]


ORCH = [
    [("dispatch_coder", {
        "title": "Implement the public surface against the frozen acceptance suite",
        "instructions": "Implement every name in src/calculator/__init__.py. The acceptance "
                        "suite is frozen; make it pass without touching it.",
        "acceptance": "the full suite is green",
        "artifacts_required": ["change_summary"], "context_refs": ["ctx_001", "ctx_002"]})],
    [("run_verification", {"reason": "coder reports green; confirm on the integration branch"})],
    [("request_review", {"reason": "tests pass; look for what tests cannot see"})],
    [("finish", {"status": "done",
                 "summary": "Public surface implemented, frozen acceptance suite green, "
                            "assumptions recorded for review."})],
]

LENS = [
    [("read_file", {"path": "staged.diff", "start": 1, "limit": 400})],
    [("report_findings", {"findings": [
        {"location": "src/calculator/__init__.py",
         "claim": "bool operands are rejected by _check, which the spec never states",
         "failure_scenario": "calculator.add(True, 1) raises TypeError. Python treats bool as "
                             "an int, so a caller passing a flag by mistake gets an error "
                             "rather than 2 - defensible, but it is an undeclared decision.",
         "severity": "accepted_risk"},
    ]})],
]

#: role -> list of turns, or a callable(ctx) -> list of turns. A turn is a list
#: of (tool_name, input) pairs; several in one turn means a parallel fan-out.
SCRIPT = {
    "intake": _intake,
    "spec": _spec,
    "scaffold": _scaffold,
    "test_author": _test_author,
    "coder": _coder,
    "orchestrator": _orchestrator,
    "verify_fix": _verify_fix,
    "lens": LENS,
    "orchestrator_overflow": [[("escalate", {
        "question": "The scripted plan is exhausted and the gates are still closed.",
        "blocking_condition": "a failure the scripted trace cannot repair"})]],
    "coder_overflow": [[("report", {
        "done": False,
        "summary": "Could not make the frozen suite pass; stopping rather than reporting a "
                   "false success.",
        "artifacts": [{"name": "change_summary", "body": "Edit applied; suite still red."}]})]],
    "scaffold_overflow": [[("report", {"done": False, "summary": "ran out of turns",
                                       "artifacts": []})]],
    "test_author_overflow": [[("report", {"done": False, "summary": "ran out of turns",
                                          "files": [], "artifacts": []})]],
    "explorer_overflow": [[("report", {"summary": "ran out of turns", "artifacts": []})]],
    "lens_overflow": [[("report_findings", {"findings": []})]],
}


# ---------------------------------------------------------------------------
# The PR check agent, scripted.
#
# Six lenses keyed by their exact caller id, so a mock review looks like six
# different readers rather than one opinion repeated six times. Each one reads
# the staged diff first - the ACI is part of what is being demonstrated.
# ---------------------------------------------------------------------------
def _read_diff(_ctx=None):
    return ("read_file", {"path": ".minifactory-review/pr.diff", "start": 1, "limit": 400})


def _report(findings, summary):
    return [("report_findings", {"findings": findings, "summary": summary})]


def _pr_business(ctx):
    return [[_read_diff(ctx)], _report(
        [], "Walked every acceptance criterion in the embedded spec to the code that "
            "satisfies it. All are implemented.")]


def _pr_regression(ctx):
    return [[_read_diff(ctx)], _report(
        [],
        "The base branch is empty, so there is no existing behaviour to regress. "
        "No public name is changed or removed by this diff.")]


def _pr_security(ctx):
    return [[_read_diff(ctx)], _report(
        [],
        "No secrets, no deserialisation, no shell or SQL construction, no network "
        "or filesystem access in the diff. Operands are type-checked before use.")]


def _pr_correctness(ctx):
    found = [{
        "location": "src/calculator/__init__.py",
        "claim": "_check rejects bool, which the spec never asked for",
        "failure_scenario": "add(True, 1) raises TypeError although bool is a "
                            "subclass of int and every other int path accepts it; "
                            "a caller passing a flag from a config parser gets an error.",
        "severity": "nit", "confidence": "certain",
        "suggestion": "Either state the rule in the spec or let bool through as int.",
    }]
    if not ctx.get("fixing"):
        found.append({
            "location": "src/calculator/__init__.py",
            "claim": NAN_CLAIM,
            "failure_scenario": "add(float('nan'), 1) returns nan instead of failing, so one bad "
                                "input turns every later total into nan with no error to trace.",
            "severity": "important", "confidence": "certain",
            "suggestion": "Raise ValueError in _check when value != value.",
        })
    return [[_read_diff(ctx)], _report(
        found, "Checked each operation against its criterion and looked for the usual "
               "float and division traps.")]


def _pr_tests(ctx):
    return [[_read_diff(ctx)], _report(
        [{
            "location": "tests/acceptance/test_acceptance.py",
            "claim": "no test divides a negative number",
            "failure_scenario": "Someone replaces a / b with a floor division on absolute values; "
                                "divide(-7, 2) becomes wrong and the whole suite stays green.",
            "severity": "nit",
            "confidence": "likely",
            "suggestion": "Add an assertAlmostEqual on divide(-7, 2).",
        }],
        "The suite was written before the implementation and proved red against "
        "stubs, so it asserts behaviour rather than describing it. Coverage of the "
        "stated requirement is real.")]


def _pr_operational(ctx):
    return [[_read_diff(ctx)], _report(
        [],
        "A library with no I/O, no configuration and no runtime dependencies. "
        "Nothing here to deploy, migrate or roll back.")]


SCRIPT.update({
    "pr_lens:business_requirements": _pr_business,
    "pr_lens:regression_risk": _pr_regression,
    "pr_lens:security": _pr_security,
    "pr_lens:correctness": _pr_correctness,
    "pr_lens:test_quality": _pr_tests,
    "pr_lens:operational": _pr_operational,
    "pr_lens_overflow": [[("report_findings", {"findings": [], "summary": "out of turns"})]],
})


# ---------------------------------------------------------------------------
# The bundled example/: adding division to a library that already exists.
#
# The brownfield half of the demonstration. The explorer reads the real files,
# the suite goes next to the tests that are there, and the coder edits
# calc/__init__.py instead of starting a new package.
# ---------------------------------------------------------------------------
_CALC = "calc/__init__.py"
_CALC_TEST = "tests/acceptance/test_division.py"
_CALC_OLD = "def subtract(a, b):\n    return a - b\n"
_CALC_NEW = _CALC_OLD + '''

def divide(a, b):
    """Return a / b. Raises ValueError when b is zero."""
    if b == 0:
        raise ValueError(f"cannot divide {a} by zero")
    return a / b
'''
_CALC_TESTS = '''"""Acceptance suite for division. FROZEN - written from the spec before the code.

No implementer may edit this file; the factory's tooling refuses the write.
"""
import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", ".."))

import calc  # noqa: E402


class TestDivision(unittest.TestCase):
    def test_AC_1_divide_returns_the_quotient(self):
        """AC-1: WHEN one number is divided by another, THEN the quotient is returned."""
        self.assertEqual(calc.divide(6, 3), 2)
        self.assertEqual(calc.divide(-6, 3), -2)

    def test_AC_2_dividing_by_zero_is_a_clear_error(self):
        """AC-2: WHEN the divisor is zero, THEN ValueError names the problem."""
        with self.assertRaises(ValueError) as caught:
            calc.divide(1, 0)
        self.assertIn("zero", str(caught.exception))

    def test_AC_3_the_fractional_part_is_kept(self):
        """AC-3: WHEN the quotient is not whole, THEN the fraction is kept."""
        self.assertAlmostEqual(calc.divide(7, 2), 3.5)


if __name__ == "__main__":
    unittest.main()
'''
_DIVISION = re.compile(r"\b(?:add (?:a )?)?(?:division|divide)\b", re.I)
_BY_ZERO = re.compile(r"\b(?:divid\w+|division) by zero\b", re.I)


def _is_example(ctx) -> bool:
    calc = Path(ctx.get("repo") or ".") / _CALC
    return bool(_DIVISION.search(ctx["intent"])) and calc.is_file() \
        and _CALC_OLD in calc.read_text(encoding="utf-8")


def _calc_stated(intent: str) -> list[dict]:
    found = [(_DIVISION, "the library can divide one number by another"),
             (_BY_ZERO, "dividing by zero raises an error that says what went wrong")]
    return [{"quote": _phrase(intent, m), "reading": reading}
            for pattern, reading in found if (m := pattern.search(intent))]


def _calc_intake(ctx):
    reqs = _calc_stated(ctx["intent"])
    return [[("intake_result", {
        "archetype": "library",
        "archetype_reason": "an existing library gains one function",
        "stack": "python",
        "stack_reason": "the repository is Python",
        "stated_requirements": reqs,
        "summary": f"{len(reqs)} stated requirement(s) for a library that already exists.",
    })]]


def _calc_spec(ctx):
    zero = ({"provenance": "stated", "covers": ["REQ-2"]} if len(_calc_stated(ctx["intent"])) > 1
            else {"provenance": "assumed", "covers": []})
    return [[("emit_spec", {
        "title": "division for calc",
        "scope": "Add divide(a, b) to the existing calc library. add and subtract stay as they are.",
        "acceptance_criteria": [
            {"text": "WHEN one number is divided by another, THEN divide shall return the quotient.",
             "provenance": "stated", "covers": ["REQ-1"]},
            {"text": "WHEN the divisor is zero, THEN divide shall raise ValueError with a message "
                     "that names the problem.", **zero},
            {"text": "WHEN the quotient is not a whole number, THEN divide shall keep the "
                     "fractional part.", "provenance": "inferred", "covers": []},
        ],
        "assumptions": [
            {"claim": "The error is ValueError, not Python's own ZeroDivisionError.",
             "because": "tests/run_tests.py already expects ValueError", "load_bearing": True},
            {"claim": "Operands are not type-checked.",
             "because": "add and subtract do not check theirs either", "load_bearing": False},
        ],
        "open_questions": [],
        "out_of_scope": ["integer division and remainders", "changes to add and subtract"],
        "public_surface": ["divide(a, b)"],
        "risks": ["integer division used where true division was meant"],
    })]]


def _calc_explorer(_ctx):
    return [
        [("read_file", {"path": _CALC, "start": 1, "limit": 200}),
         ("read_file", {"path": "tests/run_tests.py", "start": 1, "limit": 200})],
        [("report", {"summary": "calc is one module at the repository root.", "artifacts": [
            {"name": "import_path", "body": "`import calc`, with the repository root on sys.path. "
                                            "The code is calc/__init__.py."},
            {"name": "existing_tests", "body": "tests/run_tests.py is a script, so `unittest discover` "
                                               "does not collect it. A new folder under tests/ needs "
                                               "an __init__.py to be found."}]})],
    ]


def _calc_test_author(_ctx):
    return [
        [("write_file", {"path": "tests/acceptance/__init__.py", "content": ""}),
         ("write_file", {"path": _CALC_TEST, "content": _CALC_TESTS})],
        [("run_tests", {"reason": "confirm the suite fails while divide does not exist"})],
        [("report", {"done": True, "summary": "One test per criterion; each fails because "
                                              "calc.divide does not exist.",
                     "files": [_CALC_TEST],
                     "artifacts": [{"name": "test_map", "body": "test_AC_1 to test_AC_3 match AC-1 "
                                                                "to AC-3."}]})],
    ]


def _calc_coder(_ctx):
    return [
        [("read_file", {"path": _CALC, "start": 1, "limit": 200})],
        [("edit_file", {"path": _CALC, "old": _CALC_OLD, "new": _CALC_NEW})],
        [("run_tests", {"reason": "prove every acceptance criterion before reporting"})],
        [("report", {"done": True, "summary": "divide added; the frozen acceptance suite is green.",
                     "artifacts": [{"name": "change_summary", "body": "calc/__init__.py gains divide: "
                                    "true division, ValueError on a zero divisor."}]})],
    ]


def _calc_orchestrator(_ctx):
    return [
        [("dispatch_coder", {
            "title": "Add divide to calc",
            "instructions": "Add divide(a, b) to calc/__init__.py. The acceptance suite is frozen; "
                            "make it pass without touching it.",
            "acceptance": "the full suite is green",
            "artifacts_required": ["change_summary"], "context_refs": ["ctx_001", "ctx_002"]})],
        *ORCH[1:3],
        [("finish", {"status": "done", "summary": "divide added to calc, frozen acceptance suite "
                                                  "green, assumptions recorded for review."})],
    ]


def _calc_lens(_ctx):
    return [LENS[0], [("report_findings", {"findings": [
        {"location": _CALC,
         "claim": "a zero of another numeric type is refused too, which the spec never states",
         "failure_scenario": "calc.divide(1, 0.0) raises ValueError although float callers may "
                             "expect infinity - defensible, but an undeclared decision.",
         "severity": "accepted_risk"}]})]]


def _either(example, otherwise):
    """The example's trace when that is what we were pointed at."""
    def turns(ctx):
        chosen = example if _is_example(ctx) else otherwise
        return chosen(ctx) if callable(chosen) else chosen
    return turns


SCRIPT.update({role: _either(example, SCRIPT.get(role, [])) for role, example in {
    "intake": _calc_intake, "spec": _calc_spec, "explorer": _calc_explorer,
    "test_author": _calc_test_author, "coder": _calc_coder,
    "orchestrator": _calc_orchestrator, "lens": _calc_lens}.items()})
