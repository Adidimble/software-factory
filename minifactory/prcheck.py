"""The PR check agent.

Reviews a pull request - one the factory wrote, or anyone else's - against the
business requirements it claims to satisfy, and against everything a green CI
run does not prove.

Order matters:

  1. ground truth      run the suite at the PR head. Evidence, not opinion.
  2. deterministic     grep for what grep can decide. Reproducible, free.
  3. six lenses        one job each, in parallel, over the staged diff.
  4. triage            severity decided centrally, duplicates collapsed.
  5. verdict           computed in code from the evidence, not asked for.

Step 5 is the one to notice. A model asked "should this merge?" will answer
agreeably. The verdict here is a function of red tests and surviving blockers,
so it cannot be talked round.
"""
from __future__ import annotations

import json
import subprocess
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

from . import checks, config, fixes, forge, schemas
from .llm import tool_calls
from .ledger import Metered
from .tools import ToolError, Workspace

REVIEW_DIR = ".minifactory-review"

LENSES = [
    ("business_requirements", "Does it deliver what was asked?"),
    ("regression_risk", "What that worked might stop working?"),
    ("security", "What can an attacker reach?"),
    ("correctness", "Where is the bug?"),
    ("test_quality", "Does green mean anything?"),
    ("operational", "What happens on deploy?"),
]


@dataclass
class Finding:
    id: str
    lens: str
    location: str
    claim: str
    failure_scenario: str
    severity: str
    confidence: str
    suggestion: str = ""
    source: str = "lens"


@dataclass
class ReviewResult:
    pr: forge.PullRequest
    verdict: str = "comment"
    tests: dict = field(default_factory=lambda: {"ran": False, "ok": False, "detail": ""})
    findings: list[Finding] = field(default_factory=list)
    signals: list = field(default_factory=list)
    summaries: dict = field(default_factory=dict)
    requirements_source: str = ""
    body: str = ""
    usd: float = 0.0
    cost: str = ""
    incomplete: list = field(default_factory=list)   # lenses that never reported
    accepted: list = field(default_factory=list)     # left as they are by the owner

    def by(self, sev: str) -> list[Finding]:
        return [f for f in self.findings if f.severity == sev]


def _prompt(name: str) -> str:
    return (Path(__file__).parent / "prompts" / "pr" / name).read_text(encoding="utf-8")


# ---------------------------------------------------------------------------
def gather_requirements(fg, slug: str, pr: forge.PullRequest) -> tuple[str, str]:
    """What is this PR supposed to do? In priority order, and say which was used.

    A review against the wrong rubric is worse than no review, so the source is
    reported rather than quietly assumed.
    """
    spec = forge.embedded_spec(pr.body)
    if spec:
        return spec, "the minifactory spec block in the PR body"

    issues = forge.linked_issues(pr.body)
    if issues:
        bodies = [fg.issue_body(slug, n) for n in issues]
        bodies = [b for b in bodies if b.strip()]
        if bodies:
            return ("\n\n".join(bodies) + f"\n\n### PR description\n\n{pr.body}",
                    f"linked issue(s) {', '.join('#' + str(i) for i in issues)} plus the PR body")

    return (f"### {pr.title}\n\n{pr.body or '_(the PR has no description)_'}",
            "the PR title and description only - no spec block and no linked issue")


def _stage(repo: Path, pr, diff: str, requirements: str, signals: list) -> Path:
    """Write the review inputs inside the repo, so one workspace root reaches
    both them and the code - without dirtying git status."""
    d = repo / REVIEW_DIR
    d.mkdir(exist_ok=True)
    excl = repo / ".git" / "info" / "exclude"
    if excl.parent.exists():
        body = excl.read_text(encoding="utf-8") if excl.exists() else ""
        if REVIEW_DIR not in body:
            excl.write_text(body.rstrip() + f"\n{REVIEW_DIR}/\n", encoding="utf-8")
    (d / "pr.diff").write_text(diff, encoding="utf-8")
    (d / "requirements.md").write_text(requirements, encoding="utf-8")
    (d / "signals.md").write_text(checks.render(signals), encoding="utf-8")
    (d / "pr.md").write_text(
        f"# PR #{pr.number}: {pr.title}\n\nauthor: {pr.author}\n"
        f"{pr.head} -> {pr.base}\n{len(pr.files)} file(s), "
        f"+{pr.additions}/-{pr.deletions}\n\n{pr.body}", encoding="utf-8")
    return d


