"""Subagent runners.

A subagent is stateful *within* its own task (it needs the conversation to
hold an edit->lint->fix loop together) and is thrown away at the end. Only its
declared artifacts survive, as context-store rows. That asymmetry is the whole
trick: long-lived strategy is stateless, short-lived execution is stateful.
"""
from __future__ import annotations

from pathlib import Path

from . import config, schemas
from .llm import text_of, tool_calls
from .tools import ToolError, Workspace


class SubagentResult:
    def __init__(self, ok: bool, summary: str, artifacts: list[dict], transcript_turns: int,
                 reason: str = "", files: list[str] | None = None):
        self.ok = ok
        self.summary = summary
        self.artifacts = artifacts
        self.turns = transcript_turns
        self.reason = reason
        self.files = files or []


def _prompt(name: str) -> str:
    return (Path(__file__).parent / "prompts" / name).read_text(encoding="utf-8")


def _dispatch_brief(task, injected: list) -> str:
    lines = [f"# TASK {task.id}: {task.title}", "", "## Instructions", task.instructions, ""]
    if task.acceptance:
        lines += ["## Acceptance", task.acceptance, ""]
    lines += [
        "## Artifacts you MUST return",
        *(f"- {a}" for a in (task.artifacts_required or ["summary"])),
        "",
    ]
    if injected:
        lines += ["## Context handed to you (do not re-derive this)", ""]
        for c in injected:
            lines += [f"### {c.id} - {c.name}", c.body, ""]
    return "\n".join(lines)


#: role -> (system prompt file, tool set). The workspace decides what the role
#: can physically do; this decides what it is told and what it is offered.
ROLES = {
    "explorer":    ("explorer.md",    schemas.EXPLORER_TOOLS),
    "coder":       ("coder.md",       schemas.CODER_TOOLS),
    "scaffold":    ("scaffold.md",    schemas.CODER_TOOLS),
    "test_author": ("test_author.md", schemas.TEST_AUTHOR_TOOLS),
}


def run_subagent(*, kind: str, task, workspace: Workspace, provider, ledger,
                 budget: config.Budget, injected_contexts: list,
                 role: str = "") -> SubagentResult:
    """Manual tool loop. Stateful inside the task, discarded after it."""
    role = role or kind
    prompt_file, tools = ROLES.get(role, ROLES["coder"])
    system = _prompt(prompt_file)
    who = f"{role}:{task.id}"

    messages = [{"role": "user", "content": _dispatch_brief(task, injected_contexts)}]
    last_tests_ok = False

    for turn in range(1, budget.max_subagent_turns + 1):
        if turn > 1 and turn == budget.max_subagent_turns - 1:
            messages[-1]["content"].append({"type": "tool_result", "tool_use_id": "budget",
                                            "content": "TWO TURNS LEFT. Call report, honestly, now with what you have."})
        resp = provider.call(
            model=config.WORKER_MODEL, system=system, user=messages,
            tools=tools, effort=config.WORKER_EFFORT, who=who,
        )
        ledger.charge(resp, who)

        if resp.stop_reason not in ("tool_use", "end_turn"):
            return SubagentResult(False, f"stopped early: {resp.stop_reason}", [], turn,
                                  reason=str(resp.stop_reason))
        calls = tool_calls(resp)
        if not calls:
            return SubagentResult(False, text_of(resp) or "no action taken", [], turn,
                                  reason="no_tool_call")

        messages.append({"role": "assistant", "content": resp.content})
        results = []
        for call in calls:
            name, args = call.name, call.input
            if name == "report":
                ok = bool(args.get("done", True)) if role in ("coder",) else True
                if role == "coder" and ok and not (last_tests_ok or workspace.made_progress()):
                    # Ground truth beats self-report. Push back once.
                    results.append({
                        "type": "tool_result", "tool_use_id": call.id, "is_error": True,
                        "content": "You reported done=true, but the last run_tests neither passed nor "
                                   "showed progress. Finishing part of a larger build is fine: "
                                   "then every remaining failure must already have been failing "
                                   "before you started, and at least one must now pass. "
                                   + _regressions(workspace),
                    })
                    continue
                return SubagentResult(ok, args.get("summary", ""), args.get("artifacts", []),
                                      turn, files=args.get("files", []))

            try:
                out = _exec(workspace, name, args)
                if name == "run_tests":
                    last_tests_ok = out.startswith("TESTS PASS")
                    ledger.event("tool", who=who, tool=name, ok=last_tests_ok)
                else:
                    ledger.event("tool", who=who, tool=name, target=str(args.get("path", ""))[:200])
                results.append({"type": "tool_result", "tool_use_id": call.id, "content": out})
            except ToolError as exc:
                ledger.event("tool", who=who, tool=name, error=str(exc)[:120])
                results.append({"type": "tool_result", "tool_use_id": call.id,
                                "is_error": True, "content": str(exc)})
        messages.append({"role": "user", "content": results})

    return SubagentResult(False, "exhausted its turn budget without reporting", [],
                          budget.max_subagent_turns, reason="turn_budget_exhausted")


def _regressions(ws: Workspace) -> str:
    new = sorted(ws.last_failing - ws.baseline_failing)
    return ("Newly failing: " + ", ".join(new[:10])) if new else "Run run_tests and check."


def _exec(ws: Workspace, name: str, args: dict) -> str:
    if name == "list_dir":
        return ws.list_dir(args.get("path", "."))
    if name == "read_file":
        return ws.read_file(args["path"], args.get("start", 1), args.get("limit", 400))
    if name == "grep":
        return ws.grep(args["pattern"], args.get("glob", "**/*.py"))
    if name == "write_file":
        return ws.write_file(args["path"], args["content"])
    if name == "delete_file":
        return ws.delete_file(args["path"])
    if name == "edit_file":
        return ws.edit_file(args["path"], args["old"], args["new"])
    if name == "run_tests":
        ok, out = ws.run_tests()
        return ("TESTS PASS\n" if ok else "TESTS FAIL\n") + out
    raise ToolError(f"unknown tool: {name}")
