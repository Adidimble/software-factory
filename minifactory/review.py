"""Review: parallel lenses over a staged diff, then one triage pass.

Three rules, each learned from a real system:

1. Lenses run in PARALLEL and each has ONE job. A single "review this" agent
   finds whatever is salient; narrow lenses find what they were sent for.
2. A lens is handed the PATH to the diff, never the diff text. Pasting an N-line
   diff into L prompts costs N*L tokens and tempts the model to review its own
   summary of the change instead of the change.
3. Severity is assigned by the TRIAGE pass, not by the lens. A lens sees one
   slice and will grade its own finding as critical. Verdicts live in the triage
   log, and a verdict already recorded is carried, never re-argued.
"""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from . import config, schemas
from .llm import tool_calls
from .tools import ToolError, Workspace

LENSES = [
    ("spec_coverage", "spec_coverage.md"),
    ("edge_cases", "edge_cases.md"),
    ("verification_gap", "verification_gap.md"),
    ("assumption_risk", "assumption_risk.md"),
]


FIXES_PER_READER = 5


def _prompt(rel: str) -> str:
    return (Path(__file__).parent / "prompts" / "lenses" / rel).read_text(encoding="utf-8")


def _run_lens(lens_id, prompt_file, *, known, diff_path, spec_path, workspace, provider, ledger, budget):
    system = _prompt(prompt_file)
    brief = (
        f"The staged diff is at: {diff_path}\n"
        f"The frozen spec is at: {spec_path}  "
        f"(it carries the stated requirements and the assumption list)\n"
        "Read them with read_file. Then call report_findings exactly once.\n"
        + known
    )
    messages = [{"role": "user", "content": brief}]
    who = f"lens:{lens_id}"
    for turn in range(budget.max_lens_turns):
        if turn and turn == budget.max_lens_turns - 1:
            messages[-1]["content"].append({"type": "tool_result", "tool_use_id": "budget",
                                            "content": "LAST TURN. Call report_findings now with what you have."})
        resp = provider.call(
            model=config.LENS_MODEL, system=system, user=messages,
            tools=schemas.LENS_TOOLS, effort=config.LENS_EFFORT, who=who,
        )
        ledger.charge(resp, who)
        calls = tool_calls(resp)
        if not calls:
            return lens_id, None
        messages.append({"role": "assistant", "content": resp.content})
        results = []
        for call in calls:
            if call.name == "report_findings":
                return lens_id, call.input.get("findings", [])
            try:
                if call.name == "read_file":
                    out = workspace.read_file(call.input["path"], call.input.get("start", 1),
                                              call.input.get("limit", 400))
                elif call.name == "grep":
                    out = workspace.grep(call.input["pattern"], call.input.get("glob", "**/*.py"))
                else:
                    raise ToolError(f"unknown tool: {call.name}")
                results.append({"type": "tool_result", "tool_use_id": call.id, "content": out})
            except ToolError as exc:
                results.append({"type": "tool_result", "tool_use_id": call.id,
                                "is_error": True, "content": str(exc)})
        messages.append({"role": "user", "content": results})
    return lens_id, None


def verify_fixes(*, state, repo: Path, provider, ledger, budget) -> None:
    """Close must_fix findings that the code now demonstrably handles.

    Something has to be able to close a finding, or the first real one deadlocks
    the run. It is not the coder that did the work, nor the orchestrator that
    wants to finish. Silence closes nothing: no verdict means still open.
    """
    pending = state.open_must_fix()
    if not pending:
        return
    # A few each: one reader with twenty findings runs out of turns on the last.
    parts = [pending[i:i + FIXES_PER_READER] for i in range(0, len(pending), FIXES_PER_READER)]
    with ThreadPoolExecutor(max_workers=4) as pool:
        for f in [pool.submit(_verify_some, part, f"verify_fix:{n}", repo, provider, ledger, budget)
                  for n, part in enumerate(parts)]:
            f.result()


