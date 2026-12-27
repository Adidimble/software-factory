"""Gates and the HALT protocol.

A gate is a predicate that must hold before the run may advance. Gates are
evaluated by code, never by an agent's opinion of its own work.

HALT writes the terminal status to two places and then verifies on disk that
they agree, so anything reading either one - a CI job, a dashboard, a human -
sees the same answer. An unattended run that exits without a terminal status is
indistinguishable from a crash.
"""
from __future__ import annotations

import json
import re
from datetime import datetime, timezone
from pathlib import Path

from .state import save_json

AC_RE = re.compile(r"^\s*(AC-\d+)\s*:", re.M)
EARS_RE = re.compile(r"\b(shall|WHEN|THEN|WHILE|IF)\b")

TERMINAL = {"done", "blocked", "needs_human", "budget_exhausted", "failed",
            "awaiting_approval", "stopped"}


class GateFailure(RuntimeError):
    def __init__(self, gate: str, reason: str):
        super().__init__(f"{gate}: {reason}")
        self.gate = gate
        self.reason = reason


def gate_coverage(state) -> tuple[bool, str]:
    """G0 - every word the user said is answered by something testable.

    This is the gate that makes "if they mention details, it should have those
    too" a property of the system rather than a hope about the prompt. A stated
    requirement with no acceptance criterion pointing at it means the factory is
    about to build something the user did not ask for while skipping something
    they did.
    """
    if not state.requirements:
        return True, "the request stated no specifics; nothing to cover"
    uncovered = [r for r in state.requirements if not r.covered_by]
    if uncovered:
        return False, "stated but uncovered: " + "; ".join(
            f'{r.id} "{r.quote[:50]}"' for r in uncovered)
    return True, f"all {len(state.requirements)} stated requirement(s) covered"


def gate_red_first(state) -> tuple[bool, str]:
    """G2a - the acceptance suite failed before any implementation existed.

    Without this, a suite that asserts nothing is indistinguishable from a suite
    that passes. It is the cheapest possible check and it catches the most
    corrosive failure in the whole pipeline: tests written to agree with the
    code rather than with the spec.
    """
    if not state.red_proof["ran"]:
        return False, "the acceptance suite was never run against the stubs"
    if not state.red_proof["failed"]:
        return False, ("the acceptance suite PASSED against unimplemented stubs - "
                       "it asserts nothing and proves nothing")
    if state.red_proof.get("compile_error"):
        return False, ("the suite did not compile, so it never ran - a build error is "
                       "not a red test")
    return True, f"suite failed against stubs as required ({state.red_proof['detail']})"


def gate_spec(state) -> tuple[bool, str]:
    """G1 - the spec must contain checkable acceptance criteria.

    The cheapest gate, catching the most expensive failure: building the wrong
    thing, fast. Checked against the structured criteria rather than the
    rendered markdown, so it is a predicate and not a regex guess.
    """
    acs = state.acs
    if not acs:
        return False, "spec has no acceptance criteria"
    unears = [a["id"] for a in acs if not EARS_RE.search(a["text"])]
    if unears:
        return False, f"not in testable (EARS) form: {', '.join(unears)}"
    if not state.public_surface:
        return False, "spec declares no public surface, so no test can import anything"
    by = {}
    for a in acs:
        by[a["provenance"]] = by.get(a["provenance"], 0) + 1
    shape = ", ".join(f"{v} {k}" for k, v in sorted(by.items()))
    return True, f"{len(acs)} criteria ({shape})"


def gate_verify(state) -> tuple[bool, str]:
    """G2 - ground truth."""
    if not state.verify["ran"]:
        return False, "verification has not been run"
    if not state.verify["ok"]:
        return False, "the test command fails on the integration branch"
    return True, "tests pass on the integration branch"


def gate_review(state) -> tuple[bool, str]:
    """G3 - no unresolved must-fix findings."""
    open_mf = state.open_must_fix()
    if open_mf:
        return False, f"{len(open_mf)} open must_fix finding(s): " + ", ".join(f.id for f in open_mf)
    return True, "no open must_fix findings"


def evaluate(state, policy) -> list[tuple[str, bool, str]]:
    checks = []
    if getattr(policy, "require_stated_requirement_coverage", True):
        checks.append(("G0-coverage",) + gate_coverage(state))
    if policy.require_spec_acceptance_criteria:
        checks.append(("G1-spec",) + gate_spec(state))
    if getattr(policy, "require_red_first_proof", True):
        checks.append(("G2a-redfirst",) + gate_red_first(state))
    if policy.require_green_tests:
        checks.append(("G2-verify",) + gate_verify(state))
    if policy.require_no_open_must_fix:
        checks.append(("G3-review",) + gate_review(state))
    return checks


# --- HALT -------------------------------------------------------------------
def halt(*, state, run_dir: Path, status: str, reason: str, ledger,
         gates: list | None = None, needs_you_path: Path | None = None) -> dict:
    assert status in TERMINAL, f"not a terminal status: {status}"
    state.status = status
    state.halt_reason = reason

    result = {
        "run_id": state.run_id,
        "status": status,
        "reason": reason,
        "intent": state.intent,
        "finished_at": datetime.now(timezone.utc).isoformat(),
        "gates": [{"gate": g, "pass": ok, "detail": d} for g, ok, d in (gates or [])],
        "tasks": [{"id": t.id, "kind": t.kind, "status": t.status, "title": t.title} for t in state.tasks],
        "open_must_fix": [f.id for f in state.open_must_fix()],
        "mode": state.mode,
        "archetype": state.archetype,
        "stack": state.stack,
        "stated_requirements": [
            {"id": r.id, "quote": r.quote, "covered_by": r.covered_by}
            for r in state.requirements
        ],
        "assumptions": [
            {"id": a.id, "claim": a.claim, "load_bearing": a.load_bearing}
            for a in state.assumptions
        ],
        "open_questions": [
            {"id": q.id, "question": q.question, "default_taken": q.default_taken}
            for q in state.questions
        ],
        "usd": round(ledger.usage.usd, 4),
        "calls": ledger.usage.calls,
        "cost": ledger.usage.text,
        "elapsed_s": round(ledger.elapsed, 1),
    }
    save_json(run_dir / "result.json", result)

    report = run_dir / "report.md"
    lines = [
        f"\n## Run Result\n",
        f"Status: {status}",
        f"Reason: {reason}",
        f"Cost: {result['cost']} in {result['elapsed_s']}s",
    ]
    for g, ok, d in (gates or []):
        lines.append(f"- {'PASS' if ok else 'FAIL'} {g} - {d}")
    with report.open("a", encoding="utf-8") as fh:
        fh.write("\n".join(lines) + "\n")

    if status == "needs_human" and needs_you_path is not None:
        with needs_you_path.open("a", encoding="utf-8") as fh:
            fh.write(
                f"- [ ] **{state.run_id}** - {reason}\n"
                f"      intent: {state.intent[:120]}\n"
                f"      see: {run_dir / 'report.md'}\n"
            )

    # Verify both records agree, as an unattended orchestrator would read either.
    on_disk = json.loads((run_dir / "result.json").read_text(encoding="utf-8"))
    assert on_disk["status"] == status
    assert f"Status: {status}" in report.read_text(encoding="utf-8")

    ledger.event("halt", status=status, reason=reason[:160], usd=result["usd"])
    return result
