"""Command line.

  minifactory run "<intent>" --repo example --test-cmd "python tests/run_tests.py" --mock
  minifactory show [run_id]
  minifactory queue
"""
from __future__ import annotations

import argparse
import json
import re
import shlex
import sys
from contextlib import ExitStack
from datetime import datetime
from pathlib import Path

from . import ais, delivery, fixes, forge, locks, prcheck, worktree
from .config import Budget, FactoryConfig, GatePolicy
from .ledger import Ledger, StopRequested
from .llm import LLMError, make_provider
from .knowledge import stacks
from .orchestrator import Factory
from .state import RunState, save_json


def _runs_root(explicit: str | None) -> Path:
    return Path(explicit).resolve() if explicit else (Path.cwd() / "runs").resolve()


def _choose(args, saved: dict | None = None) -> ais.Choice:
    """The AI asked for, else the one this run already used, else the default."""
    if saved is not None and not args.ai:
        known = ais.from_config(saved)
        return ais.choose(known.id, args.model or known.strong, args.fast_model or known.fast,
                          args.ai_url or known.url)
    return ais.choose(args.ai, args.model, args.fast_model, args.ai_url)


def _announce(choice: ais.Choice, budget: Budget) -> None:
    limit = f"${budget.max_usd:.2f}" if budget.max_usd else f"{budget.max_calls} AI calls"
    print(f"[!] live run: {choice.ai.name}, lead={choice.strong} workers={choice.fast} "
          f"limit={limit}", file=sys.stderr)
    if not budget.max_usd:
        print("    this AI does not say what it costs, so a dollar limit cannot stop it", file=sys.stderr)


def cmd_run(args) -> int:
    repo = Path(args.repo).resolve()
    if not repo.exists():
        if not args.new:
            print(f"no such repo: {repo}\n"
                  f"(pass --new to create it as a fresh project)", file=sys.stderr)
            return 2
        repo.mkdir(parents=True, exist_ok=True)

    choice = _choose(args) if not args.mock else ais.choose("claude")
    budget = Budget(max_orchestrator_turns=args.max_turns)
    ais.set_limits(budget, choice, args.max_usd, args.max_calls)
    runs_root = _runs_root(args.runs_dir)
    run_id = datetime.now().strftime("%Y%m%d-%H%M%S")
    run_dir = runs_root / run_id
    run_dir.mkdir(parents=True, exist_ok=True)

    cfg = FactoryConfig(
        repo=repo,
        test_cmd=shlex.split(args.test_cmd) if args.test_cmd else [],
        intent=args.intent,
        run_dir=run_dir,
        budget=budget,
        gates=GatePolicy(require_human_approval=not args.auto_approve),
        mock=args.mock,
        auto_approve=args.auto_approve,
        stack_override=args.stack,
        interactive=args.interactive,
        ai=choice.to_json(),
    )
    save_json(run_dir / "config.json", cfg.to_json())

    ledger = Ledger(run_dir, quiet=args.quiet)
    try:
        provider = make_provider(args.mock, args.intent, choice)
    except LLMError as exc:
        print(str(exc), file=sys.stderr)
        return 2

    if not args.mock:
        _announce(choice, budget)
    worktree.credit = ais.trailer(choice)

    factory = Factory(cfg, provider, ledger)
    try:
        result = factory.run()
    except LLMError as exc:
        print(f"\nLLM failure: {exc}", file=sys.stderr)
        return 3
    except KeyboardInterrupt:
        print("\ninterrupted", file=sys.stderr)
        return 130

    _print_result(result, run_dir)
    return 0 if result["status"] in ("done", "needs_human") else 1


