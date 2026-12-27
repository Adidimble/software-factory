"""The web interface: a thin, local layer over the same commands you can type.

The server starts `minifactory` processes and reads what they write to runs/.
It holds no run state of its own, so closing the browser or restarting this
server never affects work in progress.

It can start paid model work and write to GitHub, so it only listens on this
computer, checks the Host header (which defeats DNS rebinding), and requires a
per-session token that other websites cannot read.
"""
from __future__ import annotations

import json
import os
import re
import secrets
import subprocess
import sys
import threading
import time
import webbrowser
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from .. import ais, fixes, forge, knowledge, locks

STATIC = Path(__file__).parent / "static"
PACKAGE_ROOT = Path(__file__).resolve().parents[2]
SLUG = re.compile(r"^[A-Za-z0-9][A-Za-z0-9-]{0,38}/(?!\.{1,2}$)[A-Za-z0-9._-]{1,100}$")
RUN_ID = re.compile(r"^[A-Za-z0-9-]{1,40}$")
MAX_PARALLEL = 2
CHANGES = "Changes requested after reading the first spec:"
MAX_BUDGET = 200.0
MAX_CALLS = 5000
MAX_DIFF = 600_000
MAX_BODY = 100_000


class Bad(ValueError):
    """The request is wrong in a way worth explaining to the person."""


def read_json(path: Path, default=None):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return default


