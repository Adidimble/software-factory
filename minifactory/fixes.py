"""Turning PR check findings back into work.

The owner ticks findings; each becomes a `must_fix` row in the triage log. From
there nothing is new: the gate refuses to finish while one is open, a coder is
sent, and a separate verifier - not the coder - closes it against the code.

Two decisions worth knowing about:

- What the owner leaves unticked is recorded as accepted and not raised again,
  or the loop would never end. A blocker is the exception: it can be left, but
  never silenced.
- A round can fail, and the version before it may have been good enough to
  publish. So every round starts with a snapshot, and `undo` goes back to it.
"""
from __future__ import annotations

import json
import shutil
from pathlib import Path

from . import worktree
from .state import RunState

SNAPSHOT = "before_fix"
PENDING = "update.json"         # the pull request is open and has not got the latest fixes
FILES = ("state.json", "result.json", "pull_request.md", "pr_review.json", PENDING)


class FixError(RuntimeError):
    pass


def branch(run_id: str) -> str:
    return f"factory/int-{run_id}"


def begin(run_dir: Path, state: RunState, repo: Path, ids: list[str], note: str = "") -> list:
    """Record what to fix. Changes nothing unless the whole request is valid."""
    try:
        review = json.loads((run_dir / "pr_review.json").read_text(encoding="utf-8"))
    except FileNotFoundError:
        raise FixError("there is no PR check to take findings from")
    by_id = {f["id"]: f for f in review["findings"]}
    unknown = [i for i in ids if i not in by_id]
    if unknown:
        raise FixError(f"not in the PR check: {', '.join(unknown)}")
    if not ids and not note:
        raise FixError("nothing was chosen to fix")

    snapshot(run_dir, repo, state.run_id)
    wanted = []
    for i in ids:
        f = by_id[i]
        evidence = f["failure_scenario"] + (f"\nSuggested: {f['suggestion']}" if f.get("suggestion") else "")
        wanted.append(state.require_fix(f"pr:{f['lens']}", f["location"], f["claim"], evidence))
    if note:
        wanted.append(state.require_fix("owner", "wherever it applies", note,
                                        "The owner asked for this after reading the PR check."))
    picked = {_key(by_id[i]) for i in ids}
    kept = [a for a in state.accepted if _key(a) not in picked]
    seen = {_key(a) for a in kept}
    kept += [f for i, f in by_id.items()
             if i not in ids and f["severity"] != "blocker" and _key(f) not in seen]
    state.accepted = kept
    state.fix_rounds += 1
    state.notes.append(
        f"FIX ROUND {state.fix_rounds}: the owner read the PR check and asked for "
        f"{', '.join(f.id for f in wanted)} to be fixed. Fix these and nothing else. The acceptance "
        f"suite stays frozen: when a finding is about a weak or missing test, have a coder put a "
        f"test that would catch it in a NEW file beside the existing tests.")
    state.save(run_dir / "state.json")
    return wanted


def _key(f: dict) -> tuple:
    return f["location"], f["claim"], f.get("failure_scenario", "")


def was_accepted(finding, accepted: list[dict]) -> bool:
    """The same thing again, allowing for lines that moved.

    The scenario is part of the match for scan results, whose claim is only a
    label: accepting one added dependency must not accept the next one."""
    for a in accepted:
        same = (a["location"].split(":")[0], a["claim"]) == (finding.location.split(":")[0], finding.claim)
        if same and (finding.source != "scan" or a.get("failure_scenario") == finding.failure_scenario):
            return finding.severity != "blocker"
    return False


# ---------------------------------------------------------------------------
def snapshot(run_dir: Path, repo: Path, run_id: str) -> None:
    tmp, dest = run_dir / f"{SNAPSHOT}.tmp", run_dir / SNAPSHOT
    shutil.rmtree(tmp, ignore_errors=True)
    tmp.mkdir()
    for f in [run_dir / n for n in FILES] + list(run_dir.glob("pr_review_*.md")):
        if f.exists():
            shutil.copy2(f, tmp / f.name)
    (tmp / "rev").write_text(worktree.git(repo, "rev-parse", f"refs/heads/{branch(run_id)}"),
                             encoding="utf-8")
    shutil.rmtree(dest, ignore_errors=True)
    tmp.rename(dest)


def forget(run_dir: Path) -> None:
    """Once the fixes are on GitHub there is no going back to before them."""
    shutil.rmtree(run_dir / SNAPSHOT, ignore_errors=True)


def undo(run_dir: Path, repo: Path, run_id: str) -> str:
    """Back to the version before the last round. The undone commits stay on a
    branch of their own, so this loses nothing."""
    snap = run_dir / SNAPSHOT
    if not (snap / "rev").exists():
        raise FixError("there is no earlier version to go back to")
    rev, head = (snap / "rev").read_text(encoding="utf-8").strip(), branch(run_id)
    if worktree.git(repo, "status", "--porcelain", check=False):
        raise FixError(f"{repo} has uncommitted changes; commit or move them first")
    now = worktree.git(repo, "rev-parse", f"refs/heads/{head}")
    if now != rev:
        worktree.git(repo, "branch", "-f", f"factory/undone-{run_id}-{now[:8]}", now)
        if worktree.current_branch(repo) == head:
            worktree.git(repo, "reset", "-q", "--hard", rev)
        else:
            worktree.git(repo, "branch", "-f", head, rev)
    for f in [run_dir / n for n in FILES] + list(run_dir.glob("pr_review_*.md")):
        f.unlink(missing_ok=True)
    for f in snap.iterdir():
        if f.name != "rev":
            shutil.copy2(f, run_dir / f.name)
    forget(run_dir)
    return rev