def _print_result(result: dict, run_dir: Path) -> None:
    print()
    print("=" * 74)
    print(f"  STATUS   {result['status'].upper()}")
    print(f"  REASON   {result['reason']}")
    print(f"  BUILD    {result.get('mode','?')} / {result.get('archetype','?')} "
          f"/ {result.get('stack','?')}")
    print(f"  COST     {result.get('cost') or '$%.4f' % result['usd']} in {result['elapsed_s']}s")

    reqs = result.get("stated_requirements") or []
    print("  STATED REQUIREMENTS" if reqs else
          "  STATED REQUIREMENTS  (none - the request was open-ended)")
    for r in reqs:
        cov = ", ".join(r["covered_by"]) or "UNCOVERED"
        print(f"           [{cov}]  \"{r['quote'][:52]}\"")

    asms = result.get("assumptions") or []
    if asms:
        print("  ASSUMPTIONS SUPPLIED  (veto any and re-run)")
        for a in asms:
            mark = "*" if a["load_bearing"] else " "
            print(f"         {mark} {a['id']:<6} {a['claim'][:58]}")
        print("           (* = load-bearing: reversing it changes the architecture)")

    qs = result.get("open_questions") or []
    if qs:
        print("  OPEN QUESTIONS  (answered by default)")
        for q in qs:
            print(f"           {q['id']:<4} {q['question'][:46]} -> {q['default_taken'][:22]}")

    print("  GATES")
    for g in result["gates"]:
        print(f"           {'PASS' if g['pass'] else 'FAIL'}  {g['gate']:<10} {g['detail']}")
    if result["tasks"]:
        print("  TASKS")
        for t in result["tasks"]:
            print(f"           {t['status']:<8} {t['id']} ({t['kind']}) {t['title'][:44]}")
    print(f"  ARTIFACTS {run_dir}")
    print("=" * 74)


def cmd_show(args) -> int:
    runs_root = _runs_root(args.runs_dir)
    if args.run_id:
        run_dir = runs_root / args.run_id
    else:
        candidates = sorted(p for p in runs_root.glob("*") if (p / "result.json").exists())
        if not candidates:
            print("no completed runs", file=sys.stderr)
            return 1
        run_dir = candidates[-1]
    result = json.loads((run_dir / "result.json").read_text(encoding="utf-8"))
    _print_result(result, run_dir)
    for name in ("spec.md", "report.md"):
        f = run_dir / name
        if f.exists():
            print(f"\n----- {name} " + "-" * (56 - len(name)))
            print(f.read_text(encoding="utf-8").strip())
    return 0


def cmd_queue(args) -> int:
    q = _runs_root(args.runs_dir) / "needs_you.md"
    if not q.exists():
        print("nothing waiting on you.")
        return 0
    print(q.read_text(encoding="utf-8").strip() or "nothing waiting on you.")
    return 0



# ---------------------------------------------------------------------------
# GitHub-connected commands
# ---------------------------------------------------------------------------
def _new_run_dir(args) -> tuple[Path, str]:
    runs_root = _runs_root(args.runs_dir)
    run_id = getattr(args, "run_id", "") or datetime.now().strftime("%Y%m%d-%H%M%S")
    d = runs_root / run_id
    d.mkdir(parents=True, exist_ok=True)
    return d, run_id


def _exclusive(run_dir: Path, clone: Path):
    """One process per run, and one run per clone."""
    stack = ExitStack()
    stack.enter_context(locks.hold(run_dir / "lock"))
    try:
        stack.enter_context(locks.hold(clone.parent / f".{clone.name}.lock"))
    except locks.Busy:
        stack.close()
        raise
    return stack


def _clone_dir(args, run_id: str) -> Path:
    """work/<owner>/<name>: two accounts may each have a repo of the same name."""
    d = Path(args.work_dir).resolve() / args.repo
    if args.new_repo and d.exists() and any(d.iterdir()):
        d = d.with_name(f"{d.name}-{run_id}")     # leftovers of an earlier, unpublished build
    return d


def cmd_build(args) -> int:
    """Prompt -> working change on a GitHub repo -> pull request."""
    run_dir, run_id = _new_run_dir(args)
    work = _clone_dir(args, run_id)
    try:
        with _exclusive(run_dir, work):
            return _build(args, run_dir, work)
    except locks.Busy:
        print(f"another run is using {work}", file=sys.stderr)
        return 4


