"""The factory pipeline.

Two halves, deliberately different in kind:

  PHASES (fixed, in code)       - intake, spec, scaffold, test authoring,
                                  red-first proof. These are not strategic
                                  decisions and must not be left to a model's
                                  discretion: a factory that can skip writing
                                  tests will eventually skip writing tests.

  ORCHESTRATION (model-driven)  - explore, implement, verify, review, finish.
                                  Here the order genuinely depends on what is
                                  found, so the orchestrator decides.

The orchestrator half is stateless: `messages` is rebuilt from scratch every
turn and is always exactly one user message, the rendered state.
"""
from __future__ import annotations

import json
import shlex
from pathlib import Path

from .checks import TEST_PATH
from . import config, gates, intake, knowledge, review, schemas, worktree
from .ledger import BudgetReached, Metered, StopRequested
from .llm import LLMError, text_of, tool_calls
from .state import RunState
from .subagents import run_subagent
from .tools import Workspace


def _prompt(name: str) -> str:
    return (Path(__file__).parent / "prompts" / name).read_text(encoding="utf-8")


def doc_surface(doc: dict) -> list[str]:
    return doc.get("public_surface", [])


def _tail(output: str, n: int = 150) -> str:
    """The last line that actually says something.

    Test runners put the verdict on the last line, but a clipped capture ends
    with the clip marker, so take the last line that is neither.
    """
    for line in reversed((output or "").strip().splitlines()):
        line = line.strip()
        if line and not line.startswith("...[") and line not in ("-" * len(line),):
            return line[:n]
    return "no output"