def read_text(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""


# ---------------------------------------------------------------------------
# GitHub, as each signed-in account
# ---------------------------------------------------------------------------
class GitHub:
    def __init__(self):
        self.cache: dict = {}
        self.loading: set = set()

    def _cached(self, key, ttl, fn):
        hit = self.cache.get(key)
        if hit and time.time() - hit[0] < ttl:
            return hit[1]
        value = fn()
        self.cache[key] = (time.time(), value)
        return value

    def accounts(self) -> list[dict]:
        def load():
            try:
                p = subprocess.run(["gh", "auth", "status", "--json", "hosts"], capture_output=True,
                                   text=True, encoding="utf-8", errors="replace", timeout=30)
                hosts = json.loads(p.stdout or "{}").get("hosts", {})
            except (OSError, ValueError, subprocess.TimeoutExpired):
                return []
            only = {a.lower() for a in forge.allowed_accounts()}
            return [{"login": a["login"], "active": a.get("active", False)}
                    for a in hosts.get("github.com", []) if a.get("state") == "success"
                    and (not only or a["login"].lower() in only)]
        return self._cached("accounts", 10, load)

    def require(self, account: str) -> None:
        if account.lower() not in {a["login"].lower() for a in self.accounts()}:
            raise Bad(f"{account or 'That account'} is not signed in on this computer.")

    def repos(self, account: str) -> list[dict]:
        self.require(account)

        def load():
            jq = (".[] | {slug: .full_name, private, base: .default_branch, "
                  "writable: .permissions.push, archived}")
            out = forge.GitHubForge(account=account)._gh(
                "api", "--paginate", "user/repos?per_page=100&sort=pushed", "--jq", jq)
            rows = [json.loads(line) for line in out.splitlines() if line.strip()]
            return [r for r in rows if r["writable"] and not r["archived"]]
        return self._cached(("repos", account.lower()), 60, load)

    def issues(self, account: str, slug: str) -> list[dict]:
        self.require(account)

        def load():
            try:
                raw = forge.GitHubForge(account=account)._gh(
                    "issue", "list", "--repo", slug, "--state", "open", "--limit", "50",
                    "--json", "number,title,body,author,labels,createdAt")
            except forge.ForgeError as exc:
                if "disabled issues" in str(exc):
                    return []
                raise
            return [{"number": i["number"], "title": i["title"], "body": (i["body"] or "")[:7000],
                     "author": (i["author"] or {}).get("login", ""),
                     "labels": [x["name"] for x in i["labels"]]} for i in json.loads(raw)]
        return self._cached(("issues", account.lower(), slug.lower()), 30, load)

    def pulls(self, account: str, slug: str) -> list[dict]:
        self.require(account)

        def load():
            raw = forge.GitHubForge(account=account)._gh(
                "pr", "list", "--repo", slug, "--state", "all", "--limit", "50", "--json",
                "number,title,url,state,isDraft,reviewDecision,statusCheckRollup,headRefName,author")
            return [{"number": p["number"], "title": p["title"], "url": p["url"],
                     "state": p["state"], "draft": p["isDraft"],
                     "review": p["reviewDecision"] or "", "checks": rollup(p["statusCheckRollup"]),
                     "ours": p["headRefName"].startswith("factory/int-"),
                     "author": (p["author"] or {}).get("login", "")} for p in json.loads(raw)]
        return self._cached(("pulls", account.lower(), slug.lower()), 30, load)

    def pull_soon(self, account: str, slug: str, number: int) -> dict:
        """What is known now; refreshes in the background so the page never waits."""
        key = ("pulls", account.lower(), slug.lower())
        hit = self.cache.get(key)
        if (not hit or time.time() - hit[0] > 45) and key not in self.loading:
            self.loading.add(key)

            def work():
                try:
                    self.pulls(account, slug)
                except (Bad, forge.ForgeError, OSError, ValueError, subprocess.TimeoutExpired):
                    self.cache[key] = (time.time(), hit[1] if hit else [])   # try again later
                finally:
                    self.loading.discard(key)
            threading.Thread(target=work, daemon=True).start()
        return next((p for p in (hit[1] if hit else []) if p["number"] == number), {})


def rollup(checks) -> str:
    """Many check results -> one word."""
    seen = {(c.get("conclusion") or c.get("state") or c.get("status") or "").upper()
            for c in checks or []}
    if seen & {"FAILURE", "ERROR", "TIMED_OUT", "CANCELLED", "ACTION_REQUIRED", "STARTUP_FAILURE"}:
        return "failing"
    if seen - {"SUCCESS", "NEUTRAL", "SKIPPED", "STALE"}:
        return "running"
    return "passing" if seen else ""


# ---------------------------------------------------------------------------
# The AIs
# ---------------------------------------------------------------------------
class Brains:
    """Which AIs are ready, and the keys typed into the page.

    A key lives in this object and in the environment of runs that use its AI.
    It is never written to a file and never sent back to the page.
    """

    def __init__(self):
        self.keys: dict[str, str] = {}
        self.seen: tuple[float, list] = (0.0, [])

    def env(self, *more) -> dict:
        return {**os.environ, **self.keys, **dict(more)}

    def all(self, fresh: bool = False) -> list[dict]:
        if fresh or not self.seen[1] or time.time() - self.seen[0] > 60:
            env = self.env()
            with ThreadPoolExecutor(max_workers=5) as pool:
                rows = list(pool.map(lambda a: ais.describe(a, env), ais.AIS.values()))
            self.seen = (time.time(), rows)
        return [{**r, "usual": r["id"] == ais.default()} for r in self.seen[1]]

    def set_key(self, body: dict) -> dict:
        ai, key = ais.AIS.get(str(body.get("id", ""))), str(body.get("key", "")).strip()
        if not ai or not ai.key:
            raise Bad("That AI does not use a key.")
        if key and not re.fullmatch(r"[\x21-\x7e]{8,500}", key):
            raise Bad("That does not look like a key. Copy it again, without spaces.")
        if key:
            self.keys[ai.key] = key
        else:
            self.keys.pop(ai.key, None)
        self.seen = (0.0, [])
        return {"ok": True}

    def choice(self, wanted) -> ais.Choice:
        """What the page asked for, checked, with everything it needs in place."""
        wanted = wanted if isinstance(wanted, dict) else {}
        try:
            c = ais.choose(*(str(wanted.get(k) or "") for k in ("id", "strong", "fast", "url")))
        except ais.ChoiceError as exc:
            raise Bad(str(exc)) from exc
        self.usable(c)
        return c

    def usable(self, c: ais.Choice) -> None:
        if c.ai.exe and not ais.find(c.ai.exe):
            raise Bad(f"{c.ai.name} is not installed on this computer. The AI page shows how.")
        if c.ai.kind == "key" and not self.env().get(c.ai.key):
            raise Bad(f"{c.ai.name} needs its key again. Add it on the AI page.")

    def test(self, body: dict, github) -> list[dict]:
        c, account = self.choice(body), str(body.get("account", ""))
        if c.id == "copilot":
            github.require(account)
        return ais.try_out(c, self.env(("MINIFACTORY_GH_ACCOUNT", account)))


# ---------------------------------------------------------------------------
# Runs
# ---------------------------------------------------------------------------
PUBLISHED = ("published", "merged", "closed", "pr_failing", "pr_changes")
STAGES = [("spec", "Spec"), ("tests", "Tests"), ("build", "Build"),
          ("review", "Review"), ("check", "PR check"), ("pr", "Pull request")]


#: Who does the work, in the order the work happens. Each belongs to one stage,
#: so the page can use one colour for a stage and everyone in it.
CREW = [
    ("planner", "Planner", "spec", "reads the request and writes the spec"),
    ("test_author", "Test writer", "tests", "writes the tests before any code exists"),
    ("explorer", "Explorer", "build", "reads the code and reports back"),
    ("coder", "Builder", "build", "writes the code"),
    ("reviewer", "Reviewers", "review", "look for gaps, edge cases and weak tests"),
    ("checker", "PR checkers", "check", "judge the pull request against the request"),
    ("lead", "Lead", "lead", "decides the next step, never edits code"),
]


def crew_of(who: str) -> str:
    kind = (who or "").split(":")[0]
    return {"intake": "planner", "spec": "planner", "lens": "reviewer", "verify_fix": "reviewer",
            "triage": "reviewer", "pr_lens": "checker", "orchestrator": "lead",
            "test_author": "test_author", "explorer": "explorer"}.get(kind, "coder")


def crew(events: list[dict], active: bool) -> list[dict]:
    """Spend and calls per role, and who is on the floor right now."""
    spent: dict[str, list] = {}
    now = "planner"
    for e in events:
        k = e["kind"]
        if k == "llm_call":
            now = crew_of(e.get("who"))
            row = spent.setdefault(now, [0.0, 0])
            row[0] += e.get("usd") or 0
            row[1] += 1
        elif k in ("dispatch", "phase"):
            now = crew_of(e.get("role"))
        elif k in ("subagent_done", "verify", "run_start") and spent:
            now = "lead"
        elif k == "review" and e.get("lenses"):
            now = "reviewer"
        elif k == "prcheck":
            now = "checker"
    return [{"key": key, "name": name, "stage": stage, "does": does,
             "usd": round(spent.get(key, [0, 0])[0], 4), "calls": spent.get(key, [0, 0])[1],
             "working": active and key == now} for key, name, stage, does in CREW]


class Runs:
    def __init__(self, root: Path, github: GitHub):
        self.root, self.gh, self.ais = root, github, Brains()
        self.root.mkdir(parents=True, exist_ok=True)
        self.procs: dict[str, subprocess.Popen] = {}
        self.parsed: dict = {}
        self.last_created = 0.0
        self.mutex = threading.RLock()

    # -- job files ----------------------------------------------------------
    def dir(self, run_id: str) -> Path:
        if not RUN_ID.match(run_id or ""):
            raise Bad("That is not a run id.")
        d = self.root / run_id
        if not d.is_dir():
            raise Bad("That run does not exist.")
        return d

    def job(self, d: Path) -> dict:
        """job.json, or the same facts recovered from a run started on the command line."""
        job = read_json(d / "job.json")
        if job:
            return job
        cfg = read_json(d / "config.json", {})
        target = cfg.get("target") or {}
        slug = target.get("slug", "")
        if not slug:
            for e in self.events(d)[:12]:
                if e.get("kind") == "forge" and e.get("repo"):
                    slug = e["repo"]
                    target.setdefault("new_repo", target.get("new_repo") or
                                      e.get("action") == "create_repo")
                    break
        return {"account": slug.split("/")[0], "repo": slug, "prompt": cfg.get("intent", ""),
                "new_repo": target.get("new_repo", False), "public": target.get("public", False),
                "demo": bool(cfg.get("mock")), "imported": True, "pending": None,
                "max_usd": (cfg.get("budget") or {}).get("max_usd", 0)}

    def save(self, d: Path, job: dict) -> None:
        tmp = d / "job.json.tmp"
        tmp.write_text(json.dumps(job, indent=2), encoding="utf-8")
        os.replace(tmp, d / "job.json")

    def _once(self, path: Path, parse):
        """Parse a file again only when it changed. The page asks every second."""
        try:
            st = path.stat()
        except OSError:
            return parse()
        hit = self.parsed.get(path)
        if not hit or hit[0] != (st.st_mtime_ns, st.st_size):
            hit = self.parsed[path] = ((st.st_mtime_ns, st.st_size), parse())
        return hit[1]

    def state(self, d: Path) -> dict:
        return self._once(d / "state.json", lambda: read_json(d / "state.json", {}))

    def events(self, d: Path) -> list[dict]:
        return self._once(d / "ledger.jsonl", lambda: self._events(d))

    @staticmethod
    def _events(d: Path) -> list[dict]:
        out = []
        for line in read_text(d / "ledger.jsonl").splitlines():
            try:
                out.append(json.loads(line))
            except ValueError:
                continue                       # a line still being written
        return out

    def alive(self, d: Path) -> bool:
        p = self.procs.get(d.name)
        return bool(p and p.poll() is None) or locks.is_held(d / "lock")

    def status(self, d: Path, job: dict) -> str:
        if self.alive(d):
            if (d / "stop").exists():
                return "stopping"
            return "publishing" if job.get("last_action") == "publish" else "running"
        if job.get("pending"):
            return "queued"
        if (d / "published.json").exists() and not (d / fixes.PENDING).exists():
            return "published"
        if job.get("cancelled"):
            return "cancelled"
        result = read_json(d / "result.json")
        if result:
            if result["status"] == "needs_human" and any(not g["pass"] for g in result.get("gates", [])):
                return "blocked"               # a question it could not settle, not a finished run
            return "ready" if result["status"] in ("done", "needs_human") else result["status"]
        return "interrupted"

    # -- reading ------------------------------------------------------------
    def summary(self, d: Path) -> dict:
        job = self.job(d)
        events = self.events(d)
        cost = next((e["total_usd"] for e in reversed(events) if "total_usd" in e), 0)
        published = read_json(d / "published.json")
        status = self.status(d, job)
        if published:
            published = {**published, **self.gh.pull_soon(
                published.get("account") or job["account"],
                published.get("slug") or job["repo"], published["number"])}
            if status == "published":
                status = ("merged" if published.get("state") == "MERGED" else
                          "closed" if published.get("state") == "CLOSED" else
                          "pr_failing" if published.get("checks") == "failing" else
                          "pr_changes" if published.get("review") == "CHANGES_REQUESTED" else
                          "published")
        state = self.state(d)
        stages = self.stages(d, state, read_json(d / "result.json", {}), status, events)
        title = re.match(r"# Spec: (.+)", state.get("spec", ""))
        active = status in ("running", "stopping", "publishing")
        choice, budget = self.brain(d, job), read_json(d / "config.json", {}).get("budget") or job
        doing = describe(events[-40:], state.get("findings", [])) if active else []
        return {"id": d.name, "repo": job["repo"], "account": job["account"],
                "title": title.group(1) if title else "",
                "stage": next((s["key"] for s in stages if s["state"] != "done"), "pr"),
                "stages": stages, "doing": doing[-1]["text"] if doing else "",
                "max_usd": budget.get("max_usd") or 0, "max_calls": budget.get("max_calls") or 0,
                "calls": sum(e["kind"] == "llm_call" for e in events),
                "ai": {**choice.to_json(), "name": choice.ai.name, "in_dollars": choice.in_dollars},
                "prompt": job["prompt"], "demo": job.get("demo", False),
                "status": status, "cost": cost, "issue": job.get("issue"),
                "created": job.get("created") or d.stat().st_ctime,
                "pr": published}

    @staticmethod
    def brain(d: Path, job: dict) -> ais.Choice:
        """The AI a run uses. A change of AI is in job.json before the run has picked it up."""
        for raw in (job, read_json(d / "config.json", {})):
            if raw.get("ai"):
                try:
                    return ais.from_config(raw)
                except (ais.ChoiceError, TypeError):
                    continue
        return ais.from_config({})

    def list(self) -> list[dict]:
        rows = []
        for d in sorted(self.root.iterdir(), reverse=True):
            if d.is_dir() and ((d / "job.json").exists() or (d / "config.json").exists()):
                rows.append(self.summary(d))
        return rows

    def detail(self, run_id: str) -> dict:
        d = self.dir(run_id)
        job, events = self.job(d), self.events(d)
        state = self.state(d)
        result = read_json(d / "result.json", {})
        review = read_json(d / "pr_review.json")
        out = self.summary(d)
        acs = {a["id"]: a for a in state.get("acs", [])}
        log = read_text(d / "console.log")
        # A check that asks for changes also exits with an error, but it did its job.
        asked_for_changes = (review or {}).get("verdict") == "request_changes" and \
            job.get("last_action") != "publish"
        failed = job.get("last_exit") not in (None, 0) and not asked_for_changes and \
            out["status"] in ("interrupted", "ready", "failed", *PUBLISHED)
        out.update({
            "new_repo": job.get("new_repo", False), "public": job.get("public", False),
            "imported": job.get("imported", False),
            "reason": result.get("reason", ""),
            "signed_in": job["account"].lower() in {a["login"].lower() for a in self.gh.accounts()},
            "stack": state.get("stack", ""), "mode": state.get("mode", ""),
            "crew": crew(events, out["status"] in ("running", "stopping", "publishing")),
            "requirements": [{**r, "criteria": [acs[c] for c in r["covered_by"] if c in acs]}
                             for r in state.get("requirements", [])],
            "criteria": state.get("acs", []),
            "assumptions": state.get("assumptions", []),
            "questions": state.get("questions", []),
            "tests": state.get("verify", {}).get("ok") if state.get("verify", {}).get("ran") else None,
            "findings": [f for f in state.get("findings", []) if f.get("verdict") != "dismissed"],
            "tasks": [{"title": t["title"], "status": t["status"], "note": t.get("note", "")}
                      for t in state.get("tasks", [])],
            "review": review,
            "fix_round": state.get("fix_rounds", 0),
            "can_undo": (d / fixes.SNAPSHOT / "rev").exists(),
            "update": (d / fixes.PENDING).exists(),
            "review_text": "" if review else next(
                (read_text(f) for f in sorted(d.glob("pr_review_*.md"))), ""),
            "pr_text": read_text(d / "pull_request.md").split("\n---\n", 1)[-1]
                       .split("<!-- minifactory:spec -->")[0].strip(),
            "activity": describe(events, state.get("findings", []))[-120:],
            "changes": state.get("intent", "").partition(CHANGES)[2].strip(),
            "error": "\n".join(log.strip().splitlines()[-12:]) if failed else "",
        })
        return out

    def diff(self, run_id: str) -> dict:
        """The code this run wrote, as one patch. Read-only."""
        d = self.dir(run_id)
        cfg, state = read_json(d / "config.json", {}), self.state(d)
        base, repo = state.get("baseline_rev", ""), Path(cfg.get("repo") or ".")
        text = ""
        if re.fullmatch(r"[0-9a-f]{7,40}", base) and (repo / ".git").exists():
            p = subprocess.run(["git", "diff", "--no-ext-diff", "--no-textconv", "--no-color", base,
                                f"refs/heads/factory/int-{state.get('run_id', d.name)}", "--"],
                               cwd=repo, capture_output=True, text=True, encoding="utf-8",
                               errors="replace", timeout=30)
            text = p.stdout if p.returncode == 0 else ""
        text = text or read_text(d / "staged.diff")
        return {"diff": text[:MAX_DIFF], "cut": len(text) > MAX_DIFF}

    @staticmethod
    def stages(d, state, result, status, events) -> list[dict]:
        kinds = {e["kind"] for e in events}
        open_mf = [f for f in state.get("findings", [])
                   if f.get("verdict") == "must_fix" and f.get("status") == "open"]
        asked = [f for f in open_mf if f.get("lens", "").startswith(("pr:", "owner"))]
        green = bool(state.get("verify", {}).get("ok"))
        red = state.get("red_proof", {})
        reviewed = green and "review" in kinds and not open_mf
        checked = bool(list(d.glob("pr_review*"))) and result.get("status") in ("done", "needs_human")
        done = {
            "spec": bool(state.get("acs")) and status != "awaiting_approval",
            "tests": bool(red.get("ran") and red.get("failed") and state.get("acceptance_files")),
            "build": green and not asked, "review": reviewed or checked, "check": checked,
            "pr": (d / "published.json").exists() and not (d / fixes.PENDING).exists(),
        }
        if done["pr"]:
            done = dict.fromkeys(done, True)
        out, reached = [], True
        for key, label in STAGES:
            if reached and done[key]:
                mark = "done"
            elif reached:
                reached = False
                mark = ("active" if status in ("running", "stopping", "publishing") else
                        "todo" if status == "queued" else
                        "waiting" if status in ("awaiting_approval", "ready") else
                        "halted")
            else:
                mark = "todo"
            out.append({"key": key, "label": label, "state": mark})
        return out

    # -- writing ------------------------------------------------------------
    def create(self, body: dict) -> dict:
        prompt = str(body.get("prompt", "")).strip()
        if len(prompt) < 5:
            raise Bad("Describe what you want built or changed.")
        if len(prompt) > 8000:
            raise Bad("That prompt is over 8,000 characters. Shorten it, or link to an issue.")
        demo, account = bool(body.get("demo")), str(body.get("account", ""))
        repo, new_repo = str(body.get("repo", "")).strip(), bool(body.get("new_repo"))
        stack = str(body.get("stack", ""))
        if stack and stack not in knowledge.stacks():
            raise Bad(f"There is no stack called {stack}.")
        if demo:
            account, repo, new_repo, stack = "demo", "demo/calculator", True, ""
        else:
            self.gh.require(account)
            if not SLUG.match(repo):
                raise Bad("Use letters, numbers, hyphens, dots or underscores in the repository name.")
            owner = repo.split("/")[0]
            if new_repo and owner.lower() != account.lower():
                raise Bad(f"A new repository has to belong to {account}.")
            if new_repo and any(r["slug"].lower() == repo.lower() for r in self.gh.repos(account)):
                raise Bad(f"{repo} already exists. Choose it from the list instead.")
            if not new_repo and not any(r["slug"].lower() == repo.lower()
                                        for r in self.gh.repos(account)):
                raise Bad(f"{account} cannot push to {repo}.")
            if not new_repo and owner.lower() != account.lower() and not body.get("trusted"):
                raise Bad(f"Confirm that you trust {repo}: its tests will run on this computer.")
        issue = body.get("issue") if not (demo or new_repo) else None
        if issue is not None:
            if not isinstance(issue, dict) or type(issue.get("number")) is not int or issue["number"] < 1:
                raise Bad("That is not an issue.")
            issue = {"number": issue["number"], "title": str(issue.get("title", ""))[:200]}
        choice = ais.from_config({}) if demo else self.ais.choice(body.get("ai"))
        limit = self.limit({"max_usd": 10, "max_calls": ais.DEFAULT_CALLS, **body}, choice)
        approve = bool(body.get("approve_spec", True))

        with self.mutex:
            run_id = datetime.now().strftime("%Y%m%d-%H%M%S")
            while (self.root / run_id).exists():
                run_id = f"{datetime.now():%Y%m%d-%H%M%S}-{secrets.token_hex(2)}"
            d = self.root / run_id
            d.mkdir()
            # The queue is ordered by this. Windows' clock moves in 15 ms steps, so
            # two quick requests can read the same time; nudge the second one on.
            self.last_created = max(time.time(), self.last_created + 0.001)
            argv = ["build", "--repo", repo, "--check", "--run-id", run_id,
                    "--work-dir", str(self.root.parent / "work"), *self.flags(limit)]
            argv += [] if demo else self.flags(choice)
            argv += ["--new-repo"] * new_repo + ["--public"] * bool(body.get("public"))
            argv += ["--approve-spec"] * approve + ["--mock"] * demo
            argv += ["--stack", stack] if stack else []
            argv += ["--issue", str(issue["number"])] if issue else []
            self.save(d, {"account": account, "repo": repo, "prompt": prompt, "new_repo": new_repo,
                          "public": bool(body.get("public")), "demo": demo, **limit, "issue": issue,
                          "ai": choice.to_json(),
                          "created": self.last_created, "pending": [*argv, "--", prompt]})
        return {"id": run_id}

    @staticmethod
    def budget(value) -> float:
        try:
            usd = float(value)
        except (TypeError, ValueError):
            raise Bad("The spending limit has to be a number.")
        if not 0.5 <= usd <= MAX_BUDGET:       # also rejects nan
            raise Bad(f"Set the spending limit between $0.50 and ${MAX_BUDGET:.0f}.")
        return usd

    def limit(self, body: dict, choice: ais.Choice, spent: float = 0, calls: int = 0) -> dict:
        """Dollars where the AI's cost is known, otherwise a number of calls."""
        if choice.in_dollars:
            usd = self.budget(body.get("max_usd"))
            if usd <= spent:
                raise Bad(f"${spent:.2f} is already spent. Set a higher limit to continue.")
            return {"max_usd": usd}
        try:
            n = int(body.get("max_calls") or 0)
        except (TypeError, ValueError):
            raise Bad("The limit on AI calls has to be a whole number.")
        if not 20 <= n <= MAX_CALLS:
            raise Bad(f"Set the limit between 20 and {MAX_CALLS:,} AI calls.")
        if n <= calls:
            raise Bad(f"{calls} AI calls are already used. Set a higher limit to continue.")
        return {"max_calls": n}

    @staticmethod
    def flags(what) -> list[str]:
        if isinstance(what, dict):
            return [f"--{k.replace('_', '-')}={v}" for k, v in what.items()]
        named = {"ai": what.id, "model": what.strong, "fast-model": what.fast, "ai-url": what.url}
        return [f"--{k}={v}" for k, v in named.items() if v]

    def act(self, run_id: str, action: str, body: dict) -> dict:
        with self.mutex:
            d = self.dir(run_id)
            job = self.job(d)
            status = self.status(d, job)
            handler = getattr(self, f"do_{action}", None)
            if not handler:
                raise Bad("Unknown action.")
            handler(d, job, status, body)
            return {"ok": True}

    def queue(self, d, job, action, argv):
        if argv[0] == "resume" and not job.get("demo"):
            self.ais.usable(self.brain(d, job))          # say now that a key is missing, not after a failed start
        job.update(pending=argv, last_action=action, last_exit=None, cancelled=False)
        self.save(d, job)

    def do_stop(self, d, job, status, body):
        if status == "queued":
            job.update(pending=None, cancelled=True)
            self.save(d, job)
        elif status == "running":
            (d / "stop").touch()
        else:
            raise Bad("This run is not active.")

    def _resumable(self, status):
        if status not in ("awaiting_approval", "stopped", "budget_exhausted", "failed",
                          "blocked", "interrupted", "ready"):
            raise Bad("This run cannot be continued right now.")

    def do_approve(self, d, job, status, body):
        if status != "awaiting_approval":
            raise Bad("There is no spec waiting for approval.")
        self.queue(d, job, "resume", ["resume", "--approve-spec", "--", d.name])

    def do_revise(self, d, job, status, body):
        text = str(body.get("text", "")).strip()
        if status != "awaiting_approval":
            raise Bad("The spec can only be changed before building starts.")
        if not 3 <= len(text) <= 6000:
            raise Bad("Say what to change in the spec.")
        self.queue(d, job, "resume", ["resume", f"--revise={text}", "--", d.name])

    def do_resume(self, d, job, status, body):
        self._resumable(status)
        if not (d / "state.json").exists():
            raise Bad("This run stopped before it saved anything. Start it again instead.")
        now = self.summary(d)
        # A run may carry on with another AI, for example when one has hit its usage limit.
        choice = self.brain(d, job)
        extra = []
        if body.get("ai") and not job.get("demo"):
            choice = self.ais.choice(body["ai"])
            extra, job["ai"] = self.flags(choice), choice.to_json()
        limit = self.limit(body, choice, now["cost"], now["calls"])
        note = str(body.get("note", "")).strip()[:6000]
        self.queue(d, job, "resume", ["resume", "--check", *self.flags(limit), *extra, f"--note={note}",
                                      "--", d.name])

    def do_fix(self, d, job, status, body):
        """Send ticked PR check findings back to the builder."""
        status = self.summary(d)["status"]              # knows if the pull request was merged
        if status not in ("ready", "published", "pr_failing", "pr_changes"):
            raise Bad("Only a finished run with an open or unpublished pull request can be fixed."
                      if status in PUBLISHED else "This run is not finished yet.")
        review = read_json(d / "pr_review.json")
        if review is None:
            raise Bad("There is no PR check to take findings from. Run the PR check first.")
        ids, known = body.get("findings"), {f["id"] for f in review["findings"]}
        if not isinstance(ids, list) or not all(isinstance(i, str) and i in known for i in ids):
            raise Bad("The PR check has changed since this page loaded. Reload it and choose again.")
        note = str(body.get("note", "")).strip()[:6000]
        if not ids and not note:
            raise Bad("Tick something to fix, or say what to change.")
        now = self.summary(d)
        limit = self.limit(body, self.brain(d, job), now["cost"], now["calls"])
        self.queue(d, job, "fix", ["resume", "--check", "--max-minutes=120", *self.flags(limit),
                                   f"--fix={','.join(dict.fromkeys(ids))}", f"--note={note}", "--", d.name])

    def do_undo(self, d, job, status, body):
        if status in ("running", "stopping", "publishing", "queued"):
            raise Bad("Wait for this run to stop first.")
        if not (d / fixes.SNAPSHOT / "rev").exists():
            raise Bad("There is no earlier version to go back to.")
        self.queue(d, job, "undo", ["undo-fix", "--", d.name])

    def do_publish(self, d, job, status, body):
        if job.get("demo"):
            raise Bad("Demo runs cannot be published.")
        if status != "ready":
            raise Bad("Only a finished run can be published.")
        # The button names the account and repository. Check they are the ones
        # this will really use, so a stale page cannot publish somewhere else.
        if body.get("account") != job["account"] or body.get("repo") != job["repo"]:
            raise Bad("This page is out of date. Reload it and check the details again.")
        self.gh.require(job["account"])
        review = read_json(d / "pr_review.json")
        if review is None and not list(d.glob("pr_review_*.md")):
            raise Bad("The PR check has not finished. Continue the run first.")
        if review and review["verdict"] == "request_changes" and not body.get("override"):
            raise Bad("The PR check asked for changes. Fix them, or confirm publishing anyway.")
        argv = ["publish", f"--repo={job['repo']}"]
        argv += ["--new-repo"] * bool(job.get("new_repo")) + ["--public"] * bool(job.get("public"))
        self.queue(d, job, "publish", [*argv, "--", d.name])

    # -- scheduler ----------------------------------------------------------
    def tick(self) -> None:
        """Start what can start: one run per repository, two at a time overall."""
        with self.mutex:
            for run_id, p in list(self.procs.items()):
                if p.poll() is not None:
                    d = self.root / run_id
                    job = self.job(d)
                    job["last_exit"] = p.returncode
                    self.save(d, job)
                    del self.procs[run_id]
            waiting, busy, active = [], set(), 0
            for d in sorted(self.root.iterdir()):
                job = read_json(d / "job.json") if d.is_dir() else None
                if not job:
                    continue
                if self.alive(d):
                    busy.add(job["repo"].lower())
                    active += 1
                elif job.get("pending"):
                    waiting.append((d, job))
            waiting.sort(key=lambda w: w[1].get("created", 0))      # first come, first served
            for d, job in waiting:
                if active >= MAX_PARALLEL:
                    break
                if job["repo"].lower() in busy:
                    continue
                self.start(d, job)
                busy.add(job["repo"].lower())
                active += 1

    def start(self, d: Path, job: dict) -> None:
        argv, job["pending"] = job["pending"], None
        job.setdefault("last_action", "build")
        env = {**os.environ, "PYTHONIOENCODING": "utf-8", "PYTHONPATH": str(PACKAGE_ROOT)}
        if not job.get("demo"):
            env["MINIFACTORY_GH_ACCOUNT"] = job["account"]
            var = self.brain(d, job).ai.key
            if var in self.ais.keys:
                env[var] = self.ais.keys[var]
        flags = (subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.CREATE_NO_WINDOW
                 if os.name == "nt" else 0)
        self.save(d, job)
        with open(d / "console.log", "ab") as log:
            self.procs[d.name] = subprocess.Popen(
                [sys.executable, "-u", "-m", "minifactory.cli", "--runs-dir", str(self.root), *argv],
                cwd=str(self.root.parent), env=env, stdin=subprocess.DEVNULL, stdout=log,
                stderr=subprocess.STDOUT, creationflags=flags, start_new_session=os.name != "nt")

    def loop(self) -> None:
        while True:
            try:
                self.tick()
            except Exception as exc:                    # one bad run must not stop the queue
                print(f"scheduler: {exc}", file=sys.stderr)
            time.sleep(1)


# ---------------------------------------------------------------------------
# Ledger events, in words
# ---------------------------------------------------------------------------
def describe(events: list[dict], findings=()) -> list[dict]:
    out, claims = [], {f["id"]: f["claim"] for f in findings}

    def add(e, text, tone=""):
        out.append({"at": e.get("ts"), "text": text, "tone": tone})

    for e in events:
        k = e["kind"]
        if k == "run_start":
            add(e, "Continued from where it stopped" if e.get("resumed") else "Started")
        elif k == "intake":
            add(e, f"Read the request: {e.get('archetype')} on {e.get('stack')}, "
                   f"{e.get('stated')} specific requirement{'' if e.get('stated') == 1 else 's'}")
        elif k == "fix":
            add(e, f"Fix round {e.get('round')}: you asked for {e.get('count')} "
                   f"fix{'' if e.get('count') == 1 else 'es'}")
        elif k == "undo":
            add(e, "Went back to the version before the fixes")
        elif k == "spec":
            add(e, f"Wrote the spec with {e.get('acs')} acceptance criteria", "good")
        elif k == "phase":
            add(e, f"Started: {e.get('title')}")
        elif k == "dispatch":
            add(e, f"Started: {e.get('title')}")
        elif k == "redproof":
            proved = e.get("proved", e.get("suite_failed"))
            add(e, "The new tests fail before anything is built, as they should" if proved else
                "Nothing shows that the new tests ran, so they prove nothing" if e.get("suite_failed")
                else "The new tests passed with nothing built, so they prove nothing",
                "good" if proved else "bad")
        elif k == "tool" and e.get("tool") == "run_tests":
            add(e, "Ran the tests: " + ("all pass" if e.get("ok") else "some still fail"))
        elif k == "tool" and e.get("tool") in ("write_file", "edit_file"):
            text = f"Edited {e.get('target')}"
            if not out or out[-1]["text"] != text:
                add(e, text)
        elif k == "subagent_done":
            add(e, "Step finished" + (f": {e['note']}" if e.get("note") else "")
                if e.get("status") == "done" else f"Step failed: {e.get('note') or 'no reason given'}",
                "" if e.get("status") == "done" else "bad")
        elif k == "verify":
            add(e, "Full test run: " + ("all pass" if e.get("ok") else "failing"),
                "good" if e.get("ok") else "")
        elif k == "review" and e.get("lenses"):
            add(e, f"{e['lenses']} reviewers started reading the code")
        elif k == "review" and e.get("result") == "incomplete":
            add(e, f"Reviewer did not finish: {e.get('lens')}", "bad")
        elif k == "finding" and e.get("claim"):
            if e.get("deduped"):
                continue
            add(e, f"Review finding: {claims.get(e.get('id'), e['claim'])}", "bad" if e.get("verdict") == "must_fix" else "")
        elif k == "finding" and e.get("status"):
            add(e, f"{e.get('id')} is {'fixed' if e['status'] == 'fixed' else 'still open'}",
                "good" if e["status"] == "fixed" else "bad")
        elif k == "verdict":
            add(e, f"PR check verdict: {str(e.get('verdict')).replace('_', ' ')}",
                "bad" if e.get("verdict") == "request_changes" else "good")
        elif k == "halt":
            waiting = e.get("status") == "awaiting_approval"
            add(e, "Build finished" if e.get("status") == "done" else
                "Waiting for you to approve or change the spec" if waiting else
                f"Stopped: {e.get('reason')}", "good" if e.get("status") == "done" else "")
        elif k == "forge" and not e.get("dry_run") and e.get("action") in (
                "create_repo", "push", "open_pr", "update_pr"):
            add(e, {"create_repo": "Created the repository on GitHub",
                    "push": f"Pushed {e.get('branch')}",
                    "open_pr": "Opened the pull request",
                    "update_pr": "Updated the pull request"}[e["action"]], "good")
    return out


# ---------------------------------------------------------------------------
# HTTP
# ---------------------------------------------------------------------------
TYPES = {".html": "text/html", ".js": "text/javascript", ".css": "text/css", ".svg": "image/svg+xml"}


def make_handler(runs: Runs, github: GitHub, token: str, port: int):
    hosts = {f"127.0.0.1:{port}", f"localhost:{port}"}

    class Handler(BaseHTTPRequestHandler):
        server_version = "minifactory"

        def log_message(self, *a):
            pass

        def send(self, code: int, body: bytes, kind: str) -> None:
            self.send_response(code)
            self.send_header("Content-Type", f"{kind}; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Referrer-Policy", "no-referrer")
            self.send_header("Content-Security-Policy",
                             "default-src 'none'; script-src 'self'; style-src 'self'; "
                             "connect-src 'self'; img-src 'self' data:; "
                             "frame-ancestors 'none'; base-uri 'none'; form-action 'none'")
            self.end_headers()
            self.wfile.write(body)

        def reply(self, data, code=200):
            self.send(code, json.dumps(data).encode(), "application/json")

        def allowed(self, api: bool) -> bool:
            if self.headers.get("Host") not in hosts:
                self.reply({"error": "Open this page as http://127.0.0.1."}, 403)
                return False
            if api and not secrets.compare_digest(self.headers.get("X-Factory-Token", ""), token):
                self.reply({"error": "This page is out of date. Reload it."}, 403)
                return False
            return True

        def answer(self, fn):
            try:
                self.reply(fn())
            except (Bad, forge.ForgeError) as exc:
                self.reply({"error": str(exc)}, 400)
            except (BrokenPipeError, ConnectionError):
                pass
            except Exception as exc:
                self.reply({"error": f"Something went wrong: {type(exc).__name__}: {exc}"}, 500)

        @staticmethod
        def repo_view(account: str, slug: str) -> dict:
            if not SLUG.match(slug):
                raise Bad("That is not a repository.")
            pulls = github.pulls(account, slug)
            return {"issues": github.issues(account, slug),
                    "pulls": [p for p in pulls if p["ours"] or p["state"] == "OPEN"]}

        def do_GET(self):
            url = urlsplit(self.path)
            if not self.allowed(url.path.startswith("/api/")):
                return
            q = {k: v[0] for k, v in parse_qs(url.query).items()}
            parts = url.path.strip("/").split("/")
            if url.path == "/api/setup":
                self.answer(lambda: {
                    "accounts": github.accounts(), "only": forge.allowed_accounts(),
                    "stacks": [{"name": s.name, "summary": s.meta.get("summary", "")}
                               for s in knowledge.stacks().values()]})
            elif url.path == "/api/ais":
                self.answer(lambda: runs.ais.all(fresh="fresh" in q))
            elif url.path == "/api/repos":
                self.answer(lambda: github.repos(q.get("account", "")))
            elif url.path == "/api/repo":
                self.answer(lambda: self.repo_view(q.get("account", ""), q.get("repo", "")))
            elif url.path == "/api/runs":
                self.answer(runs.list)
            elif len(parts) == 3 and parts[:2] == ["api", "runs"]:
                self.answer(lambda: runs.detail(parts[2]))
            elif len(parts) == 4 and parts[:2] == ["api", "runs"] and parts[3] == "diff":
                self.answer(lambda: runs.diff(parts[2]))
            else:
                name = "index.html" if url.path == "/" else url.path.lstrip("/")
                f = STATIC / name
                if "/" in name or "\\" in name or f.suffix not in TYPES or not f.is_file():
                    return self.reply({"error": "Not found"}, 404)
                body = f.read_bytes()
                if name == "index.html":
                    body = body.replace(b"{{TOKEN}}", token.encode())
                self.send(200, body, TYPES[f.suffix])

        def body(self) -> bytes | None:
            """What was posted, or None if it is too long to be meant for us.

            Read before anything is refused: closing a connection with unread data
            in it resets it, and the caller then sees an error, not our answer.
            """
            size = int(self.headers.get("Content-Length") or 0)
            if size < 0:
                raise ValueError
            self.connection.settimeout(10)      # a caller that promises more than it sends
            if size <= MAX_BODY:
                return self.rfile.read(size)
            left = min(size, 10 * MAX_BODY)     # enough for an honest mistake
            while left > 0 and (chunk := self.rfile.read(min(left, 65_536))):
                left -= len(chunk)
            return None

        def do_POST(self):
            try:
                raw = self.body()
            except ValueError:
                raw = None
            if not self.allowed(True):
                return
            try:
                if raw is None:
                    raise ValueError
                body = json.loads(raw or b"{}")
                if not isinstance(body, dict):
                    raise ValueError
            except ValueError:
                return self.reply({"error": "The request was not valid."}, 400)
            parts = urlsplit(self.path).path.strip("/").split("/")
            if parts == ["api", "runs"]:
                self.answer(lambda: runs.create(body))
            elif parts == ["api", "ais", "key"]:
                self.answer(lambda: runs.ais.set_key(body))
            elif parts == ["api", "ais", "test"]:
                self.answer(lambda: runs.ais.test(body, github))
            elif len(parts) == 4 and parts[:2] == ["api", "runs"]:
                self.answer(lambda: runs.act(parts[2], parts[3], body))
            else:
                self.reply({"error": "Not found"}, 404)

    return Handler


def serve(root: Path, port: int = 8787, open_browser: bool = True) -> int:
    github = GitHub()
    runs = Runs(root, github)
    try:
        with locks.hold(root / ".ui.lock"):
            httpd = ThreadingHTTPServer(("127.0.0.1", port), None)
            httpd.daemon_threads = True
            httpd.RequestHandlerClass = make_handler(runs, github, secrets.token_urlsafe(24), port)
            threading.Thread(target=runs.loop, daemon=True).start()
            url = f"http://127.0.0.1:{port}"
            print(f"minifactory is at {url}\nClosing this window leaves active runs going.")
            if open_browser:
                webbrowser.open(url)
            try:
                httpd.serve_forever()
            except KeyboardInterrupt:
                print("\nclosed")
        return 0
    except locks.Busy:
        print("The interface is already open for this folder.", file=sys.stderr)
        return 1
    except OSError as exc:
        print(f"Could not use port {port}: {exc}. Try --port 8788.", file=sys.stderr)
        return 1