def _build(args, run_dir: Path, work: Path) -> int:
    ledger = Ledger(run_dir, quiet=args.quiet)
    choice = _choose(args) if not args.mock else ais.choose("claude")
    budget = Budget(max_orchestrator_turns=args.max_turns, max_subagent_turns=args.max_agent_turns,
                    max_wall_seconds=args.max_minutes * 60)
    ais.set_limits(budget, choice, args.max_usd, args.max_calls)

    try:
        fg = forge.make_forge(live=args.post, ledger=ledger, out_dir=run_dir)
    except forge.ForgeError as exc:
        print(str(exc), file=sys.stderr)
        return 2

    try:
        if args.new_repo:
            repo = fg.create_repo(args.repo, private=not args.public,
                                  description=args.intent[:200])
            work.mkdir(parents=True, exist_ok=True)
            if args.post:
                fg.clone(args.repo, work)
            base = repo.default_branch
        else:
            repo = fg.repo(args.repo)
            fg.clone(args.repo, work)
            base = args.base or repo.default_branch
            fg.refresh(work, base)
    except forge.ForgeError as exc:
        print(f"forge error: {exc}", file=sys.stderr)
        return 2

    ledger.event("forge", action="target", repo=args.repo, base=base, local=str(work))

    cfg = FactoryConfig(
        repo=work, test_cmd=shlex.split(args.test_cmd) if args.test_cmd else [],
        intent=args.intent, run_dir=run_dir,
        budget=budget,
        gates=GatePolicy(require_human_approval=False),  # the PR *is* the human gate
        mock=args.mock, auto_approve=True, stack_override=args.stack,
        interactive=args.interactive, approve_spec=args.approve_spec, ai=choice.to_json(),
    )
    _save_config(cfg, {"slug": args.repo, "new_repo": args.new_repo, "public": args.public,
                       "base": base, "check": args.check, "issue": args.issue})

    try:
        provider = make_provider(args.mock, args.intent, choice)
        if not args.mock:
            _announce(choice, budget)
        worktree.credit = ais.trailer(choice)
        factory = Factory(cfg, provider, ledger)
        result = factory.run()
    except LLMError as exc:
        print(f"\nLLM failure: {exc}", file=sys.stderr)
        return 3

    return _deliver(args, factory, result, cfg, provider, ledger, fg, base)


def _mergeable(result: dict) -> bool:
    """`needs_human` also covers a question the factory could not settle. That
    one stops with gates still closed, and is not something to publish."""
    return result["status"] in ("done", "needs_human") and all(g["pass"] for g in result.get("gates", []))


def _save_config(cfg, target: dict) -> None:
    save_json(cfg.run_dir / "config.json", {**cfg.to_json(), "target": target})


def _deliver(args, factory, result, cfg, provider, ledger, fg, base) -> int:
    """Everything after the factory stops: report, pull request, optional check."""
    run_dir, work = cfg.run_dir, cfg.repo
    _print_result(result, run_dir)
    result = {**result, "made_with": ais.made_with(ais.from_config(cfg.to_json()))}

    if not _mergeable(result):
        print("\n  No pull request opened: the run did not reach a mergeable state.")
        return 1

    try:
        pr = delivery.publish(state=factory.state, result=result, run_dir=run_dir,
                              repo_local=work, slug=args.repo, base=base,
                              fg=fg, ledger=ledger, seed_base=args.new_repo,
                              issue=args.issue)
    except forge.ForgeError as exc:
        print(f"\n  Could not open the pull request: {exc}", file=sys.stderr)
        return 1

    if args.post:
        print(f"\n  PULL REQUEST  {pr.url}")
    else:
        print(f"\n  PULL REQUEST  dry run - nothing was sent to GitHub")
        print(f"                body: {run_dir / 'pull_request.md'}")
        print(f"                add --post to publish it for real")

    if args.check:
        # Offline, the branch is reviewed exactly as the PR would be - same
        # lenses, same deterministic scan, same test command, same rubric.
        checker = fg if args.post else forge.LocalForge(
            repo_local=work, base=base, head=f"factory/int-{factory.state.run_id}",
            title=pr.title, body=pr.body, ledger=ledger, out_dir=run_dir)
        print("\n  Running the PR check agent"
              f"{' on the new pull request' if args.post else ' against the branch'}...\n")
        return _review(args.repo, pr.number, work, checker, provider, ledger,
                       cfg.budget, cfg.test_cmd, post=args.post, run_dir=run_dir,
                       accepted=factory.state.accepted)
    return 0


def cmd_resume(args) -> int:
    """Continue a halted `build`. Earlier spend still counts against the cap."""
    run_dir = _runs_root(args.runs_dir) / args.run
    raw = json.loads((run_dir / "config.json").read_text(encoding="utf-8"))
    try:
        with _exclusive(run_dir, Path(raw["repo"])):
            return _resume(args, run_dir, raw)
    except locks.Busy:
        print(f"run {args.run} is already active, or its repository is in use", file=sys.stderr)
        return 4