def _run_lens(lens_id, *, workspace, provider, ledger, budget, accepted=()):
    brief = "\n".join([
        f"Review pull request #{workspace.pr_number}.", "",
        "Read these before anything else - they are files, read them with read_file:",
        f"- `{REVIEW_DIR}/pr.md` - the pull request itself",
        f"- `{REVIEW_DIR}/requirements.md` - what it is supposed to deliver",
        f"- `{REVIEW_DIR}/pr.diff` - the change under review",
        f"- `{REVIEW_DIR}/signals.md` - what the deterministic scan already found",
        "",
        "You are rooted at the repository checked out at the PR head, so you can "
        "read any file and grep for callers. Use that: a claim about the diff that "
        "ignores the rest of the repository is usually wrong.",
        "",
        *(["The owner has read these and chosen to leave them. Do not report them again, in any "
           "wording, unless one is really a blocker:",
           *(f"- `{a['location']}` {a['claim']}" for a in accepted), ""] if accepted else []),
        "Then call report_findings exactly once.",
    ])
    messages = [{"role": "user", "content": brief}]
    who = f"pr_lens:{lens_id}"
    last = budget.max_lens_turns + 3
    for turn in range(last + 1):
        if turn and turn == last:
            messages[-1]["content"].append({"type": "tool_result", "tool_use_id": "budget",
                                            "content": "LAST TURN. Call report_findings now with what you have."})
        resp = provider.call(
            model=config.LENS_MODEL, system=_prompt(f"{lens_id}.md"), user=messages,
            tools=schemas.PR_LENS_TOOLS, effort=config.LENS_EFFORT, who=who,
        )
        ledger.charge(resp, who)
        calls = tool_calls(resp)
        if not calls:
            return lens_id, None, "did not answer"
        messages.append({"role": "assistant", "content": resp.content})
        results = []
        for call in calls:
            if call.name == "report_findings":
                return lens_id, call.input.get("findings", []), call.input.get("summary", "")
            try:
                a = call.input
                if call.name == "read_file":
                    out = workspace.read_file(a["path"], a.get("start", 1), a.get("limit", 400))
                elif call.name == "grep":
                    out = workspace.grep(a["pattern"], a.get("glob", "**/*"))
                elif call.name == "list_dir":
                    out = workspace.list_dir(a.get("path", "."))
                else:
                    raise ToolError(f"unknown tool: {call.name}")
                results.append({"type": "tool_result", "tool_use_id": call.id, "content": out})
            except ToolError as exc:
                results.append({"type": "tool_result", "tool_use_id": call.id,
                                "is_error": True, "content": str(exc)})
        messages.append({"role": "user", "content": results})
    return lens_id, None, "ran out of turns"


def _triage(raw: list[dict], lens: str, seen: dict) -> list[Finding]:
    """Central severity, and one row per defect however many lenses saw it."""
    out = []
    for f in raw:
        scenario = (f.get("failure_scenario") or "").strip()
        if len(scenario) < 25:
            continue                      # a worry, not a finding
        key = (f.get("location", "?").strip().lower(), f.get("claim", "").strip().lower()[:80])
        if key in seen:
            continue
        sev = f.get("severity", "nit")
        conf = f.get("confidence", "possible")
        # A blocker nobody is sure of is an important finding, not a blocker.
        # One step down, not two: `elif`, or an unsure blocker lands on `nit`
        # by falling through the second test as well.
        if sev == "blocker" and conf == "possible":
            sev = "important"
        elif sev == "important" and conf == "possible":
            sev = "nit"
        fid = f"F-{len(seen) + 1}"
        seen[key] = fid
        out.append(Finding(id=fid, lens=lens, location=f.get("location", "?"),
                           claim=f.get("claim", ""), failure_scenario=scenario,
                           severity=sev, confidence=conf,
                           suggestion=f.get("suggestion", "")))
    return out


