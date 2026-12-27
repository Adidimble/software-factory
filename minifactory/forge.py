"""The forge: everything that talks to GitHub.

Two implementations behind one interface.

  GitHubForge  - drives the `gh` CLI, which already holds the user's auth.
  DryRunForge  - records what would have happened and writes the artefacts to
                 the run directory. The default for anything that writes.

Why dry-run is the default: opening a pull request is an outward-facing,
hard-to-reverse act on someone's real account. The factory is built so that
every step up to the push is identical in both modes, and only the final
publish differs. You see the exact PR body before anything leaves the machine.
"""
from __future__ import annotations

import json
import os
import re
import subprocess
from dataclasses import dataclass, field
from pathlib import Path


from .worktree import git as worktree_git   # noqa: E402


class ForgeError(RuntimeError):
    pass


@dataclass
class Repo:
    slug: str                 # owner/name
    default_branch: str = "main"
    url: str = ""
    private: bool = True
    local: Path | None = None

    @property
    def owner(self) -> str:
        return self.slug.split("/")[0]

    @property
    def name(self) -> str:
        return self.slug.split("/")[-1]


@dataclass
class PullRequest:
    number: int
    title: str = ""
    body: str = ""
    head: str = ""
    base: str = ""
    author: str = ""
    url: str = ""
    state: str = "OPEN"
    files: list[str] = field(default_factory=list)
    additions: int = 0
    deletions: int = 0


ISSUE_REF = re.compile(r"\b(?:closes|fixes|resolves|refs?)\s+#(\d+)", re.I)
SPEC_BLOCK = re.compile(r"<!--\s*minifactory:spec\s*-->(.*?)<!--\s*/minifactory:spec\s*-->", re.S)


# ---------------------------------------------------------------------------
ACCOUNTS_FILE = Path(__file__).resolve().parents[1] / "accounts.json"


def allowed_accounts() -> list[str]:
    """The only GitHub accounts this factory may act as. Empty means any.

    A computer often holds a work login too, and `gh` quietly uses whichever is
    active. A file that cannot be read stops everything: guessing is the risk.
    """
    if not ACCOUNTS_FILE.exists():
        return []
    try:
        only = json.loads(ACCOUNTS_FILE.read_text(encoding="utf-8"))["only"]
        if not isinstance(only, list) or not all(isinstance(a, str) and a for a in only):
            raise ValueError
        return only
    except (OSError, ValueError, KeyError, TypeError):
        raise ForgeError(f'{ACCOUNTS_FILE.name} must look like {{"only": ["account-name"]}}')