def _resume(args, run_dir: Path, raw: dict) -> int:
    target = raw.get("target", {})
    args.repo = args.repo or target.get("slug", "")
    args.new_repo = args.new_repo or target.get("new_repo", False)
    args.check = args.check or target.get("check", False)
    args.base = args.base or target.get("base", "main")
    args.issue = target.get("issue", 0)
    args.post = False      # publish separately, once the result has been read
    state = RunState.load(run_dir / "state.json")
    choice = _choose(args, raw)
    try:                                   # before anything changes: an AI that cannot start must cost nothing
        provider = make_provider(raw["mock"], f"{raw['intent']}\n{args.revise}".strip(), choice)
    except LLMError as exc:
        print(str(exc), file=sys.stderr)
        return 2
    if args.fix is not None:
        try:
            if (run_dir / "published.json").exists():
                _reopen(run_dir, Path(raw["repo"]), state.run_id)
            wanted = fixes.begin(run_dir, state, Path(raw["repo"]),
                                 [i for i in args.fix.split(",") if i], args.note.strip())
        except (fixes.FixError, forge.ForgeError) as exc:
            print(f"cannot start the fixes: {exc}", file=sys.stderr)
            return 2
        if (run_dir / "published.json").exists():
            (run_dir / fixes.PENDING).write_text("{}", encoding="utf-8")
        args.note = ""     # it is one of the findings now
        Ledger(run_dir, quiet=args.quiet).event("fix", round=state.fix_rounds, count=len(wanted))
    # The PR check goes too: its verdict was about code this run may now change.
    for stale in ("result.json", "stop", "pull_request.md", "pr_review.json",
                  *(f.name for f in run_dir.glob("pr_review_*.md"))):
        (run_dir / stale).unlink(missing_ok=True)

    ledger = Ledger(run_dir, quiet=args.quiet)
    for event in ledger.events():
        ledger.usage.usd = event.get("total_usd", ledger.usage.usd)
        ledger.usage.calls += event["kind"] == "llm_call"
    budget = Budget(**{**raw["budget"], "max_wall_seconds": args.max_minutes * 60})
    ais.set_limits(budget, choice, args.max_usd, args.max_calls)
    cfg = FactoryConfig(
        repo=Path(raw["repo"]), test_cmd=raw["test_cmd"], intent=raw["intent"], run_dir=run_dir,
        budget=budget, ai=choice.to_json(),
        gates=GatePolicy(**raw["gates"]), auto_approve=raw["auto_approve"], mock=raw["mock"],
        stack_override=raw["stack_override"], approve_spec=raw.get("approve_spec", False))
    state.spec_approved = state.spec_approved or args.approve_spec
    if args.note:
        state.notes.append(f"OPERATOR FEEDBACK (act on this before finishing): {args.note}")
    target = target or {"slug": args.repo, "new_repo": args.new_repo,
                        "public": False, "base": args.base, "check": args.check}
    _save_config(cfg, target)              # a raised limit must survive a crash
    fg = forge.make_forge(live=False, ledger=ledger, out_dir=run_dir)
    try:
        worktree.credit = ais.trailer(choice)
        if raw["mock"]:
            provider.ctx["fixing"] = state.fix_rounds > 0
        factory = Factory(cfg, provider, ledger)
        result = factory.resume(state, revise=args.revise)
    except LLMError as exc:
        print(f"\nLLM failure: {exc}", file=sys.stderr)
        return 3
    finally:
        _save_config(cfg, target)          # and so must a revised request
    return _deliver(args, factory, result, cfg, provider, ledger, fg, args.base)


def _reopen(run_dir: Path, local: Path, run_id: str) -> None:
    """Before fixing a published run: is its pull request open, and is our copy current?"""
    pr = json.loads((run_dir / "published.json").read_text(encoding="utf-8"))
    fg = forge.GitHubForge()
    live = fg.pull_request(pr["slug"], pr["number"])
    if live.state != "OPEN":
        raise fixes.FixError(f"pull request #{pr['number']} is {live.state.lower()}; start a new run instead")
    fg.catch_up(local, fixes.branch(run_id))


