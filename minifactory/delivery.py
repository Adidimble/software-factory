"""Turning a finished run into a pull request.

The PR body is not a courtesy. It carries the spec, the stated requirements
with their coverage, and every assumption the factory had to make - inside a
machine-readable block. That is what the PR check agent later reviews against,
so the loop closes: the thing that was promised is the thing that is checked.

A reviewer who reads nothing else should still learn, in ten seconds, what was
asked, what was assumed on their behalf, and what proves it works.
"""
from __future__ import annotations

import re
from pathlib import Path

from . import forge, worktree

# Gate details quote real tracebacks, which on Windows carry the whole absolute
# path of the machine that ran the build. That is noise in a pull request and it
# leaks a local directory layout to everyone who can read the repo.
_PATHY = re.compile(r"(?:[A-Za-z]:)?[\\/][^\s\"']*[\\/]([\w.\-]+\.py)")


def _clean(text: str) -> str:
    return _PATHY.sub(r"\1", text or "")


SPEC_OPEN = "<!-- minifactory:spec -->"
SPEC_CLOSE = "<!-- /minifactory:spec -->"


def pr_title(state) -> str:
    first = (state.intent or "change").strip().splitlines()[0]
    spec_title = re.match(r"# Spec: (.+)", getattr(state, "spec", "") or "")
    if len(first) > 68 and spec_title:      # a long prompt makes a poor title
        first = spec_title.group(1).strip()
    if len(first) > 68:
        first = first[:65].rstrip() + "..."
    return first[0].upper() + first[1:] if first else "Automated change"


def _quoted(intent: str, issue: int) -> str:
    """The request, as inert text.

    It may have been copied from an issue that anyone could write. Hidden
    markers could pose as our spec block, which the PR check trusts, and a
    stray "closes #n" would close that issue on merge.
    """
    text = _unlinked(intent.strip().replace("<!--", "&lt;!--"), issue)
    return "\n".join(f"> {line}".rstrip() for line in text.splitlines())


def _unlinked(text: str, issue: int) -> str:
    """Break issue references in text that came from an issue. A zero-width
    space keeps them readable but stops GitHub from acting on them."""
    return re.sub(r"(#|/issues/)(?=\d)", "\\1\u200b", text) if issue else text


def pr_body(state, result: dict, run_dir: Path, issue: int = 0) -> str:
    L: list[str] = []
    L += [f"Closes #{issue}", ""] if issue else []
    L += ["## What was asked", "", _quoted(state.intent, issue), ""]

    verdict = {"done": "All gates passed.",
               "needs_human": "All gates passed; held for human approval.",
               "blocked": "Blocked before completion.",
               "budget_exhausted": "Stopped at a budget limit.",
               "failed": "Failed."}.get(result["status"], result["status"])
    L += [f"**{verdict}**", ""]

    L += ["| gate | | |", "|---|---|---|"]
    for g in result.get("gates", []):
        L.append(f"| {g['gate']} | {'PASS' if g['pass'] else 'FAIL'} | {_clean(g['detail'])} |")
    L.append("")

    if state.requirements:
        L += ["## What you asked for, and where it is", "",
              "Quoted from the request verbatim. A gate refuses the run if any of "
              "these has no acceptance criterion covering it.", ""]
        for r in state.requirements:
            cov = ", ".join(r.covered_by) or "**UNCOVERED**"
            quote = r.quote.replace("<!--", "&lt;!--")
            L.append(f"- **{r.id}** \"{quote}\" → {cov}")
        L.append("")
    else:
        L += ["## What you asked for", "",
              "The request named no specifics, so everything below the line is "
              "convention the factory supplied. Read the assumptions.", ""]

    if state.assumptions:
        L += ["## Assumptions the factory made for you", "",
              "Each is a decision, not an apology. Veto any of them in a comment "
              "and the run can be repeated with it reversed.", ""]
        for a in state.assumptions:
            mark = " **(load-bearing)**" if a.load_bearing else ""
            L.append(f"- **{a.id}**{mark} {a.claim}")
            L.append(f"  <sub>because {a.because}</sub>")
        L.append("")

    if state.questions:
        L += ["<details><summary>Open questions, answered by default</summary>", ""]
        for q in state.questions:
            L.append(f"- **{q.id}** {q.question} → _{q.answer or q.default_taken}_")
        L += ["", "</details>", ""]

    L += ["## How this was built", "",
          f"- mode `{state.mode}` · archetype `{state.archetype}` · stack `{state.stack}`",
          f"- The acceptance suite was written from the spec **before** any "
          f"implementation existed, by a different agent, and then frozen: "
          f"`{', '.join(state.acceptance_files) or 'n/a'}`",
          f"- Red-first proof: the suite failed against unimplemented stubs "
          f"(`{_clean(state.red_proof.get('detail', 'n/a'))}`), which is what makes a green "
          f"run afterwards mean something",
          f"- Cost {result.get('cost') or '$%.3f' % result.get('usd', 0)} in {result.get('elapsed_s', 0)}s",
          ""]

    if state.findings:
        L += ["<details><summary>Build-time review findings</summary>", ""]
        for f in state.findings:
            L.append(f"- `{f.location}` — {f.claim} _({f.verdict}{', fixed' if f.status == 'fixed' else ''}, {f.lens})_")
        L += ["", "</details>", ""]

    # Machine-readable rubric for the PR check agent.
    L += ["---", "", SPEC_OPEN, "", state.spec.strip(), "", SPEC_CLOSE, "",
          f"<sub>Generated by minifactory · run `{state.run_id}`. "
          f"Review artefacts: `{run_dir.name}/`.</sub>", "",
          result.get("made_with", "")]
    head, rest = (L[:2], L[2:]) if issue else ([], L)
    return "\n".join([*head, _unlinked("\n".join(rest), issue)])


def publish(*, state, result: dict, run_dir: Path, repo_local: Path, slug: str,
            base: str, fg, ledger, seed_base: bool = False,
            issue: int = 0) -> forge.PullRequest:
    """Push the integration branch and open the PR.

    `seed_base` is for a repository this run created: GitHub has no branches at
    all yet, so there is nothing to open a pull request *against*. We push the
    pre-factory baseline as the base branch first. The PR then shows exactly the
    factory's work as the diff, rather than the whole repository as one blob.
    """
    branch = f"factory/int-{state.run_id}"
    was_on = worktree.current_branch(repo_local)
    if seed_base:
        worktree.git(repo_local, "checkout", "-q", "-B", base, state.baseline_rev)
        fg.push(repo_local, base)
        ledger.event("delivery", seeded_base=base, at=state.baseline_rev[:8])
    worktree.git(repo_local, "checkout", "-q", branch)
    fg.push(repo_local, branch)
    pr = fg.open_pr(slug=slug, head=branch, base=base,
                    title=_unlinked(pr_title(state), issue), body=pr_body(state, result, run_dir, issue))
    (run_dir / "pull_request.md").write_text(
        f"# {pr.title}\n\n{pr.url}\n\n---\n\n{pr.body}", encoding="utf-8")
    ledger.event("delivery", pr=pr.number, url=pr.url, branch=branch, base=base)
    # Put the clone back where the run left it. Pushing a branch is no reason
    # to leave somebody checked out on it.
    if was_on and was_on != branch:
        worktree.git(repo_local, "checkout", "-q", was_on, check=False)
    return pr
