"""Phase 1 and 2: read the request, then write the spec.

This is where an underspecified request is turned into a complete one. The
rule the whole file exists to enforce:

    Anything the user stated wins.
    Anything the user left out gets the conventional answer, written down.

Both halves matter. Supplying defaults without recording them produces work a
user would have vetoed in five seconds. Refusing to supply them produces a
calculator that only adds.
"""
from __future__ import annotations

import json
import re
from pathlib import Path

from . import config, knowledge, schemas
from .llm import tool_calls
from .state import save_json

EARS = re.compile(r"\b(shall|WHEN|THEN|WHILE|IF)\b")
SOURCE_SUFFIXES = {".py", ".js", ".ts", ".tsx", ".jsx", ".go", ".rs", ".java", ".rb", ".php", ".cs"}


def _prompt(name: str) -> str:
    return (Path(__file__).parent / "prompts" / name).read_text(encoding="utf-8")


def detect_mode(repo: Path) -> str:
    """greenfield = nothing to respect yet. Decided by looking, not by asking."""
    if not repo.exists():
        return "greenfield"
    for f in repo.rglob("*"):
        if ".git" in f.parts or "__pycache__" in f.parts or "node_modules" in f.parts:
            continue
        if f.is_file() and f.suffix in SOURCE_SUFFIXES:
            return "brownfield"
    return "greenfield"


def detect_stack(repo: Path, stacks: dict) -> str:
    """Brownfield: the repo already decided. Do not relitigate it."""
    for name, doc in stacks.items():
        for pattern in doc.meta.get("detect_files", []):
            if any(repo.glob(pattern)) or any(repo.rglob(pattern)):
                return name
    return ""


def _only_tool(resp, name: str) -> dict:
    calls = [c for c in tool_calls(resp) if c.name == name]
    if not calls:
        raise RuntimeError(f"model did not call `{name}`")
    return calls[0].input


# ---------------------------------------------------------------------------
# Phase 1 - intake
# ---------------------------------------------------------------------------
def run_intake(*, state, cfg, provider, ledger) -> None:
    arch = knowledge.archetypes()
    stks = knowledge.stacks()

    state.mode = detect_mode(cfg.repo)
    detected_stack = detect_stack(cfg.repo, stks) if state.mode == "brownfield" else ""

    brief = [
        "## The request",
        cfg.intent.strip(),
        "",
        f"## Repository mode: {state.mode}",
        ("This repository already has source in it. Respect what is there."
         if state.mode == "brownfield" else
         "There is no code yet. You are choosing the shape of a new project."),
        "",
        "## Archetype catalogue",
        knowledge.catalogue(arch),
        "",
        "## Stack catalogue",
        knowledge.catalogue(stks),
    ]
    if detected_stack:
        brief += ["", f"The existing repository looks like **{detected_stack}**. "
                      "Use it unless the request explicitly demands otherwise."]
    if cfg.stack_override:
        brief += ["", f"The operator pinned the stack to **{cfg.stack_override}**. Use it."]

    resp = provider.call(
        model=config.ORCHESTRATOR_MODEL, system=_prompt("intake.md"),
        user=[{"role": "user", "content": "\n".join(brief)}],
        tools=schemas.INTAKE_TOOLS, effort=config.ORCHESTRATOR_EFFORT, who="intake",
    )
    ledger.charge(resp, "intake")
    out = _only_tool(resp, "intake_result")

    state.archetype = out["archetype"] if out["archetype"] in arch else "library"
    state.stack = cfg.stack_override or (
        out["stack"] if out["stack"] in stks else (detected_stack or "python"))
    for r in out.get("stated_requirements", []):
        state.add_requirement(r["quote"], r["reading"])

    ledger.event(
        "intake", mode=state.mode, archetype=state.archetype, stack=state.stack,
        stated=len(state.requirements),
        why=out.get("archetype_reason", "")[:90],
    )
    for r in state.requirements:
        ledger.event("requirement", id=r.id, quote=r.quote[:70], reading=r.reading[:70])