def cmd_undo(args) -> int:
    """Go back to the version before the last round of fixes."""
    run_dir = _runs_root(args.runs_dir) / args.run
    raw = json.loads((run_dir / "config.json").read_text(encoding="utf-8"))
    try:
        with _exclusive(run_dir, Path(raw["repo"])):
            rev = fixes.undo(run_dir, Path(raw["repo"]), args.run)
            Ledger(run_dir, quiet=args.quiet).event("undo", rev=rev[:8])
    except locks.Busy:
        print(f"run {args.run} is still active", file=sys.stderr)
        return 4
    except (fixes.FixError, worktree.GitError) as exc:
        print(f"cannot undo: {exc}", file=sys.stderr)
        return 1
    print(f"back to {rev[:8]}, the version before the last fixes")
    return 0


def cmd_publish(args) -> int:
    """Send an already-finished dry run to GitHub, exactly as it was reviewed."""
    run_dir = _runs_root(args.runs_dir) / args.run
    raw = json.loads((run_dir / "config.json").read_text(encoding="utf-8"))
    try:
        with _exclusive(run_dir, Path(raw["repo"])):
            return _publish(args, run_dir, raw)
    except locks.Busy:
        print(f"run {args.run} is still active", file=sys.stderr)
        return 4


def _publish(args, run_dir: Path, raw: dict) -> int:
    local, target = Path(raw["repo"]), raw.get("target", {})
    slug = args.repo or target.get("slug", "")
    new_repo = args.new_repo or target.get("new_repo", False)
    base = args.base or target.get("base", "main")
    done, created = run_dir / "published.json", run_dir / "repo_created.json"
    update = done.exists() and (run_dir / fixes.PENDING).exists()
    if done.exists() and not update:
        print(f"already published: {json.loads(done.read_text(encoding='utf-8'))['url']}")
        return 0
    if raw.get("mock"):
        print("refusing: this is a demo run; its review was scripted", file=sys.stderr)
        return 1
    try:
        state = json.loads((run_dir / "state.json").read_text(encoding="utf-8"))
        result = json.loads((run_dir / "result.json").read_text(encoding="utf-8"))
        text = (run_dir / "pull_request.md").read_text(encoding="utf-8")
    except FileNotFoundError as exc:
        print(f"refusing: the run has not finished ({Path(exc.filename).name} is missing)",
              file=sys.stderr)
        return 1
    if not _mergeable(result):
        print(f"refusing: run {args.run} ended `{result['status']}`", file=sys.stderr)
        return 1
    title = args.title or text.splitlines()[0].lstrip("# ").strip()
    body = text.split("\n---\n", 1)[1].strip()
    ledger = Ledger(run_dir, quiet=args.quiet)
    if update:
        return _update(run_dir, local, json.loads(done.read_text(encoding="utf-8")),
                       fixes.branch(state["run_id"]), body, ledger)
    try:
        fg = forge.GitHubForge(ledger)
        owner, me = slug.split("/")[0], fg.whoami()
        if new_repo and owner.lower() != me.lower():
            print(f"refusing: this would run as {me}, not {owner}. Sign {owner} in with "
                  f"`gh auth login`, then retry.", file=sys.stderr)
            return 2
        if new_repo:
            # A failed push must be retryable without tripping over the
            # repository the first attempt already created.
            if not created.exists():
                fg.create_repo(slug, private=not (args.public or target.get("public")),
                               description=title)
                created.write_text(json.dumps({"slug": slug}), encoding="utf-8")
            forge.worktree_git(local, "remote", "remove", "origin", check=False)
            forge.worktree_git(local, "remote", "add", "origin", f"https://github.com/{slug}.git")
            forge.worktree_git(local, "branch", "-f", base, state["baseline_rev"])
            fg.push(local, base)
        head = f"factory/int-{state['run_id']}"
        fg.push(local, head)
        pr = fg.open_pr(slug=slug, head=head, base=base, title=title, body=body)
    except forge.ForgeError as exc:
        print(str(exc), file=sys.stderr)
        return 2
    fixes.forget(run_dir)
    done.write_text(json.dumps({"url": pr.url, "number": pr.number, "account": me, "slug": slug}),
                    encoding="utf-8")
    print(f"\n  PULL REQUEST  {pr.url}")
    return 0


