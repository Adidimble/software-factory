"""RunState - the factory's memory.

THE central design decision of this project:

    The orchestrator is STATELESS. It never accumulates a chat log.
    Every turn it receives one freshly rendered user message containing the
    complete state below, and nothing else.

Why: an accumulating conversation decays (old tool output crowds out current
facts, early mistakes stay "true" forever, cost grows quadratically). A
re-rendered state cannot rot, because stale entries are *edited out of the
state*, not buried under new turns.

Consequence: subagent findings are not "things the orchestrator remembers",
they are rows in the context store. If it is not in here, it did not happen.
"""
from __future__ import annotations

import json
import os
import textwrap
import time
from dataclasses import dataclass, field, asdict
from pathlib import Path
from typing import Literal


def save_json(path: Path, data) -> None:
    """All of it or none of it. A run can be killed at any moment, and half a
    saved state is a run nobody can continue."""
    text = json.dumps(data, indent=2)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(text, encoding="utf-8")
    for _ in range(40):
        try:
            os.replace(tmp, path)
            return
        except PermissionError:                # Windows: the page is reading it right now
            time.sleep(0.05)
    os.replace(tmp, path)


TaskStatus = Literal["pending", "running", "done", "failed", "blocked"]
Verdict = Literal["must_fix", "accepted_risk", "dismissed"]
Provenance = Literal["stated", "inferred", "assumed"]


@dataclass
class Requirement:
    """Something the USER actually said, quoted verbatim.

    Verbatim matters. The moment a requirement is paraphrased it starts drifting,
    and nobody can later tell whether the factory honoured the request or its own
    reading of it. Gate G0 refuses to proceed unless every one of these is
    covered by at least one acceptance criterion.
    """

    id: str
    quote: str          # the user's exact words
    reading: str        # what the factory takes it to mean
    covered_by: list[str] = field(default_factory=list)   # AC ids


@dataclass
class Assumption:
    """A default the factory supplied because the user did not.

    This is the honest half of handling an underspecified request. Supplying a
    default is correct and necessary; supplying one silently is not. Every
    assumption carries the reasoning that produced it, so a human can scan the
    list and veto one in seconds.
    """

    id: str
    claim: str          # what we decided
    because: str        # why this is the conventional default
    source: str = ""    # archetype name, or "first principles"
    load_bearing: bool = False   # would reversing it change the architecture?


@dataclass
class OpenQuestion:
    """A fork the factory could not settle from the request alone."""

    id: str
    question: str
    default_taken: str
    material: bool = True       # would the answer change the build?
    answer: str = ""


@dataclass
class Task:
    id: str
    kind: Literal["explorer", "coder"]
    title: str
    instructions: str
    artifacts_required: list[str] = field(default_factory=list)
    context_refs: list[str] = field(default_factory=list)
    acceptance: str = ""
    status: TaskStatus = "pending"
    attempts: int = 0
    note: str = ""
    branch: str = ""


@dataclass
class ContextItem:
    """A knowledge artifact a subagent was REQUIRED to return.

    The orchestrator declares the artifact names up front; the subagent must
    fill them. That is what makes discoveries reusable instead of trapped in
    one agent's context window.
    """

    id: str
    task_id: str
    name: str
    body: str


@dataclass
class Finding:
    id: str
    lens: str
    location: str
    claim: str
    verdict: Verdict = "must_fix"
    evidence: str = ""
    status: Literal["open", "fixed", "carried"] = "open"