class GitHubForge:
    """Thin wrapper over `gh`. No new dependencies, and it inherits the user's
    existing login rather than asking for a token."""

    #: git asks `gh` for credentials, so a push uses the same account as the API
    #: calls. The system credential manager may hold a different one.
    GIT_AUTH = ["-c", "credential.helper=", "-c", "credential.helper=!gh auth git-credential"]

    def __init__(self, ledger=None, account: str = ""):
        self.ledger = ledger
        # Pinning beats `gh auth switch`, which is global: another window
        # switching accounts mid-run would redirect this run's push.
        self.account = account or os.environ.get("MINIFACTORY_GH_ACCOUNT", "")
        allowed = allowed_accounts()
        if allowed:
            self.account = self.account or allowed[0]
            if self.account.lower() not in {a.lower() for a in allowed}:
                raise ForgeError(f"{self.account} may not be used here. "
                                 f"{ACCOUNTS_FILE.name} allows only {', '.join(allowed)}.")
        if not self._which("gh"):
            raise ForgeError(
                "the GitHub CLI is not installed.\n"
                "  install: https://cli.github.com    then: gh auth login"
            )
        out = self._gh("auth", "status", check=False)
        if "Logged in" not in out:
            raise ForgeError("gh is installed but not logged in. Run: gh auth login")

    @staticmethod
    def _which(exe: str) -> bool:
        return subprocess.run(["where" if __import__("os").name == "nt" else "which", exe],
                              capture_output=True).returncode == 0

    def _env(self) -> dict:
        """The token is read per call and never stored: it can expire mid-run."""
        env = dict(os.environ)
        if self.account:
            p = subprocess.run(["gh", "auth", "token", "--user", self.account],
                               capture_output=True, text=True, encoding="utf-8", errors="replace")
            if p.returncode != 0 or not p.stdout.strip():
                raise ForgeError(f"{self.account} is not signed in to gh. Run: gh auth login")
            env["GH_TOKEN"] = p.stdout.strip()
        return env

    def _git(self, cwd, *args: str, auth: bool = False, timeout: int = 300):
        return subprocess.run(["git", *(self.GIT_AUTH if auth else []), *args], cwd=str(cwd),
                              capture_output=True, text=True, encoding="utf-8",
                              errors="replace", timeout=timeout,
                              env=self._env() if auth else None)

    def _gh(self, *args: str, check: bool = True, stdin: str = "") -> str:
        proc = subprocess.run(["gh", *args], capture_output=True, text=True, encoding="utf-8", errors="replace",
                              input=stdin or None, timeout=180, env=self._env())
        if check and proc.returncode != 0:
            raise ForgeError(f"gh {' '.join(args[:3])} failed:\n{proc.stderr.strip()[:600]}")
        return (proc.stdout or "") + (proc.stderr or "" if not check else "")

    def _event(self, kind: str, **kw):
        if self.ledger:
            self.ledger.event(kind, **kw)

    # -- read ---------------------------------------------------------------
    def whoami(self) -> str:
        return self._gh("api", "user", "--jq", ".login").strip()

    def repo(self, slug: str) -> Repo:
        raw = self._gh("repo", "view", slug, "--json",
                       "name,owner,defaultBranchRef,isPrivate,url")
        d = json.loads(raw)
        return Repo(slug=f"{d['owner']['login']}/{d['name']}",
                    default_branch=(d.get("defaultBranchRef") or {}).get("name") or "main",
                    url=d.get("url", ""), private=bool(d.get("isPrivate")))

    def clone(self, slug: str, dest: Path) -> Path:
        dest = Path(dest)
        if (dest / ".git").exists():
            p = self._git(dest, "fetch", "--prune", "-q", "origin", auth=True)
            if p.returncode != 0:
                raise ForgeError(f"could not update the local copy:\n{p.stderr.strip()[:400]}")
            self._event("forge", action="clone", repo=slug, detail="already present; fetched")
            return dest
        dest.parent.mkdir(parents=True, exist_ok=True)
        self._gh("repo", "clone", slug, str(dest))
        self._identity(dest)
        self._event("forge", action="clone", repo=slug, into=str(dest))
        return dest

    def _identity(self, dest: Path) -> None:
        """Commit as the GitHub account, with its private address. The global
        git identity may be a work email that has no business in this repo."""
        try:
            me = json.loads(self._gh("api", "user"))
            self._git(dest, "config", "user.name", me["login"])
            self._git(dest, "config", "user.email",
                      f"{me['id']}+{me['login']}@users.noreply.github.com")
        except (ForgeError, KeyError, ValueError):
            pass

    def refresh(self, dest: Path, base: str) -> None:
        """Start from what is on GitHub now, never from a stale local copy.
        Refuses rather than discard anything only this machine has."""
        if self._git(dest, "status", "--porcelain").stdout.strip():
            raise ForgeError(f"{dest} has uncommitted changes; commit or move them first")
        remote = f"origin/{base}"
        if self._git(dest, "rev-parse", "--verify", "-q", remote).returncode != 0:
            return                                       # empty repository
        ahead = self._git(dest, "rev-list", "--count", f"{remote}..refs/heads/{base}")
        if ahead.returncode == 0 and ahead.stdout.strip() not in ("", "0"):
            raise ForgeError(f"local branch {base} has {ahead.stdout.strip()} commit(s) that are "
                             f"not on GitHub; push or move them first")
        p = self._git(dest, "checkout", "-q", "-B", base, remote)
        if p.returncode != 0:
            raise ForgeError(f"could not check out {base}:\n{p.stderr.strip()[:400]}")

    def pull_request(self, slug: str, number: int) -> PullRequest:
        raw = self._gh("pr", "view", str(number), "--repo", slug, "--json",
                       "number,title,body,headRefName,baseRefName,author,url,state,"
                       "files,additions,deletions")
        d = json.loads(raw)
        return PullRequest(
            number=d["number"], title=d.get("title", ""), body=d.get("body") or "",
            head=d.get("headRefName", ""), base=d.get("baseRefName", ""),
            author=(d.get("author") or {}).get("login", ""), url=d.get("url", ""),
            state=d.get("state", "OPEN"),
            files=[f["path"] for f in d.get("files", [])],
            additions=d.get("additions", 0), deletions=d.get("deletions", 0),
        )

    def pr_diff(self, slug: str, number: int) -> str:
        return self._gh("pr", "diff", str(number), "--repo", slug)

    def issue_body(self, slug: str, number: int) -> str:
        try:
            raw = self._gh("issue", "view", str(number), "--repo", slug,
                           "--json", "title,body")
            d = json.loads(raw)
            return f"### Issue #{number}: {d.get('title','')}\n\n{d.get('body') or ''}"
        except ForgeError:
            return ""

    def checkout_head(self, repo_path: Path, slug: str, number: int) -> bool:
        """Put the working tree at the code as proposed, not as it is on main."""
        local = f"factory/pr-{number}"
        self._git(repo_path, "fetch", "origin", f"pull/{number}/head:{local}", "-f", auth=True)
        co = subprocess.run(["git", "checkout", "-q", local],
                            cwd=str(repo_path), capture_output=True, text=True, encoding="utf-8", errors="replace")
        return co.returncode == 0

    def checks(self, slug: str, number: int) -> str:
        return self._gh("pr", "checks", str(number), "--repo", slug, check=False)[:4000]

    # -- write --------------------------------------------------------------
    def create_repo(self, slug: str, private: bool, description: str) -> Repo:
        self._gh("repo", "create", slug, "--private" if private else "--public",
                 "--description", description[:300])
        self._event("forge", action="create_repo", repo=slug, private=private)
        return self.repo(slug)

    def push(self, local: Path, branch: str, remote: str = "origin") -> None:
        proc = self._git(local, "push", "-u", remote, branch, auth=True)
        if proc.returncode != 0:
            raise ForgeError(f"git push failed:\n{proc.stderr.strip()[:600]}")
        self._event("forge", action="push", branch=branch)

    def open_pr(self, slug: str, head: str, base: str, title: str, body: str) -> PullRequest:
        out = self._gh("pr", "create", "--repo", slug, "--head", head, "--base", base,
                       "--title", title[:250], "--body-file", "-", stdin=body)
        m = re.search(r"https://\S+/pull/(\d+)", out)
        if not m:
            raise ForgeError(f"could not read a PR url from gh output:\n{out[:400]}")
        self._event("forge", action="open_pr", url=m.group(0))
        return self.pull_request(slug, int(m.group(1)))

    def update_pr(self, slug: str, number: int, body: str) -> None:
        """Replace the description only. The title may have been edited by a person."""
        self._gh("api", "-X", "PATCH", f"repos/{slug}/pulls/{number}", "--input", "-",
                 stdin=json.dumps({"body": body}))
        self._event("forge", action="update_pr", pr=number)

    def catch_up(self, dest: Path, branch: str) -> None:
        """Include what others pushed to our branch. Refuses if the two diverged."""
        remote = f"origin/{branch}"
        p = self._git(dest, "fetch", "-q", "origin", f"+refs/heads/{branch}:refs/remotes/{remote}", auth=True)
        if p.returncode != 0:
            raise ForgeError(f"could not read {branch} from GitHub:\n{p.stderr.strip()[:400]}")
        inside = lambda a, b: self._git(dest, "merge-base", "--is-ancestor", a, b).returncode == 0
        if inside(remote, f"refs/heads/{branch}"):
            return
        if not inside(f"refs/heads/{branch}", remote):
            raise ForgeError(f"{branch} has different commits here and on GitHub; combine them first")
        for args in (("checkout", "-q", branch), ("merge", "-q", "--ff-only", remote)):
            p = self._git(dest, *args)
            if p.returncode != 0:
                raise ForgeError(f"could not update {branch}:\n{p.stderr.strip()[:400]}")

    def post_review(self, slug: str, number: int, event: str, body: str) -> str:
        flag = {"approve": "--approve", "request_changes": "--request-changes",
                "comment": "--comment"}[event]
        # A review on your own PR is rejected by GitHub, so fall back to a comment.
        try:
            self._gh("pr", "review", str(number), "--repo", slug, flag, "--body-file", "-",
                     stdin=body)
            self._event("forge", action="review", pr=number, verdict=event)
            return event
        except ForgeError as exc:
            if "own pull request" not in str(exc).lower():
                raise
            self._gh("pr", "comment", str(number), "--repo", slug, "--body-file", "-", stdin=body)
            self._event("forge", action="comment", pr=number, verdict=event,
                        detail="posted as a comment: GitHub forbids reviewing your own PR")
            return f"{event} (as comment)"