def _signals_as_findings(signals, seen: dict) -> list[Finding]:
    sev_map = {"must_fix": "blocker", "accepted_risk": "important", "note": "nit"}
    out = []
    for s in signals:
        key = (s.location.lower(), s.kind.lower())
        if key in seen:
            continue
        fid = f"F-{len(seen) + 1}"
        seen[key] = fid
        out.append(Finding(id=fid, lens="deterministic", location=s.location,
                           claim=s.kind.replace("_", " "), failure_scenario=s.detail,
                           severity=sev_map.get(s.severity, "nit"), confidence="certain",
                           source="scan"))
    return out


def decide(result: ReviewResult) -> str:
    """The verdict is computed, never asked for.

    A model asked "should this merge?" will answer agreeably, especially about
    work it or a sibling produced. This is a function of the evidence.
    """
    if result.tests["ran"] and not result.tests["ok"]:
        return "request_changes"
    if result.by("blocker"):
        return "request_changes"
    if result.by("important") or result.incomplete:
        return "comment"      # a lens that never reported is not a clean lens
    return "approve"


# ---------------------------------------------------------------------------
def check_pr(*, slug: str, number: int, repo_path: Path, fg, provider, ledger,
             budget, test_cmd: list[str] | None = None, accepted: list | None = None) -> ReviewResult:
    provider = Metered(provider, ledger, budget)
    started_on = subprocess.run(["git", "rev-parse", "--abbrev-ref", "HEAD"],
                                cwd=str(repo_path), capture_output=True,
                                text=True, encoding="utf-8", errors="replace").stdout.strip()
    pr = fg.pull_request(slug, number)
    ledger.event("prcheck", pr=number, title=pr.title[:70], author=pr.author,
                 files=len(pr.files), plus=pr.additions, minus=pr.deletions)

    diff = fg.pr_diff(slug, number)
    requirements, source = gather_requirements(fg, slug, pr)
    ledger.event("prcheck", rubric=source)

    # Read the code as proposed, not as it stands on the base branch. Which is
    # a different operation for a GitHub PR than for a local branch, so the
    # forge owns it rather than this function assuming a remote exists.
    ok = fg.checkout_head(repo_path, slug, number)
    ledger.event("prcheck", checkout=pr.head or _local(number), ok=ok)

    result = ReviewResult(pr=pr, requirements_source=source, accepted=list(accepted or []))

    # 1. ground truth
    if test_cmd:
        ok, out = Workspace(repo_path, writable=False, test_cmd=test_cmd).run_tests(timeout=600)
        result.tests = {"ran": True, "ok": ok, "detail": _tail(out)}
        ledger.event("prcheck", tests="PASS" if ok else "FAIL", detail=result.tests["detail"])
    else:
        ledger.event("prcheck", tests="skipped",
                     detail="no test command given; pass --test-cmd to make this binding")

    # 2. deterministic
    result.signals = checks.scan(diff)
    ledger.event("prcheck", signals=len(result.signals),
                 blocking=sum(1 for s in result.signals if s.severity == "must_fix"))

    # 3. lenses, in parallel
    _stage(repo_path, pr, diff, requirements, result.signals)
    ws = Workspace(repo_path, writable=False)
    ws.pr_number = number
    with ThreadPoolExecutor(max_workers=len(LENSES)) as pool:
        futures = [pool.submit(_run_lens, lid, workspace=ws, provider=provider,
                               ledger=ledger, budget=budget, accepted=result.accepted)
                   for lid, _ in LENSES]
        raw = [f.result() for f in futures]

    # 4. triage
    seen: dict = {}
    result.findings += _signals_as_findings(result.signals, seen)
    for lens_id, findings, summary in raw:
        result.summaries[lens_id] = summary
        if findings is None:
            result.incomplete.append(lens_id)
            result.summaries[lens_id] = f"DID NOT COMPLETE ({summary}) - this area is unreviewed"
            ledger.event("lens", lens=lens_id, incomplete=summary)
            continue
        kept = _triage(findings, lens_id, seen)
        result.findings += kept
        ledger.event("lens", lens=lens_id, reported=len(findings), kept=len(kept),
                     summary=(summary or "")[:90])

    result.findings = [f for f in result.findings if not fixes.was_accepted(f, result.accepted)]

    # 5. verdict
    result.verdict = decide(result)
    result.usd, result.cost = ledger.usage.usd, ledger.usage.text
    result.body = render_review(result)
    ledger.event("verdict", verdict=result.verdict,
                 blockers=len(result.by("blocker")), important=len(result.by("important")),
                 nits=len(result.by("nit")))
    _cleanup(repo_path, restore_to=started_on)
    ledger.event("prcheck", restored=started_on or "(unknown)")
    return result