@dataclass
class RunState:
    run_id: str
    intent: str
    spec: str = ""
    acs: list[dict] = field(default_factory=list)   # the structured criteria
    public_surface: list[str] = field(default_factory=list)
    mode: str = "brownfield"            # greenfield | brownfield
    archetype: str = ""
    stack: str = ""
    requirements: list[Requirement] = field(default_factory=list)
    assumptions: list[Assumption] = field(default_factory=list)
    questions: list[OpenQuestion] = field(default_factory=list)
    acceptance_files: list[str] = field(default_factory=list)
    frozen_paths: list[str] = field(default_factory=list)
    # the test command's result before the acceptance suite was added
    tests_before: dict = field(default_factory=dict)
    red_proof: dict = field(default_factory=lambda: {"ran": False, "failed": False, "detail": ""})
    baseline_rev: str = ""
    status: str = "running"
    spec_approved: bool = False
    turn: int = 0
    tasks: list[Task] = field(default_factory=list)
    contexts: list[ContextItem] = field(default_factory=list)
    findings: list[Finding] = field(default_factory=list)
    accepted: list[dict] = field(default_factory=list)   # PR findings the owner chose to leave
    fix_rounds: int = 0
    verify: dict = field(default_factory=lambda: {"ran": False, "ok": False, "summary": ""})
    halt_reason: str = ""
    notes: list[str] = field(default_factory=list)

    # -- ids ---------------------------------------------------------------
    def _next(self, prefix: str, seq) -> str:
        return f"{prefix}_{len(seq) + 1:03d}"

    def _next_id(self, prefix: str, seq) -> str:
        """Spec-facing ids (REQ-1, ASM-2, Q-3) - short, so they read well inside
        acceptance criteria and review findings."""
        return f"{prefix}-{len(seq) + 1}"

    def add_task(self, kind, title, instructions, artifacts_required, context_refs, acceptance="") -> Task:
        t = Task(
            id=self._next("task", self.tasks),
            kind=kind,
            title=title,
            instructions=instructions,
            artifacts_required=list(artifacts_required or []),
            context_refs=list(context_refs or []),
            acceptance=acceptance,
        )
        self.tasks.append(t)
        return t

    def add_requirement(self, quote: str, reading: str) -> Requirement:
        r = Requirement(id=self._next_id("REQ", self.requirements), quote=quote, reading=reading)
        self.requirements.append(r)
        return r

    def add_assumption(self, claim: str, because: str, source: str = "", load_bearing: bool = False):
        a = Assumption(id=self._next_id("ASM", self.assumptions), claim=claim,
                       because=because, source=source, load_bearing=load_bearing)
        self.assumptions.append(a)
        return a

    def add_question(self, question: str, default_taken: str, material: bool = True):
        q = OpenQuestion(id=self._next_id("Q", self.questions), question=question,
                         default_taken=default_taken, material=material)
        self.questions.append(q)
        return q

    def add_context(self, task_id: str, name: str, body: str) -> ContextItem:
        c = ContextItem(id=self._next("ctx", self.contexts), task_id=task_id, name=name, body=body)
        self.contexts.append(c)
        return c

    def task(self, tid: str) -> Task | None:
        return next((t for t in self.tasks if t.id == tid), None)

    def context(self, cid: str) -> ContextItem | None:
        return next((c for c in self.contexts if c.id == cid), None)

    def open_must_fix(self) -> list[Finding]:
        return [f for f in self.findings if f.verdict == "must_fix" and f.status == "open"]

    # -- triage log ---------------------------------------------------------
    def record_finding(self, lens: str, location: str, claim: str, verdict: Verdict, evidence: str) -> Finding:
        """Carry-forward triage: a finding already judged at the same location
        with the same claim keeps its earlier verdict and is marked `carried`.
        Without this, every review loop re-litigates the same three nits
        forever and the run never terminates."""
        for prior in self.findings:
            if prior.location == location and prior.claim.strip().lower() == claim.strip().lower():
                prior.status = "carried" if prior.status != "open" else prior.status
                return prior
        f = Finding(
            id=self._next("find", self.findings),
            lens=lens, location=location, claim=claim,
            verdict=verdict, evidence=evidence,
        )
        self.findings.append(f)
        return f

    def require_fix(self, lens: str, location: str, claim: str, evidence: str) -> Finding:
        """The owner wants this fixed. That outranks an earlier verdict on it."""
        f = next((f for f in self.findings if (f.location, f.claim) == (location, claim)), None)
        if not f:
            f = Finding(id=self._next("find", self.findings), lens=lens, location=location, claim=claim)
            self.findings.append(f)
        f.lens, f.verdict, f.status, f.evidence = lens, "must_fix", "open", evidence
        return f

    # -- persistence --------------------------------------------------------
    def save(self, path: Path) -> None:
        save_json(path, asdict(self))

    @classmethod
    def load(cls, path: Path) -> "RunState":
        raw = json.loads(path.read_text(encoding="utf-8"))
        raw["tasks"] = [Task(**t) for t in raw.get("tasks", [])]
        raw["contexts"] = [ContextItem(**c) for c in raw.get("contexts", [])]
        raw["findings"] = [Finding(**f) for f in raw.get("findings", [])]
        raw["requirements"] = [Requirement(**r) for r in raw.get("requirements", [])]
        raw["assumptions"] = [Assumption(**a) for a in raw.get("assumptions", [])]
        raw["questions"] = [OpenQuestion(**q) for q in raw.get("questions", [])]
        return cls(**raw)

    # -- THE RENDER --------------------------------------------------------
    def render(self, budget, usage, elapsed: float) -> str:
        """The orchestrator's entire input. Fresh every turn."""
        out: list[str] = []
        a = out.append

        a(f"# FACTORY STATE - turn {self.turn}/{budget.max_orchestrator_turns}")
        a("")
        a("## Intent")
        a(self.intent.strip())
        a(f"\nmode: **{self.mode}** | archetype: **{self.archetype or '-'}** | "
          f"stack: **{self.stack or '-'}**")
        a("")

        a("## Stated requirements (the user's own words - these are not negotiable)")
        if not self.requirements:
            a("_(the request stated no specifics; everything below is convention)_")
        else:
            for r in self.requirements:
                cov = ", ".join(r.covered_by) or "**UNCOVERED**"
                a(f"- {r.id}: \"{r.quote}\" -> {r.reading}  _(covered by: {cov})_")
        a("")

        a("## Assumptions the factory supplied (a human may veto any of these)")
        if not self.assumptions:
            a("_(none recorded)_")
        else:
            for x in self.assumptions:
                flag = " **[load-bearing]**" if x.load_bearing else ""
                a(f"- {x.id}:{flag} {x.claim}  _(because {x.because}; from {x.source or 'first principles'})_")
        a("")

        if self.questions:
            a("## Open questions (answered by default, not by the user)")
            for q in self.questions:
                mark = "material" if q.material else "minor"
                ans = q.answer or f"default: {q.default_taken}"
                a(f"- {q.id} [{mark}] {q.question} -> {ans}")
            a("")

        a("## Spec (frozen - you may not change it; escalate if it is wrong)")
        a(self.spec.strip() or "_(no spec yet)_")
        a("")

        a("## Budget")
        a(
            f"- spend: {budget.spent(usage)}   "
            f"- elapsed: {elapsed:.0f}s / {budget.max_wall_seconds}s   "
            f"- llm calls: {usage.calls}"
        )
        a("")

        a("## Ground truth (the only opinion that counts)")
        if self.acceptance_files:
            a(f"- acceptance suite: {', '.join(self.acceptance_files)} "
              f"(**frozen** - no coder may edit these)")
        if self.red_proof["ran"]:
            if self.red_proof["failed"]:
                a("- red-first proof: PASSED (the suite failed before any code was written)")
            else:
                a("- red-first proof: FAILED - the acceptance tests passed before any code "
                  "existed, so they prove nothing. They must be rewritten.")
        if not self.verify["ran"]:
            a("- tests: NOT YET RUN")
        else:
            a(f"- tests: {'PASS' if self.verify['ok'] else 'FAIL'}")
            if self.verify.get("summary"):
                a("```")
                a(textwrap.shorten(self.verify["summary"], 1200, placeholder=" ...[truncated]"))
                a("```")
        a("")

        a("## Tasks")
        if not self.tasks:
            a("_(none yet)_")
        else:
            a("| id | kind | status | attempts | title | note |")
            a("|---|---|---|---|---|---|")
            for t in self.tasks:
                note = (t.note or "").replace("|", "/").replace("\n", " ")[:90]
                a(f"| {t.id} | {t.kind} | {t.status} | {t.attempts} | {t.title[:60]} | {note} |")
        a("")

        a("## Context store (knowledge artifacts returned by subagents)")
        if not self.contexts:
            a("_(empty - dispatch an explorer before guessing)_")
        else:
            for c in self.contexts:
                a(f"### {c.id} - {c.name}  _(from {c.task_id})_")
                a(textwrap.shorten(c.body, 1800, placeholder=" ...[truncated]"))
                a("")

        a("## Review triage log")
        if not self.findings:
            a("_(no review has run yet)_")
        else:
            a("| id | lens | verdict | status | location | claim |")
            a("|---|---|---|---|---|---|")
            for f in self.findings:
                claim = f.claim.replace("|", "/").replace("\n", " ")[:80]
                a(f"| {f.id} | {f.lens} | {f.verdict} | {f.status} | {f.location[:40]} | {claim} |")
            for f in self.open_must_fix():      # in full: a coder has to be briefed from this
                a(f"\n**{f.id} blocks the run** ({f.location}): {f.claim}\n  Failure: {f.evidence}")
            if self.open_must_fix():
                a("\nAfter a fix is merged, request_review re-checks these against the code.")
        a("")

        if self.notes:
            a("## Notes")
            for n in self.notes[-6:]:
                a(f"- {n}")
            a("")

        a("## Your move")
        a("Pick the single next action that most reduces uncertainty or risk.")
        a("You have no file access. Everything you learn must come back through a subagent.")
        return "\n".join(out)