# ---------------------------------------------------------------------------
class DryRunForge:
    """Reads for real; writes to disk and to the ledger, never to GitHub."""

    def __init__(self, ledger=None, out_dir: Path | None = None, real: GitHubForge | None = None):
        self.ledger = ledger
        self.out = Path(out_dir) if out_dir else Path(".")
        self.real = real
        self.actions: list[dict] = []

    def _event(self, kind: str, **kw):
        if self.ledger:
            self.ledger.event(kind, **kw)

    def _record(self, action: str, **kw):
        self.actions.append({"action": action, **kw})
        self._event("forge", dry_run=True, action=action,
                    **{k: str(v)[:70] for k, v in kw.items() if k != "body"})

    # reads delegate to the real client when there is one
    def whoami(self):
        return self.real.whoami() if self.real else "dry-run-user"

    def repo(self, slug: str) -> Repo:
        return self.real.repo(slug) if self.real else Repo(slug=slug, default_branch="main")

    def clone(self, slug: str, dest: Path) -> Path:
        if self.real:
            return self.real.clone(slug, dest)
        raise ForgeError("cannot clone without GitHub access")

    def refresh(self, dest: Path, base: str) -> None:
        if self.real:
            self.real.refresh(dest, base)

    def pull_request(self, slug: str, number: int) -> PullRequest:
        if self.real:
            return self.real.pull_request(slug, number)
        raise ForgeError("cannot read a pull request without GitHub access")

    def pr_diff(self, slug, number):
        return self.real.pr_diff(slug, number) if self.real else ""

    def issue_body(self, slug, number):
        return self.real.issue_body(slug, number) if self.real else ""

    def checkout_head(self, repo_path: Path, slug: str, number: int) -> bool:
        return self.real.checkout_head(repo_path, slug, number)

    def checks(self, slug, number):
        return self.real.checks(slug, number) if self.real else "(dry run)"

    # writes are recorded only
    def create_repo(self, slug: str, private: bool, description: str) -> Repo:
        self._record("create_repo", repo=slug, private=private)
        return Repo(slug=slug, default_branch="main", private=private,
                    url=f"https://github.com/{slug}")

    def push(self, local: Path, branch: str, remote: str = "origin") -> None:
        self._record("push", branch=branch, local=str(local))

    def open_pr(self, slug, head, base, title, body) -> PullRequest:
        path = self.out / "pull_request.md"
        path.write_text(f"# {title}\n\nhead: {head} -> base: {base}\n\n---\n\n{body}",
                        encoding="utf-8")
        self._record("open_pr", repo=slug, head=head, base=base, title=title,
                     written_to=str(path))
        return PullRequest(number=0, title=title, body=body, head=head, base=base,
                           url="(dry run - no pull request was opened)")

    def post_review(self, slug, number, event, body) -> str:
        path = self.out / f"pr_review_{number}.md"
        path.write_text(body, encoding="utf-8")
        self._record("review", pr=number, verdict=event, written_to=str(path))
        return f"{event} (dry run)"