def _verify_some(pending: list, who: str, repo: Path, provider, ledger, budget) -> None:
    ws = Workspace(repo, writable=False)
    body = "\n\n".join(f"### {f.id} at {f.location}\n{f.claim}\nFailure: {f.evidence}"
                       for f in pending)
    messages = [{"role": "user", "content": "## Findings to check against the current code\n\n" + body}]
    for turn in range(budget.max_lens_turns):
        resp = provider.call(model=config.LENS_MODEL,
                             system=(Path(__file__).parent / "prompts/verify_fix.md").read_text(encoding="utf-8"),
                             user=messages, tools=schemas.VERIFY_FIX_TOOLS,
                             effort=config.LENS_EFFORT, who=who)
        ledger.charge(resp, who)
        calls = tool_calls(resp)
        if not calls:
            return
        messages.append({"role": "assistant", "content": resp.content})
        results = []
        for call in calls:
            if call.name == "report_verdicts":
                by_id = {f.id: f for f in pending}
                for v in call.input.get("verdicts", []):
                    f = by_id.get(v.get("id"))
                    if f and v.get("resolved") and len(v.get("evidence", "")) >= 15:
                        f.status = "fixed"
                    if f:
                        ledger.event("finding", id=f.id, status=f.status,
                                     evidence=v.get("evidence", "")[:120])
                return
            try:
                a = call.input
                out = (ws.read_file(a["path"], a.get("start", 1), a.get("limit", 400))
                       if call.name == "read_file" else ws.grep(a["pattern"], a.get("glob", "**/*")))
                results.append({"type": "tool_result", "tool_use_id": call.id, "content": out})
            except ToolError as exc:
                results.append({"type": "tool_result", "tool_use_id": call.id,
                                "is_error": True, "content": str(exc)})
        messages.append({"role": "user", "content": results})


def run_review(*, state, run_dir: Path, diff_path: Path, spec_path: Path,
               provider, ledger, budget) -> list:
    """Launch every lens at once, then triage what comes back."""
    # Lenses are rooted in the run directory: they read the staged diff and the
    # frozen spec, not the live working tree. They review the change, not the repo.
    ws = Workspace(run_dir, writable=False)
    ledger.event("review", lenses=len(LENSES), diff=str(diff_path.name))

    known = ""
    if state.findings:
        known = ("\nAlready recorded - do not report these again, in any wording:\n"
                 + "\n".join(f"- {f.location}: {f.claim}" for f in state.findings))

    with ThreadPoolExecutor(max_workers=len(LENSES)) as pool:
        futures = [
            pool.submit(_run_lens, lid, pf, known=known, diff_path=diff_path.name, spec_path=spec_path.name,
                        workspace=ws, provider=provider, ledger=ledger, budget=budget)
            for lid, pf in LENSES
        ]
        raw = [f.result() for f in futures]

    recorded = []
    for lens_id, findings in raw:
        if findings is None:
            # Silence is not a clean bill of health.
            state.notes.append(f"review lens {lens_id} did not finish; its area is UNREVIEWED")
            ledger.event("review", lens=lens_id, result="incomplete")
            continue
        for f in findings:
            rec = state.record_finding(
                lens=lens_id,
                location=f.get("location", "?"),
                claim=f.get("claim", ""),
                verdict=_triage(f),
                evidence=f.get("failure_scenario", ""),
            )
            new = rec.lens == lens_id and rec not in recorded
            recorded.append(rec)
            ledger.event(
                "finding", id=rec.id, lens=lens_id,
                deduped=(not new), verdict=rec.verdict, loc=rec.location,
                claim=rec.claim[:300],
            )
    if not recorded:
        ledger.event("review", result="clean")
    return recorded


def _triage(f: dict) -> str:
    """Centralised severity. A finding with no concrete failure scenario is not
    a bug report, it is an opinion."""
    scenario = (f.get("failure_scenario") or "").strip()
    if len(scenario) < 15:
        return "dismissed"
    return "must_fix" if f.get("severity") == "must_fix" else "accepted_risk"