def _local(number: int) -> str:
    return f"factory/pr-{number}"


def _tail(out: str, n: int = 200) -> str:
    for line in reversed((out or "").strip().splitlines()):
        line = line.strip()
        if line and not line.startswith("...["):
            return line[:n]
    return "no output"


def _cleanup(repo: Path, restore_to: str = "") -> None:
    """Leave the working copy as we found it.

    The review moved it to the PR head and staged four files into it. Neither
    of those is ours to leave behind - the next command, or the human, expects
    the branch they were on.
    """
    d = repo / REVIEW_DIR
    if d.exists():
        for f in d.iterdir():
            f.unlink()
        d.rmdir()
    if restore_to:
        subprocess.run(["git", "checkout", "-q", restore_to],
                       cwd=str(repo), capture_output=True, text=True, encoding="utf-8", errors="replace")


# ---------------------------------------------------------------------------
VERDICT_LINE = {
    "request_changes": "**Changes requested.**",
    "comment": "**Comments, no blockers.**",
    "approve": "**Looks good.**",
}


def render_review(r: ReviewResult) -> str:
    L = ["## Automated PR review", ""]
    L.append(VERDICT_LINE[r.verdict])
    L.append("")

    if r.tests["ran"]:
        L.append(f"- Ground truth: tests **{'PASS' if r.tests['ok'] else 'FAIL'}** "
                 f"at the PR head - `{r.tests['detail']}`")
    else:
        L.append("- Ground truth: **not run** (no test command configured), so nothing here "
                 "is evidence that the code works.")
    L.append(f"- Rubric: {r.requirements_source}")
    L.append(f"- Deterministic scan: {len(r.signals)} signal(s). "
             f"Lenses: {', '.join(l for l, _ in LENSES)}.")
    L.append("")

    counts = {s: len(r.by(s)) for s in ("blocker", "important", "nit")}
    L.append(f"**{counts['blocker']} blocker · {counts['important']} important · "
             f"{counts['nit']} nit**")
    L.append("")

    for sev, heading in (("blocker", "Blockers"), ("important", "Should fix"),
                         ("nit", "Minor")):
        items = r.by(sev)
        if not items:
            continue
        L += [f"### {heading}", ""]
        for f in items:
            L.append(f"**{f.id} · `{f.location}`** — {f.claim}  ")
            L.append(f"<sub>{f.lens} · confidence: {f.confidence}</sub>")
            L.append("")
            L.append(f"> {f.failure_scenario}")
            if f.suggestion:
                L.append("")
                L.append(f"Suggested: {f.suggestion}")
            L.append("")

    if r.accepted:          # said out loud: silence here would look like a clean bill of health
        L += [f"<details><summary>Left as is by the owner ({len(r.accepted)})</summary>", "",
              *(f"- `{a['location']}` — {a['claim']} _({a['severity']})_" for a in r.accepted),
              "", "</details>", ""]

    if not r.findings and not r.accepted:
        L += ["No findings. Every lens reported clean and the deterministic scan "
              "found nothing.", ""]

    L += ["<details><summary>What each lens concluded</summary>", ""]
    for lens_id, question in LENSES:
        L.append(f"- **{lens_id}** ({question}) — {r.summaries.get(lens_id, 'no summary')}")
    L += ["", "</details>", "",
          f"<sub>minifactory PR check · {r.cost} · "
          f"{datetime.now(timezone.utc).strftime('%Y-%m-%d %H:%M UTC')}. "
          f"The verdict is computed from red tests and surviving blockers, not asked "
          f"of a model.</sub>"]
    return "\n".join(L)