def _update(run_dir: Path, local: Path, pr: dict, head: str, body: str, ledger) -> int:
    """Send a round of fixes to the pull request that is already open."""
    try:
        fg = forge.GitHubForge(ledger)
        live = fg.pull_request(pr["slug"], pr["number"])
        if live.state != "OPEN":
            print(f"refusing: pull request #{pr['number']} is {live.state.lower()}", file=sys.stderr)
            return 1
        fg.push(local, head)          # never forced: if someone else pushed, this fails and says so
        fg.update_pr(pr["slug"], pr["number"], body)
    except forge.ForgeError as exc:
        print(str(exc), file=sys.stderr)
        return 2
    fixes.forget(run_dir)
    (run_dir / fixes.PENDING).unlink()
    print(f"\n  PULL REQUEST UPDATED  {pr['url']}")
    return 0


def cmd_review(args) -> int:
    """Thoroughly check any pull request - the factory's or anyone's."""
    run_dir, _ = _new_run_dir(args)
    ledger = Ledger(run_dir, quiet=args.quiet)
    number = _pr_number(args.pr)

    try:
        fg = forge.make_forge(live=args.post, ledger=ledger, out_dir=run_dir)
        work = Path(args.work_dir).resolve() / args.repo
        fg.clone(args.repo, work)
    except forge.ForgeError as exc:
        print(str(exc), file=sys.stderr)
        return 2

    budget = Budget()
    try:
        choice = _choose(args)
        ais.set_limits(budget, choice, args.max_usd, args.max_calls)
        provider = make_provider(False, choice=choice)
    except LLMError as exc:
        print(str(exc), file=sys.stderr)
        return 2
    _announce(choice, budget)

    return _review(args.repo, number, work, fg, provider, ledger, budget, shlex.split(args.test_cmd) if args.test_cmd
                   else None, post=args.post, run_dir=run_dir)


def _review(slug, number, work, fg, provider, ledger, budget, test_cmd, *, post, run_dir,
            accepted=()) -> int:
    try:
        r = prcheck.check_pr(slug=slug, number=number, repo_path=work, fg=fg,
                             provider=provider, ledger=ledger, budget=budget,
                             test_cmd=test_cmd, accepted=accepted)
    except StopRequested as exc:
        print(f"{exc} during the PR check; resume to run it again")
        return 1
    except (forge.ForgeError, LLMError) as exc:
        print(f"review failed: {exc}", file=sys.stderr)
        return 3

    (run_dir / f"pr_review_{number}.md").write_text(r.body, encoding="utf-8")
    (run_dir / "pr_review.json").write_text(json.dumps({
        "verdict": r.verdict, "tests": r.tests, "incomplete": r.incomplete,
        "summaries": r.summaries, "findings": [f.__dict__ for f in r.findings],
        "accepted": r.accepted,
    }, indent=2), encoding="utf-8")
    posted = fg.post_review(slug, number, r.verdict, r.body)

    print()
    print("=" * 74)
    print(f"  PR #{number}  {r.pr.title[:52]}")
    print(f"  VERDICT  {r.verdict.replace('_', ' ').upper()}   ({posted})")
    if r.tests["ran"]:
        print(f"  TESTS    {'PASS' if r.tests['ok'] else 'FAIL'} - {r.tests['detail'][:50]}")
    else:
        print("  TESTS    not run (pass --test-cmd to make the verdict binding)")
    print(f"  RUBRIC   {r.requirements_source}")
    print(f"  FINDINGS {len(r.by('blocker'))} blocker / {len(r.by('important'))} important "
          f"/ {len(r.by('nit'))} nit     {r.cost}")
    for f in r.by("blocker") + r.by("important"):
        print(f"           [{f.severity[:3]}] {f.lens:<22} {f.location[:26]} {f.claim[:40]}")
    print(f"  REVIEW   {run_dir / f'pr_review_{number}.md'}")
    print("=" * 74)
    return 0 if r.verdict != "request_changes" else 1


def _pr_number(value: str) -> int:
    m = re.search(r"/pull/(\d+)", value or "")
    return int(m.group(1)) if m else int(str(value).lstrip("#"))


