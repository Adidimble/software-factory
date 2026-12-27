"""Isolation and integration.

Each coder task gets its own git worktree on its own branch. That is the easy
half, and every open-source factory does it.

The hard half is integration, which nobody has solved: N individually-correct
diffs do not necessarily compose. We do not pretend otherwise. We merge each
task branch into a per-run integration branch and, when the merge conflicts, we
abort it and report `integration_conflict` as a first-class task failure the
orchestrator must handle - rather than silently producing a broken tree.

Every branch is namespaced by run id, so two runs never collide and a finished
run leaves the repo on the branch it started on.
"""
from __future__ import annotations

import subprocess
from pathlib import Path


#: Names the AI on every commit. The command line sets it from the chosen AI.
credit = ""


class GitError(RuntimeError):
    pass


def git(repo: Path, *args: str, check: bool = True) -> str:
    proc = subprocess.run(["git", *args], cwd=str(repo), capture_output=True, text=True, encoding="utf-8", errors="replace")
    if check and proc.returncode != 0:
        raise GitError(f"git {' '.join(args)} failed:\n{proc.stderr.strip()}")
    return (proc.stdout or "").strip()


def current_branch(repo: Path) -> str:
    return git(repo, "rev-parse", "--abbrev-ref", "HEAD", check=False) or "HEAD"


def ensure_repo(repo: Path, integration: str) -> tuple[str, str]:
    """Make `repo` a git repo with a commit, and cut a fresh integration branch.

    Returns (baseline_rev, original_branch). The baseline is what every diff and
    every review is measured against.
    """
    repo.mkdir(parents=True, exist_ok=True)
    if not (repo / ".git").exists():
        git(repo, "init", "-q")
        # A project the factory created is committed as the factory. Inheriting
        # the global identity would publish the operator's (often work) email.
        git(repo, "config", "user.email", "factory@localhost")
        git(repo, "config", "user.name", "minifactory")
    # A clone inherits the human's global identity; a fresh `git init` in a
    # container may have none at all, and then every commit below fails.
    if not git(repo, "config", "user.email", check=False):
        git(repo, "config", "user.email", "factory@localhost")
    if not git(repo, "config", "user.name", check=False):
        git(repo, "config", "user.name", "minifactory")
    if not git(repo, "rev-parse", "--verify", "HEAD", check=False):
        if not any(c.name != ".git" for c in repo.iterdir()):
            (repo / ".gitkeep").touch()   # only to make an empty repo committable
        git(repo, "add", "-A")
        git(repo, "commit", "-q", "-m", "factory: initial commit")
    if git(repo, "status", "--porcelain", check=False):
        git(repo, "add", "-A")
        git(repo, "commit", "-q", "-m", "factory: snapshot of uncommitted work")

    original = current_branch(repo)
    baseline = git(repo, "rev-parse", "HEAD")
    git(repo, "branch", "-f", integration, baseline)
    return baseline, original


def create_worktree(repo: Path, task_id: str, base: str, run_id: str) -> tuple[Path, str]:
    branch = f"factory/{run_id}/{task_id}"
    wt = repo.parent / f".factory-wt-{repo.name}-{run_id}-{task_id}"
    git(repo, "worktree", "prune", check=False)
    if wt.exists():
        remove_worktree(repo, wt, branch)
    git(repo, "branch", "-D", branch, check=False)
    git(repo, "worktree", "add", "-q", "-b", branch, str(wt), base)
    return wt, branch


def commit_all(wt: Path, message: str) -> bool:
    git(wt, "add", "-A")
    # Ask after staging, not before: a file rewritten with the same content but
    # other line endings looks modified until git normalises it.
    if not git(wt, "diff", "--cached", "--name-only", check=False):
        return False
    git(wt, "commit", "-q", "-m", message + credit)
    return True


def remove_worktree(repo: Path, wt: Path, branch: str = "") -> None:
    subprocess.run(["git", "worktree", "remove", "--force", str(wt)],
                   cwd=str(repo), capture_output=True, text=True, encoding="utf-8", errors="replace")
    git(repo, "worktree", "prune", check=False)


def integrate(repo: Path, branch: str, integration: str) -> tuple[bool, str]:
    """Merge a task branch into the integration branch. Honest about conflicts."""
    git(repo, "checkout", "-q", integration)
    proc = subprocess.run(
        ["git", "merge", "--no-ff", "-m", f"factory: integrate {branch}{credit}", branch],
        cwd=str(repo), capture_output=True, text=True, encoding="utf-8", errors="replace",
    )
    if proc.returncode != 0:
        conflicts = git(repo, "diff", "--name-only", "--diff-filter=U", check=False)
        subprocess.run(["git", "merge", "--abort"], cwd=str(repo), capture_output=True, text=True, encoding="utf-8", errors="replace")
        return False, f"integration_conflict in: {conflicts or 'unknown files'}"
    return True, "merged"


def stage_diff(repo: Path, baseline: str, integration: str, out_path: Path) -> int:
    """Write the diff of the integration branch vs the baseline to a file.

    Review lenses are handed this PATH, never the diff text. Pasting an N-line
    diff into L prompts costs N*L tokens and tempts the model to review its own
    summary of the change instead of the change.
    """
    diff = git(repo, "diff", f"{baseline}..{integration}", check=False)
    out_path.write_text(diff, encoding="utf-8")
    return len(diff.splitlines())


def restore(repo: Path, original_branch: str) -> tuple[bool, str]:
    """Leave the user's repo where we found it.

    Never forced: if the working tree has changes a checkout would destroy, we
    stay put and say so. A factory that silently discards a human's uncommitted
    work has failed at something more important than its task.
    """
    if not original_branch or original_branch == "HEAD":
        return False, "no original branch recorded"
    proc = subprocess.run(["git", "checkout", "-q", original_branch],
                          cwd=str(repo), capture_output=True, text=True, encoding="utf-8", errors="replace")
    if proc.returncode != 0:
        msg = (proc.stderr or "checkout refused").strip().splitlines()
        return False, msg[0] if msg else "checkout refused"
    return True, original_branch