class Factory:
    def __init__(self, cfg, provider, ledger):
        self.cfg = cfg
        self.provider = Metered(provider, ledger, cfg.budget)
        self.ledger = ledger
        self.run_dir = cfg.run_dir
        self.needs_you = cfg.run_dir.parent / "needs_you.md"
        if cfg.mock:
            provider.ctx["repo"] = cfg.repo     # the script has a trace for the bundled example
        self.state = RunState(run_id=cfg.run_dir.name, intent=cfg.intent)
        self.integration = f"factory/int-{self.state.run_id}"
        self.original_branch = ""
        self.failing: set[str] = set()      # what is red on the integration branch

    # =====================================================================
    # Pipeline
    # =====================================================================
    def run(self) -> dict:
        return self._guard(self._start)

    def _guard(self, step) -> dict:
        """However a run ends, it ends with a status on disk and can be resumed."""
        try:
            return step()
        except BudgetReached as exc:
            return self._halt("budget_exhausted", str(exc))
        except StopRequested as exc:
            return self._halt("stopped", str(exc))
        except LLMError as exc:
            return self._halt("failed", f"model call failed: {exc}")

    def _start(self) -> dict:
        self.ledger.event("run_start", repo=str(self.cfg.repo), mock=self.cfg.mock,
                          intent=self.cfg.intent[:100])
        (self.run_dir / "report.md").write_text(
            f"# Run {self.state.run_id}\n\nIntent: {self.cfg.intent}\n", encoding="utf-8")

        self.state.baseline_rev, self.original_branch = worktree.ensure_repo(
            self.cfg.repo, self.integration)
        self.ledger.event("worktree", baseline=self.state.baseline_rev[:8],
                          branch=self.integration, came_from=self.original_branch)

        self._save()
        return self._understand()

    def _understand(self) -> dict:
        # -- phase 1+2: understand the request, then write the contract ----
        intake.run_intake(state=self.state, cfg=self.cfg,
                          provider=self.provider, ledger=self.ledger)
        problem = ""
        for _ in range(self.SPEC_TRIES):
            spec_doc = intake.run_spec(state=self.state, cfg=self.cfg, provider=self.provider,
                                       ledger=self.ledger, problem=problem)
            problem = self._spec_problem()
            if not problem:
                break
        self._load_stack()
        self._save()
        if problem:
            return self._halt("blocked", problem)

        self._clarify()
        return self._construct(spec_doc)

    #: One missed detail should cost one more answer, not the run.
    SPEC_TRIES = 3

    def _spec_problem(self) -> str:
        """Why the spec may not be built from, or nothing."""
        for g, ok, d in (("G0-coverage",) + gates.gate_coverage(self.state),
                         ("G1-spec",) + gates.gate_spec(self.state)):
            self.ledger.event("gate", gate=g, passed=ok, detail=d)
            if not ok:
                return f"{g} failed - {d}"
        return ""

    def _load_stack(self) -> None:
        self.stack = knowledge.stacks()[self.state.stack]
        if not self.cfg.test_cmd:
            self.cfg.test_cmd = shlex.split(self.stack.meta["test_cmd"])
            self.ledger.event("gate", gate="test_cmd", passed=True,
                              detail=" ".join(self.cfg.test_cmd))

    def _construct(self, spec_doc: dict) -> dict:
        """Phases 3-6. Each phase that already finished is skipped, so a run
        stopped anywhere picks up where it was instead of paying twice."""
        if self.cfg.approve_spec and not self.state.spec_approved:
            return self._halt("awaiting_approval", "the spec is ready for you to approve or change")

        # -- phase 3: establish a layout the tests can import --------------
        # Greenfield: create it. Brownfield: go and look, because the test
        # author is about to write imports and must not guess them.
        names = ("layout", "import_path", "existing_tests")
        layout = [c for c in self.state.contexts if c.name in names]
        if layout:
            pass                                  # established before a resume
        elif self.state.mode == "greenfield":
            if not self._phase("scaffold", "Create the project skeleton and stubs",
                               self._scaffold_brief(spec_doc), ["layout"]):
                return self._halt("blocked", "scaffolding failed; nothing to build on")
            layout = [c for c in self.state.contexts if c.name == "layout"]
        else:
            res = self._explore(
                "Map the import surface for the acceptance suite",
                "\n".join([
                    "An acceptance suite is about to be written against this repository "
                    "and it must import the real code the way a user would.", "",
                    "Report exactly how to reach the public surface from a test file: the "
                    "module path, whether the package is importable from the repo root or "
                    "needs a sys.path entry, where existing tests live, and how they are run.",
                    "", "## Public surface the tests will target",
                    *(f"- `{x}`" for x in doc_surface(spec_doc)),
                ]),
                ["import_path", "existing_tests"])
            if not res:
                return self._halt("blocked", "could not determine how tests import this code")
            layout = [c for c in self.state.contexts
                      if c.name in ("import_path", "existing_tests")]

        self._save()

        # -- phase 4: manufacture ground truth -----------------------------
        if not self.state.acceptance_files:
            self._measure_before()
            halted = self._author_tests(spec_doc, layout)
            if halted:
                return halted

        # -- phase 5: the red-first proof ----------------------------------
        self._red_proof()
        ok, detail = gates.gate_red_first(self.state)
        self.ledger.event("gate", gate="G2a-redfirst", passed=ok, detail=detail)
        if not ok:      # a resume should write a better suite, not re-run this one
            self.state.acceptance_files, self.state.frozen_paths = [], []
        self._save()
        if not ok:
            return self._halt("blocked", f"G2a-redfirst failed - {detail}")

        # -- phase 6: the model-driven loop --------------------------------
        return self._loop()

    def _author_tests(self, spec_doc: dict, layout: list):
        res = self._phase("test_author", "Write the frozen acceptance suite",
                          self._test_brief(spec_doc, layout), ["test_map"])
        if not res:
            return self._halt("blocked", "could not author an acceptance suite")
        self.state.acceptance_files = res.files or [self.stack.meta["acceptance_file"]]
        self.state.frozen_paths = list(self.state.acceptance_files)
        self.ledger.event("freeze", files=",".join(self.state.frozen_paths))
        self._save()
        return None

    def resume(self, state, revise: str = "") -> dict:
        """Continue a halted run from its saved state, at the phase it reached.

        The spec, the frozen suite and every merged task are kept. The test
        result is not: ground truth is re-measured, never remembered.
        `revise` instead rewrites the spec with the human's changes, which is
        only possible before anything has been built from it.
        """
        self.state = state
        self.integration = f"factory/int-{state.run_id}"
        here = worktree.current_branch(self.cfg.repo)
        self.original_branch = here if not here.startswith("factory/") else next(
            (b for b in ("main", "master")
             if worktree.git(self.cfg.repo, "branch", "--list", b, check=False)), "")
        state.turn, state.status, state.halt_reason = 0, "running", ""
        for t in state.tasks:
            if t.status == "running":
                t.status, t.note = "failed", "interrupted when the run halted"
        self.ledger.event("run_start", resumed=state.run_id, revised=bool(revise))
        return self._guard(lambda: self._continue(revise))

    def _continue(self, revise: str) -> dict:
        if revise:
            if self.state.tasks:
                return self._halt("blocked", "work has already started from this spec; "
                                             "start a new run to change it")
            baseline = self.state.baseline_rev
            self.cfg.intent += f"\n\nChanges requested after reading the first spec:\n{revise}"
            self.state = RunState(run_id=self.state.run_id, intent=self.cfg.intent,
                                  baseline_rev=baseline)
        spec_file = self.run_dir / "spec.json"
        refused = not self.state.tasks and self.state.spec and \
            not (gates.gate_coverage(self.state)[0] and gates.gate_spec(self.state)[0])
        if not self.state.spec or not spec_file.exists() or refused:
            if not self.state.baseline_rev:
                return self._start()
            self.state = RunState(run_id=self.state.run_id, intent=self.cfg.intent,
                                  baseline_rev=self.state.baseline_rev)
            return self._understand()
        self._load_stack()
        if self.state.red_proof["ran"] and gates.gate_red_first(self.state)[0]:
            self._verify("resuming")
            return self._loop()
        return self._construct(json.loads(spec_file.read_text(encoding="utf-8")))

    # ---------------------------------------------------------------------
    def _clarify(self) -> None:
        """Material questions, asked once, up front - or recorded and defaulted.

        Unattended is the default because a factory that blocks on a prompt is
        not a factory. `--interactive` is for when a person is sitting there.
        """
        material = [q for q in self.state.questions if q.material]
        if not material:
            return
        if not self.cfg.interactive:
            self.ledger.event("clarify", asked=0, defaulted=len(material),
                              detail="running unattended; defaults recorded in the spec")
            return
        print("\n--- The request left some decisions open. Enter to accept the default.\n")
        for q in material[:3]:
            ans = input(f"  {q.id} {q.question}\n      default [{q.default_taken}]: ").strip()
            if ans:
                q.answer = ans
                self.state.notes.append(f"{q.id} answered by the user: {ans}")
        answered = [q for q in material if q.answer]
        self.ledger.event("clarify", asked=len(material[:3]), answered=len(answered))
        if answered:
            # An answer invalidates the spec that assumed otherwise.
            self.state.notes.append(
                "the user overrode a default; treat their answer as a stated requirement")

    def _scaffold_brief(self, doc: dict) -> str:
        return "\n".join([
            "Create the project skeleton. Implement NOTHING.", "",
            "## Stack guide (follow this layout exactly)", self.stack.body, "",
            "## Public surface - every one of these must exist as a stub that raises",
            *(f"- `{s}`" for s in doc["public_surface"]), "",
            "## Spec (for naming and docstrings only)", self.state.spec,
        ])

    def _test_brief(self, doc: dict, layout: list) -> str:
        lines = [
            "Write the acceptance suite from the spec. Do not write an "
            "implementation, and do not modify one if it exists.", "",
            f"## Write to: `{self.stack.meta['acceptance_file']}`", "",
        ]
        if self.state.mode == "brownfield":
            tag = self.state.run_id.replace("-", "")
            lines += [f"This repository already has tests, and those files are read-only. Put yours "
                      f"in new files in the same places, with `{tag}` added to each file and class "
                      f"name. Use the repository's own layout where it differs from the above.", ""]
        if layout:
            lines += ["## How to import the code (established, do not guess)", ""]
            for c in layout:
                lines += [f"### {c.name}", c.body, ""]
        lines += [
            "## Stack conventions", self.stack.body, "",
            "## Public surface you may import",
            *(f"- `{s}`" for s in doc["public_surface"]), "",
            "## The spec - one test per acceptance criterion, named after it",
            self.state.spec,
        ]
        return "\n".join(lines)

    def _explore(self, title: str, question: str, artifacts: list[str]):
        """A read-only pipeline step."""
        task = self.state.add_task("explorer", title, question, artifacts, [], "")
        task.status = "running"
        task.attempts = 1
        self.ledger.event("phase", task=task.id, role="explorer", title=title[:200])
        ws = Workspace(self.cfg.repo, writable=False, test_cmd=self.cfg.test_cmd)
        res = run_subagent(kind="explorer", task=task, workspace=ws, provider=self.provider,
                           ledger=self.ledger, budget=self.cfg.budget,
                           injected_contexts=[], role="explorer")
        self._absorb(task, res)
        task.status = "done" if res.ok else "failed"
        self.ledger.event("subagent_done", task=task.id, role="explorer",
                          status=task.status, turns=res.turns, artifacts=len(res.artifacts))
        return res if res.ok else None

    def _measure_before(self) -> None:
        """What the test command says without the acceptance suite.

        A failure afterwards only proves something if it was not there already.
        Kept across a rewrite of the suite: measuring again would count the
        rejected suite's failures as old ones.
        """
        if self.state.tests_before:
            return
        worktree.git(self.cfg.repo, "checkout", "-q", self.integration)
        ws = Workspace(self.cfg.repo, writable=False, test_cmd=self.cfg.test_cmd)
        ok, out = ws.run_tests()
        self.state.tests_before = {"ok": ok, "finished": ws.last_finished,
                                   "failing": sorted(ws.last_failing)}
        self.ledger.event("tests_before", ok=ok, failing=len(ws.last_failing), detail=_tail(out))
        self._save()

    def _red_proof(self) -> None:
        """Run the acceptance suite against stubs. It MUST fail."""
        worktree.git(self.cfg.repo, "checkout", "-q", self.integration)
        ws = Workspace(self.cfg.repo, writable=False, test_cmd=self.cfg.test_cmd)
        ok, out = ws.run_tests()
        self.failing = ws.last_failing
        before = self.state.tests_before
        new = sorted(ws.last_failing - set(before.get("failing", [])))
        self.state.red_proof = {
            "ran": True, "failed": not ok,
            "detail": f"{len(new)} new failing test(s)" if new else _tail(out),
            "compile_error": "COMPILE ERROR" in out,
            "finished": ws.last_finished and before.get("finished", False),
            "new_failures": new,
            "was_green": before.get("ok", False),
        }
        (self.run_dir / "red_proof.txt").write_text(out, encoding="utf-8")
        self.ledger.event("redproof", suite_failed=not ok,
                          proved=gates.gate_red_first(self.state)[0],
                          detail=self.state.red_proof["detail"])

    # =====================================================================
    # Orchestration loop
    # =====================================================================
    def _loop(self) -> dict:
        system = _prompt("orchestrator.md")
        budget = self.cfg.budget
        while True:
            self.state.turn += 1
            self._save()

            over = self._budget_exceeded()
            if over:
                return self._halt("budget_exhausted", over)

            user = [{"role": "user", "content": self.state.render(
                budget, self.ledger.usage, self.ledger.elapsed)}]
            resp = self.provider.call(
                model=config.ORCHESTRATOR_MODEL, system=system, user=user,
                tools=schemas.ORCHESTRATOR_TOOLS, effort=config.ORCHESTRATOR_EFFORT,
                who="orchestrator",
            )
            self.ledger.charge(resp, "orchestrator")

            said = text_of(resp)
            if said:
                self.ledger.event("tool", who="orchestrator", said=said[:200])

            calls = tool_calls(resp)
            if not calls:
                return self._halt("blocked", "orchestrator produced no action")

            terminal = None
            for call in calls:
                terminal = self._act(call.name, call.input) or terminal
            if terminal:
                return terminal

    def _act(self, name: str, args: dict):
        if name == "dispatch_explorer":
            self._dispatch("explorer", args["title"], args["question"],
                           args["artifacts_required"], args["context_refs"], "")
            return None
        if name == "dispatch_coder":
            self._dispatch("coder", args["title"], args["instructions"],
                           args["artifacts_required"], args["context_refs"],
                           args["acceptance"])
            return None
        if name == "run_verification":
            self._verify(args.get("reason", ""))
            return None
        if name == "request_review":
            self._review(args.get("reason", ""))
            return None
        if name == "escalate":
            return self._halt("needs_human",
                              f"{args['question']} (blocked on: {args['blocking_condition']})")
        if name == "finish":
            return self._finish(args["status"], args["summary"])
        self.state.notes.append(f"unknown action ignored: {name}")
        return None

    # =====================================================================
    # Task execution (shared by phases and dispatches)
    # =====================================================================
    def _phase(self, role: str, title: str, instructions: str, artifacts: list[str]):
        """A fixed pipeline step, run as a write-capable task."""
        task = self.state.add_task("coder", title, instructions, artifacts, [], "")
        task.status = "running"
        task.attempts = 1
        self.ledger.event("phase", task=task.id, role=role, title=title[:200])
        res = self._run_write_task(task, role, [])
        return res if res and res.ok and task.status == "done" else None

    def _dispatch(self, kind, title, instructions, artifacts, refs, acceptance):
        task = self.state.add_task(kind, title, instructions, artifacts, refs, acceptance)
        task.status = "running"
        task.attempts += 1
        injected = [c for c in (self.state.context(r) for r in refs) if c]
        self.ledger.event("dispatch", task=task.id, role=kind, title=title[:200],
                          wants=",".join(artifacts), uses=",".join(refs))

        if kind == "coder":
            res = self._run_write_task(task, "coder", injected)
        else:
            ws = Workspace(self.cfg.repo, writable=False, test_cmd=self.cfg.test_cmd)
            res = run_subagent(kind="explorer", task=task, workspace=ws,
                               provider=self.provider, ledger=self.ledger,
                               budget=self.cfg.budget, injected_contexts=injected,
                               role="explorer")
            self._absorb(task, res)
            task.status = "done" if res.ok else "failed"
            if not res.ok:
                task.note = res.reason or res.summary[:120]
            self.ledger.event("subagent_done", task=task.id, status=task.status,
                              turns=res.turns, artifacts=len(res.artifacts),
                              note=task.note[:90])
        if task.status == "failed" and task.attempts >= self.cfg.budget.max_coder_attempts:
            task.status = "blocked"
        return res

    def _run_write_task(self, task, role: str, injected: list):
        wt, branch = worktree.create_worktree(
            self.cfg.repo, task.id, self.integration, self.state.run_id)
        task.branch = branch
        # The acceptance suite is frozen for everyone except the agent that
        # wrote it. This is enforced by the workspace, not by the prompt.
        frozen = self.state.frozen_paths
        if role == "test_author":       # new tests go in new files; old ones stay as they are
            frozen = [f for f in worktree.git(self.cfg.repo, "ls-files").splitlines()
                      if self.state.mode == "brownfield" and TEST_PATH.search(f)]
        ws = Workspace(wt, writable=True, test_cmd=self.cfg.test_cmd, frozen=frozen)
        ws.baseline_failing = set(self.failing)

        try:
            res = run_subagent(kind="coder", task=task, workspace=ws, provider=self.provider,
                               ledger=self.ledger, budget=self.cfg.budget,
                               injected_contexts=injected, role=role)
        except (StopRequested, LLMError):
            self._salvage(task, ws, wt, branch)
            worktree.remove_worktree(self.cfg.repo, wt, branch)
            raise
        self._absorb(task, res)

        if res.ok:
            worktree.commit_all(wt, f"factory: {task.id} {task.title}"[:120])
            merged, detail = worktree.integrate(self.cfg.repo, branch, self.integration)
            self.ledger.event("integrate", task=task.id, ok=merged, detail=detail)
            task.status = "done" if merged else "failed"
            if merged and role == "coder":
                self.failing = set(ws.last_failing)
                if self.failing:
                    task.note = f"{len(self.failing)} acceptance test(s) still red, none newly broken"
            if not merged:
                task.note = detail
        else:
            task.status = "failed"
            task.note = res.reason or res.summary[:120]
        worktree.remove_worktree(self.cfg.repo, wt, branch)
        self.ledger.event("subagent_done", task=task.id, role=role, status=task.status,
                          turns=res.turns, artifacts=len(res.artifacts), note=task.note[:90])
        return res

    def _salvage(self, task, ws, wt, branch) -> None:
        """Keep a cut-off coder's work if the real tests say it is an improvement."""
        if task.kind != "coder" or not self.state.red_proof.get("failed"):
            return                      # before the red proof there is nothing to judge it by
        if not (ws.run_tests().startswith("TESTS PASS") or ws.made_progress()):
            return
        if worktree.commit_all(wt, f"factory: {task.id} (cut off) {task.title}"[:120]):
            task.status, task.note = "done", "cut off before it reported; the tests improved"
            merged, detail = worktree.integrate(self.cfg.repo, branch, self.integration)
            if merged:
                self.failing = set(ws.last_failing)
            else:
                task.status, task.note = "failed", detail
            self.ledger.event("integrate", task=task.id, ok=merged, detail="salvaged")

    def _absorb(self, task, res) -> None:
        """Knowledge artifacts into the context store; missing ones flagged."""
        for art in res.artifacts:
            self.state.add_context(task.id, art.get("name", "artifact"), art.get("body", ""))
        missing = [a for a in (task.artifacts_required or [])
                   if not any(c.name == a and c.task_id == task.id for c in self.state.contexts)]
        if missing:
            task.note = (task.note + f" | missing artifacts: {','.join(missing)}").strip(" |")

    # =====================================================================
    def _verify(self, reason: str):
        worktree.git(self.cfg.repo, "checkout", "-q", self.integration)
        ws = Workspace(self.cfg.repo, writable=False, test_cmd=self.cfg.test_cmd)
        ok, out = ws.run_tests()
        self.failing = ws.last_failing
        self.state.verify = {"ran": True, "ok": ok, "summary": out}
        (self.run_dir / "verify.txt").write_text(out, encoding="utf-8")
        self.ledger.event("verify", ok=ok, reason=reason[:70], tail=_tail(out))

    def _review(self, reason: str):
        diff_path = self.run_dir / "staged.diff"
        lines = worktree.stage_diff(self.cfg.repo, self.state.baseline_rev,
                                    self.integration, diff_path)
        if lines == 0:
            self.state.notes.append("review requested but the diff is empty")
            self.ledger.event("review", result="empty_diff")
            return
        worktree.git(self.cfg.repo, "checkout", "-q", self.integration)
        review.verify_fixes(state=self.state, repo=self.cfg.repo, provider=self.provider,
                            ledger=self.ledger, budget=self.cfg.budget)
        review.run_review(
            state=self.state, run_dir=self.run_dir, diff_path=diff_path,
            spec_path=self.run_dir / "spec.md", provider=self.provider,
            ledger=self.ledger, budget=self.cfg.budget,
        )

    # =====================================================================
    def _finish(self, status: str, summary: str):
        checks = gates.evaluate(self.state, self.cfg.gates)
        for g, ok, d in checks:
            self.ledger.event("gate", gate=g, passed=ok, detail=d)
        failed = [f"{g} ({d})" for g, ok, d in checks if not ok]

        if status == "done" and failed:
            self.state.notes.append("finish(done) refused by gates: " + "; ".join(failed))
            self.ledger.event("gate", gate="FINISH", passed=False,
                              detail="refused: " + "; ".join(failed))
            return None

        if status == "done" and self.cfg.gates.require_human_approval and not self.cfg.auto_approve:
            return self._halt("needs_human",
                              f"all gates pass - awaiting human approval to merge. {summary}",
                              gates=checks)
        return self._halt("done" if status == "done" else "blocked", summary, gates=checks)

    def _budget_exceeded(self) -> str:
        b = self.cfg.budget
        if self.state.turn > b.max_orchestrator_turns:
            return f"orchestrator turn limit reached ({b.max_orchestrator_turns})"
        if over := b.used_up(self.ledger.usage):
            return over
        if self.ledger.elapsed > b.max_wall_seconds:
            return f"wall-clock limit reached ({b.max_wall_seconds}s)"
        return ""

    def _halt(self, status: str, reason: str, gates_=None, **kw):
        checks = kw.get("gates") or gates_ or gates.evaluate(self.state, self.cfg.gates)
        self._save()
        ok, detail = worktree.restore(self.cfg.repo, self.original_branch)
        self.ledger.event("worktree", restored=ok, detail=detail, work_on=self.integration)
        if not ok:
            self.state.notes.append(
                f"repo left on {self.integration}: could not return to "
                f"{self.original_branch} ({detail})")
        return gates.halt(
            state=self.state, run_dir=self.run_dir, status=status, reason=reason,
            ledger=self.ledger, gates=checks, needs_you_path=self.needs_you,
        )

    def _save(self):
        self.state.save(self.run_dir / "state.json")