def cmd_ais(args) -> int:
    """Which AIs can do the work, and what each one still needs."""
    if args.test:
        choice = _choose(argparse.Namespace(**{**vars(args), "ai": args.test}))
        rows = ais.try_out(choice)
        for r in rows:
            print(f"  {'works ' if r['ok'] else 'FAILED'}  {choice.ai.name}, {r['model']}"
                  f"{': ' + r['text'] if r['text'] else ''}")
        return 0 if all(r["ok"] for r in rows) else 1
    usual = ais.default()
    for a in ais.AIS.values():
        d = ais.describe(a)
        todo = {"ready": "ready", "install": f"install it:  {a.install}",
                "sign_in": f"sign in:  {a.signin}", "key": f"set {a.key}, from {a.keys_page}",
                "offline": "not running on this computer", "empty": "running, but it has no models yet",
                "unsure": f"installed; check it with  ais --test {a.id}" if a.exe
                          else "needs --ai-url and --model"}[d["state"]]
        print(f"{'*' if a.id == usual else ' '} {a.id:<11} {a.name:<19} {todo}")
    print("\n* is used when you do not pass --ai. Set MINIFACTORY_AI to change that.")
    return 0


def cmd_ui(args) -> int:
    from .ui.server import serve
    return serve(_runs_root(args.runs_dir), port=args.port, open_browser=not args.no_browser)


def _ai_options(p, limits: bool = True) -> None:
    g = p.add_argument_group("which AI does the work (see `ais`)")
    g.add_argument("--ai", default="", metavar="NAME", help=", ".join(ais.AIS))
    g.add_argument("--model", default="", help="the lead model: reads the request, writes the spec, decides")
    g.add_argument("--fast-model", default="", help="the worker model: writes code and reviews it")
    g.add_argument("--ai-url", default="", metavar="URL", help="address of an OpenAI-compatible service, with --ai custom")
    if limits:
        g.add_argument("--max-calls", type=int, default=0, metavar="N",
                       help=f"stop after this many AI calls. An AI without prices always has "
                            f"such a limit, {ais.DEFAULT_CALLS} unless you set it")