class LocalForge:
    """A pull request that exists only on this machine.

    The point of this class is that the PR check agent should be exercisable
    without opening anything on GitHub. A branch, a base, and the body the
    factory would have posted are everything the checker actually needs - so a
    dry run can still be put through the full review, deterministic scan and
    ground-truth tests included. What you see offline is what the real PR gets.
    """

    def __init__(self, repo_local: Path, base: str, head: str, title: str, body: str,
                 ledger=None, out_dir: Path | None = None):
        self.repo_local, self.base, self.head = Path(repo_local), base, head
        self.title, self.body = title, body
        self.ledger, self.out = ledger, Path(out_dir or ".")
        self.dry_run = True

    def _git(self, *args: str) -> str:
        r = subprocess.run(["git", *args], cwd=str(self.repo_local),
                           capture_output=True, text=True, encoding="utf-8", errors="replace")
        return r.stdout

    def whoami(self) -> str:
        return "local"

    def repo(self, slug: str) -> Repo:
        return Repo(slug=slug, default_branch=self.base, local=self.repo_local)

    def clone(self, slug: str, dest: Path) -> Path:
        return self.repo_local

    def pull_request(self, slug: str, number: int) -> PullRequest:
        stat = self._git("diff", "--numstat", f"{self.base}..{self.head}").splitlines()
        files, plus, minus = [], 0, 0
        for line in stat:
            parts = line.split("\t")
            if len(parts) == 3:
                files.append(parts[2])
                plus += int(parts[0]) if parts[0].isdigit() else 0
                minus += int(parts[1]) if parts[1].isdigit() else 0
        return PullRequest(number=number, title=self.title, body=self.body,
                           head=self.head, base=self.base, author="minifactory",
                           url=f"local:{self.repo_local.name}#{number}", files=files,
                           additions=plus, deletions=minus)

    def pr_diff(self, slug: str, number: int) -> str:
        return self._git("diff", f"{self.base}..{self.head}")

    def checkout_head(self, repo_path: Path, slug: str, number: int) -> bool:
        r = subprocess.run(["git", "checkout", "-q", self.head],
                           cwd=str(repo_path), capture_output=True, text=True, encoding="utf-8", errors="replace")
        return r.returncode == 0

    def issue_body(self, slug, number):
        return ""

    def checks(self, slug, number):
        return ""

    def post_review(self, slug, number, event, body) -> str:
        path = self.out / f"pr_review_{number}.md"
        path.write_text(body, encoding="utf-8")
        if self.ledger:
            self.ledger.event("forge", local=True, action="review", verdict=event,
                              written_to=str(path))
        return f"{event} (local - written to {path.name})"


def make_forge(*, live: bool, ledger=None, out_dir: Path | None = None):
    """Live writes require an explicit opt-in. Reads work either way."""
    try:
        real = GitHubForge(ledger=ledger)
    except ForgeError:
        if live:
            raise                   # it says which account is missing, and why
        real = None
    if live:
        return real
    return DryRunForge(ledger=ledger, out_dir=out_dir, real=real)


# -- helpers used by the PR checker -----------------------------------------
def linked_issues(body: str) -> list[int]:
    return sorted({int(n) for n in ISSUE_REF.findall(body or "")})


def embedded_spec(body: str) -> str:
    m = SPEC_BLOCK.search(body or "")
    return m.group(1).strip() if m else ""