# ---------------------------------------------------------------------------
# Phase 2 - spec synthesis
# ---------------------------------------------------------------------------
def run_spec(*, state, cfg, provider, ledger, problem: str = "") -> dict:
    """`problem` is why the gates refused the spec now in `state`, if they did."""
    arch = knowledge.archetypes()[state.archetype]
    stk = knowledge.stacks()[state.stack]

    brief = [
        "## The request", cfg.intent.strip(), "",
        "## Stated requirements (these MUST each be covered by an acceptance criterion)",
    ]
    if state.requirements:
        brief += [f"- {r.id}: \"{r.quote}\"  -> you read this as: {r.reading}"
                  for r in state.requirements]
    else:
        brief += ["_(none - the request stated no specifics. Everything you produce is "
                  "convention, and every piece of it belongs in `assumptions`.)_"]

    brief += [
        "", f"## Archetype: {arch.name}",
        "The conventional shape of this kind of thing. Use it to fill every gap the "
        "request leaves, and record what you took as assumptions.", "",
        arch.body, "",
        f"## Stack: {stk.name}", stk.body, "",
        f"## Ground-truth command", f"`{stk.meta['test_cmd']}`",
        "Every acceptance criterion must be provable by this command.",
    ]
    if problem:
        brief += ["", "## Your previous spec was refused", problem,
                  "Write the whole spec again with that put right, and keep what was good. A stated "
                  "requirement needs a criterion that lists its id in `covers`, also when it only "
                  "limits the scope: then say what a test can check about that limit.",
                  "", "### The refused spec", state.spec]

    resp = provider.call(
        model=config.ORCHESTRATOR_MODEL, system=_prompt("spec.md"),
        user=[{"role": "user", "content": "\n".join(brief)}],
        tools=schemas.SPEC_TOOLS, effort=config.ORCHESTRATOR_EFFORT, who="spec",
    )
    ledger.charge(resp, "spec")
    out = _only_tool(resp, "emit_spec")

    state.assumptions.clear()
    state.questions.clear()
    for r in state.requirements:
        r.covered_by.clear()

    # Assign AC ids here, in code, so they are stable and the coverage gate can
    # be a set operation rather than a regex over prose.
    acs = []
    for i, ac in enumerate(out["acceptance_criteria"], 1):
        acs.append({"id": f"AC-{i}", "text": ac["text"].strip(),
                    "provenance": ac["provenance"], "covers": ac.get("covers", [])})
        for req_id in ac.get("covers", []):
            r = next((x for x in state.requirements if x.id == req_id), None)
            if r and f"AC-{i}" not in r.covered_by:
                r.covered_by.append(f"AC-{i}")

    for a in out.get("assumptions", []):
        state.add_assumption(a["claim"], a["because"], source=arch.name,
                             load_bearing=bool(a.get("load_bearing")))
    for q in out.get("open_questions", []):
        state.add_question(q["question"], q["default_taken"], bool(q.get("material", True)))

    spec_doc = {
        "title": out["title"], "scope": out["scope"], "acceptance_criteria": acs,
        "out_of_scope": out.get("out_of_scope", []),
        "public_surface": out.get("public_surface", []),
        "risks": out.get("risks", []),
    }
    state.acs = acs
    state.public_surface = spec_doc["public_surface"]
    state.spec = render_spec(state, spec_doc)
    (cfg.run_dir / "spec.md").write_text(state.spec, encoding="utf-8")
    save_json(cfg.run_dir / "spec.json", spec_doc)

    counts = {p: sum(1 for a in acs if a["provenance"] == p)
              for p in ("stated", "inferred", "assumed")}
    ledger.event("spec", acs=len(acs), **counts,
                 assumptions=len(state.assumptions), questions=len(state.questions))
    for a in state.assumptions:
        ledger.event("assumption", id=a.id, load_bearing=a.load_bearing, claim=a.claim[:80])
    return spec_doc


def render_spec(state, doc: dict) -> str:
    """The human-readable spec. Generated from the structured form, never typed
    by a model, so its shape is identical on every run."""
    L = [f"# Spec: {doc['title']}", "",
         f"_mode: {state.mode} | archetype: {state.archetype} | stack: {state.stack}_", "",
         "## Scope", doc["scope"], ""]

    L += ["## Stated requirements", ""]
    if state.requirements:
        for r in state.requirements:
            L.append(f"- **{r.id}** \"{r.quote}\"")
            L.append(f"  - read as: {r.reading}")
            L.append(f"  - covered by: {', '.join(r.covered_by) or '**NOTHING**'}")
    else:
        L.append("_The request stated no specifics. Everything below is convention,"
                 " and every piece of it is listed under Assumptions._")
    L.append("")

    L += ["## Acceptance criteria", ""]
    for ac in doc["acceptance_criteria"]:
        tag = {"stated": "stated", "inferred": "inferred", "assumed": "assumed"}[ac["provenance"]]
        cov = f" <- {', '.join(ac['covers'])}" if ac["covers"] else ""
        L.append(f"- **{ac['id']}** `[{tag}{cov}]` {ac['text']}")
    L.append("")

    L += ["## Assumptions the factory supplied", "",
          "_Each of these is a decision, not an apology. Veto any of them and re-run._", ""]
    for a in state.assumptions:
        flag = " **[load-bearing]**" if a.load_bearing else ""
        L.append(f"- **{a.id}**{flag} {a.claim}")
        L.append(f"  - because: {a.because}")
    L.append("")

    if state.questions:
        L += ["## Open questions", "",
              "_The run proceeded on the defaults shown. Answer one and re-run to change it._", ""]
        for q in state.questions:
            mark = "material" if q.material else "minor"
            L.append(f"- **{q.id}** ({mark}) {q.question}")
            L.append(f"  - default taken: {q.default_taken}")
        L.append("")

    L += ["## Public surface", ""] + [f"- `{s}`" for s in doc["public_surface"]] + [""]
    L += ["## Out of scope", ""] + [f"- {s}" for s in doc["out_of_scope"]] + [""]
    L += ["## Risks", ""] + [f"- {s}" for s in doc["risks"]] + [""]
    return "\n".join(L)