def main(argv=None) -> int:
    p = argparse.ArgumentParser(prog="minifactory", description=__doc__,
                                formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--runs-dir", default=None, help="where run artifacts go (default ./runs)")
    sub = p.add_subparsers(dest="cmd", required=True)

    r = sub.add_parser("run", help="run the factory against a repo")
    r.add_argument("intent", help="what you want built, in one sentence")
    r.add_argument("--repo", default="build/app",
                   help="target repository (default: build/app)")
    r.add_argument("--new", action="store_true",
                   help="create --repo if it does not exist (a greenfield build)")
    r.add_argument("--test-cmd", default="",
                   help="ground-truth command, run from the repo root. "
                        "Default: taken from the detected stack.")
    r.add_argument("--stack", default="",
                   help="pin the stack (python, node). Default: detected or chosen.")
    r.add_argument("--interactive", action="store_true",
                   help="ask the material open questions before building")
    r.add_argument("--mock", action="store_true", help="replay the scripted trace; no API key, no spend")
    r.add_argument("--auto-approve", action="store_true",
                   help="skip the human approval gate (the merge button)")
    r.add_argument("--max-usd", type=float, default=3.0, help="hard spend cap")
    r.add_argument("--max-turns", type=int, default=12, help="orchestrator turn cap")
    r.add_argument("--quiet", action="store_true", help="suppress the live event stream")
    _ai_options(r)
    r.set_defaults(func=cmd_run)

    s = sub.add_parser("show", help="show a finished run")
    s.add_argument("run_id", nargs="?", default=None)
    s.set_defaults(func=cmd_show)

    q = sub.add_parser("queue", help="what is waiting on a human")
    q.set_defaults(func=cmd_queue)

    # -- GitHub-connected ---------------------------------------------------
    b = sub.add_parser("build", help="prompt -> change on a GitHub repo -> pull request")
    b.add_argument("intent", help="what you want done, in one sentence")
    b.add_argument("--repo", required=True, metavar="OWNER/NAME",
                   help="the GitHub repository to work in")
    b.add_argument("--new-repo", action="store_true",
                   help="create the repository first (a greenfield build)")
    b.add_argument("--public", action="store_true",
                   help="with --new-repo, create it public instead of private")
    b.add_argument("--base", default="", help="base branch (default: the repo's default)")
    b.add_argument("--post", action="store_true",
                   help="ACTUALLY write to GitHub: push the branch and open the PR. "
                        "Without this nothing leaves your machine.")
    b.add_argument("--check", action="store_true",
                   help="run the PR check agent on the result afterwards (works "
                        "offline too: the branch is reviewed as the PR would be)")
    b.add_argument("--work-dir", default="work", help="where repositories are cloned")
    b.add_argument("--test-cmd", default="", help="ground-truth command; default from the stack")
    b.add_argument("--stack", default="", help="pin the stack (python, node)")
    b.add_argument("--issue", type=int, default=0, metavar="N",
                   help="the issue this resolves; merging the pull request closes it")
    b.add_argument("--interactive", action="store_true", help="ask the open questions first")
    b.add_argument("--mock", action="store_true", help="scripted model; greenfield only")
    b.add_argument("--max-usd", type=float, default=5.0)
    b.add_argument("--max-turns", type=int, default=14)
    b.add_argument("--max-agent-turns", type=int, default=30)
    b.add_argument("--max-minutes", type=int, default=60)
    b.add_argument("--approve-spec", action="store_true",
                   help="stop after the spec; continue with `resume <run> --approve-spec`")
    b.add_argument("--run-id", default="", help=argparse.SUPPRESS)
    b.add_argument("--quiet", action="store_true")
    _ai_options(b)
    b.set_defaults(func=cmd_build)

    c = sub.add_parser("resume", help="continue a halted build from its saved state")
    c.add_argument("run", help="run id, the folder name under runs/")
    c.add_argument("--repo", default="", metavar="OWNER/NAME")
    c.add_argument("--new-repo", action="store_true")
    c.add_argument("--base", default="")
    c.add_argument("--check", action="store_true")
    c.add_argument("--max-usd", type=float, default=0.0,
                   help="new spend cap, including what was already spent")
    c.add_argument("--approve-spec", action="store_true", help="approve the spec and build it")
    c.add_argument("--revise", default="", help="rewrite the spec with these changes first")
    c.add_argument("--note", default="", help="feedback for the factory to act on")
    c.add_argument("--fix", default=None, metavar="F-1,F-4",
                   help="fix these findings of the PR check, then check again. The rest are "
                        "accepted as they are. With --note, the note is fixed too.")
    c.add_argument("--max-minutes", type=int, default=60)
    c.add_argument("--quiet", action="store_true")
    _ai_options(c)
    c.set_defaults(func=cmd_resume)

    n = sub.add_parser("undo-fix", help="go back to the version before the last fixes")
    n.add_argument("run", help="run id, the folder name under runs/")
    n.add_argument("--quiet", action="store_true")
    n.set_defaults(func=cmd_undo)

    u = sub.add_parser("publish", help="send a finished dry run to GitHub as a pull request")
    u.add_argument("run", help="run id, the folder name under runs/")
    u.add_argument("--repo", default="", metavar="OWNER/NAME")
    u.add_argument("--title", default="", help="pull request title")
    u.add_argument("--new-repo", action="store_true", help="create the repository first")
    u.add_argument("--public", action="store_true")
    u.add_argument("--base", default="")
    u.add_argument("--quiet", action="store_true")
    u.set_defaults(func=cmd_publish)

    v = sub.add_parser("review", help="thoroughly check a pull request")
    v.add_argument("pr", help="PR number or URL")
    v.add_argument("--repo", required=True, metavar="OWNER/NAME")
    v.add_argument("--test-cmd", default="",
                   help="run this at the PR head; without it the verdict is advisory")
    v.add_argument("--post", action="store_true",
                   help="ACTUALLY post the review to the pull request")
    v.add_argument("--work-dir", default="work")
    v.add_argument("--max-usd", type=float, default=3.0)
    v.add_argument("--quiet", action="store_true")
    _ai_options(v)
    v.set_defaults(func=cmd_review)

    a = sub.add_parser("ais", help="which AIs can do the work, and what each one still needs")
    a.add_argument("--test", default="", metavar="NAME", help="make one tiny real call to each of its models")
    _ai_options(a, limits=False)
    a.set_defaults(func=cmd_ais)

    w = sub.add_parser("ui", help="open the web interface on this computer")
    w.add_argument("--port", type=int, default=8787)
    w.add_argument("--no-browser", action="store_true")
    w.set_defaults(func=cmd_ui)

    args = p.parse_args(argv)
    try:
        return args.func(args)
    except ais.ChoiceError as exc:
        print(str(exc), file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
