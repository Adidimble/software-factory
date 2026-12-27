# Architecture

Every mechanism here exists because something in the open-source agentic-coding
ecosystem either proved it works or demonstrated the cost of its absence. This
document is the list, with the evidence and the line of code.

---

## 1. The orchestrator cannot touch code

**Problem.** An orchestrator with file tools stops delegating. It starts doing
the work itself — in a context window already full of someone else's problems —
and then grades its own output.

**Mechanism.** [`ORCHESTRATOR_TOOLS`](minifactory/schemas.py) contains
`dispatch_explorer`, `dispatch_coder`, `run_verification`, `request_review`,
`escalate`, `finish`. There is no read, no write, no shell. The constraint is
structural, not a prompt instruction, because prompt instructions erode under
pressure and tool lists do not.

**Where it was learned.** `Danau5tin/multi-agent-coding-system`, which reached
#13 on TerminalBench — above Claude Code at the time — with an orchestrator that
"never touches code directly… forcing proper delegation and verification."

---

## 2. The orchestrator is stateless

**Problem.** An accumulating conversation rots. Old tool output crowds out
current facts, a wrong conclusion from turn 2 stays "true" through turn 40, and
cost grows with the square of the run length.

**Mechanism.** [`RunState.render()`](minifactory/state.py) produces the
orchestrator's *entire* input, fresh, every turn. The `messages` list is always
exactly one user message. Its own prose goes to the ledger for humans and is
then discarded.

The consequence is the interesting part: **state cannot rot, because a stale
entry is edited out of the state rather than buried under newer turns.** If a
fact is not in the rendered state, it did not happen.

**Where it was learned.** Same project — it ships both a stateful and a
stateless orchestrator and benchmarks them against each other.

---

## 3. A context store with declared return artifacts

**Problem.** A subagent discovers something useful and it dies with the
subagent. The next one rediscovers it, differently, and now two agents disagree.

**Mechanism.** Every dispatch must name `artifacts_required`. The subagent's
`report` tool requires `{name, body}` pairs, which become rows in the context
store, addressable as `ctx_001`. A later dispatch injects them via
`context_refs` so the coder is *handed* what the explorer learned. Artifacts
that were demanded but not returned are flagged on the task
([`_dispatch`](minifactory/orchestrator.py)).

**Why it compounds.** The orchestrator declares the shape of knowledge *before*
the work, so discoveries accumulate in a usable form instead of as prose.

---

## 4. Ground truth is a command, not an opinion

**Problem.** The single most expensive failure in agentic pipelines: an agent
says it is done, downstream gates trust it, and the lie propagates.

**Mechanism.** Two layers.

- A coder calling `report(done=true)` when `run_tests` has not passed in its
  session gets an error back and is told to run the tests and report the real
  outcome ([`run_subagent`](minifactory/subagents.py)).
- `G2-verify` re-runs your test command on the integration branch independently
  ([`gate_verify`](minifactory/gates.py)). The agent's claim is not an input.

**Corollary.** No test suite, no factory. On a repo with weak tests this design
amplifies chaos, which is exactly what it should do — visibly, not silently.

---

## 5. The spec is a frozen, checkable artifact

**Problem.** A prompt is not reviewable, diffable, or traceable. Building the
wrong thing quickly is the most expensive failure mode there is.

**Mechanism.** [`prompts/spec.md`](minifactory/prompts/spec.md) produces
`AC-n:` criteria in EARS form, written to `spec.md` and never edited by an
implementer. `G1-spec` refuses a run whose spec has no testable criteria.
Each criterion must observe behaviour at the outermost surface the intent
names — not an internal proxy for it.

**Where it was learned.** `github/spec-kit` (157k ★), whose pipeline is
`constitution → specify → clarify → plan → tasks → analyze → implement →
converge`, and which calls its checklist step *"unit tests for English."*
`bmad-code-org/BMAD-METHOD` (57k ★) adds the EARS form and a written
"Ready for Development" standard.

---

## 6. The agent–computer interface is designed

**Problem.** Prompt tuning has a ceiling. Tool shape does not.

**Mechanism.** [`tools.py`](minifactory/tools.py):

- every `write_file` / `edit_file` runs a syntax check and returns the error
  **in the tool result**, where the model will actually read it;
- `edit_file` refuses a non-unique match rather than guessing which of three
  identical snippets you meant;
- reads are windowed and line-numbered, so findings can cite `file.py:12`;
- paths resolve against a root and anything escaping it is refused;
- the explorer has no write tools at all — privilege separation, not politeness;
- the test run sets `PYTHONDONTWRITEBYTECODE=1`, because a tracked `.pyc` that
  changes every run breaks branch switching and dirties every diff.

**Where it was learned.** SWE-agent's Agent–Computer Interface: purpose-built
tools with immediate feedback, which is what made the SWE-bench line of work
viable at all.

---

## 7. Isolation per task — and honesty about integration

**Problem.** Parallel agents stomp each other. Everyone solves this. Nobody
solves what comes next.

**Mechanism.** Each coder gets its own `git worktree` on `factory/<run>/<task>`,
branched from a per-run integration branch
([`create_worktree`](minifactory/worktree.py)). On success the branch is merged
with `--no-ff`. **On conflict the merge is aborted and the task fails with
`integration_conflict`**, surfaced to the orchestrator as a first-class state
transition it must handle.

**Why it is written this way.** Composing N individually-correct diffs is the
unsolved problem in this whole field. Pretending otherwise produces a broken
tree and a green report. Reporting it produces a blocked task and a human who
knows why.

---

## 8. Review is parallel, narrow, and reads a path

**Problem.** One "review this change" agent finds whatever is salient. Ask it
twice, get two different answers.

**Mechanism.** Three lenses run concurrently
([`review.py`](minifactory/review.py)), each with exactly one job —
[spec coverage](minifactory/prompts/lenses/spec_coverage.md),
[edge cases](minifactory/prompts/lenses/edge_cases.md),
[verification gaps](minifactory/prompts/lenses/verification_gap.md).

Each lens is handed **the path** to the staged diff, never the diff text.
Pasting an N-line diff into L prompts costs `N × L` tokens and tempts the model
to review its own summary of the change instead of the change.

The third lens matters most: it asks whether the green test suite means
anything, and specifically whether this diff weakened a test to make it pass.

**Where it was learned.** BMAD's review lenses, down to the detail that
"a launch prompt never carries diff text."

---

## 9. Severity is assigned by triage, not by the finder

**Problem.** A lens sees one slice and grades its own finding critical. Three
lenses find the same thing and you get three "critical" bugs. The next review
pass re-litigates all of them and the run never terminates.

**Mechanism.** [`record_finding`](minifactory/state.py) matches on
location + claim: a finding already recorded keeps its verdict and is marked
`carried` rather than added again. Severity comes from
[`_triage`](minifactory/review.py), centrally — and a finding with no concrete
failure scenario is `dismissed`, because that is an opinion, not a bug report.

You can watch this in the mock run: three lenses report, one `find_001` exists.

**Where it was learned.** BMAD's Review Triage Log, which carries verdicts
across loopbacks so the same row is "never patched or deferred again."

---

## 10. Everything terminates

**Problem.** Agents loop. Loops cost money. A run that never ends also never
reports, which is worse than failing.

**Mechanism.** [`Budget`](minifactory/config.py) caps orchestrator turns,
subagent turns, lens turns, coder attempts per task, dollars, and wall-clock.
[`_budget_exceeded`](minifactory/orchestrator.py) is checked before every turn
and HALTs with `budget_exhausted`.

---

## 11. HALT writes a terminal status to two places and checks they agree

**Problem.** An unattended run that exits without a terminal status is
indistinguishable from a crash, and whatever reads the result — CI, a
dashboard, a person — guesses.

**Mechanism.** [`halt()`](minifactory/gates.py) writes `result.json` and
appends to `report.md`, then re-reads both and asserts they match. Terminal
statuses are `done`, `blocked`, `needs_human`, `budget_exhausted`, `failed`.

**Where it was learned.** BMAD's HALT protocol, which verifies on disk
"so orchestrators reading either location agree."

---

## 12. The human gate, and the queue that feeds it

**Problem.** If agents produce 10× the diffs, the humans reviewing them are now
10× the bottleneck. Throughput is not the constraint; attention is.

**Mechanism.** `finish(done)` with `require_human_approval` does not return
`done`. It returns `needs_human` and appends a line to `runs/needs_you.md` with
the reason and a path to the report. `minifactory queue` is what a person reads
in the morning. Pass `--auto-approve` to turn it off, deliberately.

And the gates outrank the orchestrator: a `finish(done)` with a closed gate is
**refused**, logged as `gate=FINISH passed=False`, and the run continues. An
agent cannot talk its way past a predicate.

**Where it was learned.** Orca's "Needs you" queue; GitLab's governed software
factory.

---

---

## 13. The request is read before it is answered

**Problem.** "Make me a calculator" is not a defect in the user. People
describe software the way they describe a chair: by naming it, assuming the
listener knows what a chair is. A factory that answers only the literal words
builds something that adds and nothing else. A factory that fills the gaps
silently builds something the user would have vetoed in five seconds.

**Mechanism.** [`intake.py`](minifactory/intake.py) splits the request in two
before anything else happens.

- **Stated requirements** are copied **verbatim** into `REQ-n` - the user's own
  words, uncleaned - with the factory's reading recorded separately and clearly
  labelled as the factory's. Everything downstream elaborates, and elaboration
  drifts; the quote is the fixed point a human can check the finished work
  against. Tidy it up and that check is gone.
- An **archetype** supplies the conventional shape of the thing, from
  [archetypes/](minifactory/archetypes/) - plain markdown, no code.

For a bare request the stated list is **empty**, and that is the correct
output, not a failure to try hard enough. The prompt says so explicitly,
because a model asked to extract requirements will otherwise invent them to
look thorough, and inventions poison the coverage gate in §14.

---

## 14. Stated beats conventional, and a gate proves it

**Problem.** The thing a user actually notices is their own request being
dropped. Everything else is forgivable; that is not.

**Mechanism.** Every acceptance criterion carries a provenance tag -
`stated` / `inferred` / `assumed` - and a `covers` list of REQ ids.
[`gate_coverage`](minifactory/gates.py) (G0) refuses the run if any stated
requirement has nothing pointing at it.

```
G0-coverage  the request stated no specifics; nothing to cover
G0-coverage  all 2 stated requirement(s) covered
G0-coverage  stated but uncovered: REQ-2 "and percentage support"   ← run blocked
```

This is what turns "if they mention details, it should have those too" from a
hope about the prompt into a property of the system.

---

## 15. Every supplied default is written down, with its reasoning

**Problem.** Supplying defaults is correct and unavoidable. Supplying them
*silently* is how a factory produces a week of wrong work.

**Mechanism.** The spec emits an assumption per decision, each with a
`because`, each flagged `load_bearing` when reversing it would change the
architecture rather than add a function:

```
* ASM-1  A library plus a CLI, not a GUI or a web app.
         because: no interface was named, and a GUI is a different project
           ASM-3  IEEE double precision; no rounding policy.
         because: nothing in the request mentions money or accounting
```

An assumption is not an apology. It is a decision, surfaced so it costs five
seconds to overturn instead of a week. The list is in the spec, in
`result.json`, and printed at the end of every run.

Open questions get the same treatment: recorded with the default taken, and the
run proceeds. `--interactive` asks at most three, once, up front. A factory
that blocks on a prompt is not a factory.

**Where it was learned.** spec-kit's `clarify` step, which asks a bounded
number of targeted questions and encodes the answers back into the spec.

---

## 16. Ground truth is manufactured before the code exists

**Problem.** The toy version of this factory assumed a test suite already
existed. Real requests do not come with one, and the moment an agent writes
both the code and its tests, the tests stop being evidence - they were derived
from the same misunderstanding they are supposed to catch.

**Mechanism.** Four steps, in this order, none of them optional.

1. **Scaffold** writes the layout and stubs that `raise NotImplementedError`.
   Not empty functions: an empty function returns `None` and may accidentally
   satisfy a weak test.
2. **A separate test-author agent** writes the acceptance suite from the spec,
   with its own prompt and no implementation in front of it. In a greenfield
   build that isolation is structural - there is nothing to look at.
3. **The red-first proof** runs the suite against the stubs.
   [`gate_red_first`](minifactory/gates.py) (G2a) refuses the run unless it
   **fails**. A suite that passes against stubs asserts nothing, and this is
   the cheapest check in the entire system.

   Red alone is not proof, though. A test command is also red when it finds no
   tests, hangs, or was failing already. So it runs once before the suite is
   added and once after, and the gate wants a failure that is new. What it
   cannot tell, it refuses.
4. **Freeze.** The suite's paths go into `state.frozen_paths`, and
   [`Workspace._require_write`](minifactory/tools.py) refuses any write to
   them:

   > `tests/acceptance/test_acceptance.py is FROZEN: it is the acceptance suite
   > that defines whether your work is correct... If you believe a test is
   > wrong, stop and report done=false naming the test and why.`

A tool-level refusal, not a prompt instruction, because this is the single most
expensive hole in agentic coding: an agent that cannot fix the code edits the
test until it goes green, and every gate downstream then trusts a green run
that proves nothing.

Brownfield gets an extra step before (2): a read-only explorer establishes how
the acceptance suite must import the code, so the test author is not guessing
import paths. Note the honest limit - in brownfield the test author *could*
read the implementation. Ordering and its prompt discourage it; only greenfield
makes it impossible.

---

## 17. A fourth lens for the assumptions

**Problem.** The assumption list is only worth writing if something checks it
against the code that was actually produced.

**Mechanism.** [assumption_risk](minifactory/prompts/lenses/assumption_risk.md)
runs beside the other three and asks one question per assumption: did it
survive contact with the code? It reports a decision the code took that is
nowhere in the list, an assumption the implementation contradicts, one labelled
cheap that turned out to be load-bearing - and the subtle one: a stated
requirement honoured in letter but not in substance, where the function exists
and the test passes but a person who wrote those words would not recognise the
result.

---

## 18. Phases are code; strategy is model-driven

**Problem.** "Let the agent decide" is the right answer for sequencing
exploration and implementation, and the wrong answer for whether to write tests
at all.

**Mechanism.** [`Factory.run`](minifactory/orchestrator.py) splits the two.
Intake, spec, scaffold, test authoring and the red-first proof are fixed Python
with no model discretion. Only after G2a passes does the stateless orchestrator
loop start, with its six actions. A factory that *can* skip writing tests
eventually will, on the turn where the budget is tight and the task looks easy.


## 19. The pull request body is the contract, not a summary

**Problem.** A factory that opens a pull request and then reviews it has a
closed loop only if both ends agree on what was promised. In practice the
review agent re-derives intent from the diff, which means it checks whether the
code is self-consistent — not whether it is what anyone asked for. Everything
the intake phase learned (the verbatim quotes, the provenance tags, the
assumption ledger) is thrown away at exactly the moment it would pay off.

**Mechanism.** [`delivery.pr_body`](minifactory/delivery.py) writes the full
spec into the PR description inside `<!-- minifactory:spec -->` markers, below
the human-readable section. [`prcheck.gather_requirements`](minifactory/prcheck.py)
reads it straight back out. The rubric the checker grades against is the same
object the builder was held to — byte for byte, not a paraphrase.

The human half of the body is ordered for a reader who will give it ten
seconds: what was asked (quoted), the gate table, the stated requirements with
the criteria covering them, then the assumptions with their reasoning and a
mark on the load-bearing ones. The assumption ledger is the part that earns the
review: it is where a reviewer finds the decision they would have made
differently, which the diff alone would never have surfaced.

**Fallback chain.** Not every PR comes from the factory, so the rubric degrades
in a stated order: the spec block → the bodies of issues the PR says it closes
(`Fixes #42`) → the PR's own title and description. Which one was used is
printed and recorded. A reviewer who knows the rubric was only the PR title
reads the verdict differently, and should.

> Build-time paths are stripped from the body before it is posted
> ([`_clean`](minifactory/delivery.py)). A traceback quoted from a gate carries
> the absolute path of the machine that ran the build, which is noise to a
> reviewer and a small leak to everyone else.


## 20. The verdict is computed, and that is the whole point

**Problem.** Ask a model "should this be merged?" and you get an agreeable
answer, especially about work another agent produced. The failure is not that
the model lies — it is that the question has no ground truth in it, so the
answer is a disposition rather than a finding.

**Mechanism.** [`prcheck.decide`](minifactory/prcheck.py) is nine lines of
Python over evidence that was gathered before any verdict was contemplated:

```python
if result.tests["ran"] and not result.tests["ok"]:
    return "request_changes"
if result.by("blocker"):
    return "request_changes"
if result.by("important"):
    return "comment"
return "approve"
```

The lenses report findings. They never report a verdict, and are not asked for
one. A red test suite outranks six clean reviews, and no amount of model
confidence moves it.

**Honest about what it does not know.** Without `--test-cmd` the first clause
cannot fire, so the review says so in its own header: *tests not run — pass
`--test-cmd` to make the verdict binding*. An unrun suite is absence of
evidence, not evidence of health, and the output is required to distinguish
those two.


## 21. Deterministic findings before model findings

**Problem.** Some defects are pattern matches, and a model is the wrong tool
for them: it finds a committed credential on most runs and misses it on some,
and you cannot tell which run you got. The non-determinism is the problem, not
the accuracy.

**Mechanism.** [`checks.scan`](minifactory/checks.py) runs over the diff's
added lines before any lens starts. Credentials by provider pattern *and* by
Shannon entropy on long opaque strings; shell and SQL assembled by string
concatenation; `pickle.loads`, `yaml.load`; TLS verification disabled; debug
flags and wildcard CORS left on; dependency files touched; assertions deleted;
code files changed with no test assertion added anywhere in the diff.

Two details that keep it useful rather than noisy:

- **Placeholders are excluded.** `AKIAIOSFODNN7EXAMPLE`, `xxxx`, `changeme`,
  `your-key-here` are documentation, not a leak. A scanner that cries wolf on
  every README is turned off within a week, and then it catches nothing.
- **Only added lines are scanned.** A secret appearing on a `-` line is the
  fix, not the finding.

Its signals enter triage as findings with `confidence: certain` and
`source: scan`, so a lens that independently reports the same location is
deduplicated against them rather than echoing them.


## 22. Six lenses, one job each, and triage holds the severity

**Problem.** "Review this PR thoroughly" produces a thorough-sounding list in
which the real blocker sits fourth, below two style notes. Breadth and ranking
are different jobs and a single pass does neither.

**Mechanism.** Six single-job reviewers run in parallel
([`prcheck.LENSES`](minifactory/prcheck.py)), each with its own prompt in
[`prompts/pr/`](minifactory/prompts/pr/): business requirements · regression
risk · security · correctness · test quality · operational readiness. Each is
handed the diff **by path**, staged into the repository under
`.minifactory-review/` along with the rubric and the deterministic signals —
never pasted into a launch prompt. They are rooted at the PR head with
read-only file, grep and list tools, so a claim about the diff can be checked
against the rest of the repository before it is made.

[`prcheck._triage`](minifactory/prcheck.py) then decides severity centrally,
because a lens cannot rank its own finding against findings it never saw:

- a `blocker` held with `possible` confidence becomes `important`, and an
  `important` held with `possible` becomes a `nit` — **one step, not two**
  (an `if`/`if` pair instead of `if`/`elif` demotes an unsure blocker straight
  to a nit, which is how a real defect gets buried);
- a failure scenario under 25 characters is a worry, not a finding, and is
  dropped — the lens prompts ask for an input and a wrong result, and this is
  the predicate that enforces it;
- the same defect at the same location is one row however many lenses saw it,
  and the row keeps the first lens that found it.

**Where the check agent runs.** [`forge.py`](minifactory/forge.py) has three
backends behind one interface: `GitHubForge` (the `gh` CLI), `DryRunForge`
(reads are real, writes are recorded to disk), and `LocalForge` (a pull request
that exists only as two local branches). The last one matters more than it
looks: it means the full review — tests, scan, six lenses, triage, verdict —
can be exercised offline against a branch, so what you see in a dry run is what
the real PR gets.

> Writes are opt-in. Nothing is pushed, opened or commented without `--post`.
> The factory also never merges: the verdict is `approve`, `comment` or
> `request_changes`, and a human presses the button.


## 23. A run belongs to its folder, not to whoever started it

Everything about a run lives in `runs/<id>/`: request, state, ledger, spend,
result. Whether it is alive is an operating-system lock on `runs/<id>/lock`,
which the system releases even if the process is killed, so a crashed run can
never look like a running one. The web interface is a reader of that folder plus
a launcher of the same commands, which is why it can be closed mid-run.

- **Stop** is a file, checked between model calls, so a run never stops
  half-way through a write.
- **The spending limit** is checked before every model call. Calls already in
  flight finish, so a run can end slightly over, never by a whole phase.
- **Resume** skips finished phases and deletes the previous PR check, because
  that verdict was about code the run may now change.
- **Approval** halts after the spec and before the first test: the last cheap
  moment to find out the request was misread.
- **The account** is fixed when the run is created and passed to every GitHub
  call. Switching accounts in the meantime cannot redirect a publish.

## 24. The interface treats its own page as the only trusted caller

It can spend money and push code, so a page open in another tab must not be able
to drive it. It binds to 127.0.0.1, checks `Host` (DNS rebinding), requires a
per-session token on every API call, and sends a content policy that allows no
outside script. Repository and model text reaches the page as text, never as
HTML. User text reaches the command line after `--` or as `--flag=value`, so a
prompt cannot become an option.

An issue is text a stranger may have written. It is put in the prompt box for
the person to read and edit, never sent straight to a run. When it is quoted in
the pull request, hidden markers are escaped (they could pose as the spec block
the PR check trusts) and issue references are broken, so only the chosen issue
closes on merge.

## 25. A finding you want fixed is just another gate

**Fix these** adds no second build path. Each ticked finding becomes an open
`must_fix` row in the triage log, and the existing rules do the rest: G3 refuses
to finish while one is open, a coder is sent, and a different agent closes it by
pointing at the line that handles it. Then the whole PR check runs again.

- **Unticked means accepted.** Otherwise every round raises the same nits and
  the loop never ends. The review lists what was left, so a reader of the pull
  request sees a decision and not a gap. A blocker is never silenced, and
  accepting one added dependency does not accept the next.
- **A missing test is fixed by a test.** Everywhere else a new test alone does
  not close a finding. The frozen suite stays frozen; new tests go in new files.
- **Every round can be undone.** It starts with a snapshot, because a failed
  round must not cost you a version that was good enough to publish. The undone
  commits stay on a `factory/undone-...` branch.
- **An open pull request is updated, never forced.** Commits other people pushed
  to the branch are included first. If both sides moved, it stops and says so.
  Nothing is sent until you press the button.

## 26. The AI is a part you can swap

The rest of the factory asks for a `strong` or a `fast` model and gets back named
actions. Which company answers is one row in [ais.py](minifactory/ais.py).

- **No AI is given tools.** It is asked for its next actions as JSON; this process
  checks them against the same schemas and carries them out. So path guards,
  frozen files and worktrees do not depend on whose model it is. It is also the
  only form they all share: some models refuse tool calls on the common chat
  endpoint, and the apps accept nobody else's tools. A bad answer goes back once
  or twice with the reason; after that the run stops and can be continued.
- **The apps are agents, and are treated as such.** Codex, Gemini CLI and Copilot
  start in an empty folder with their own tools, servers and settings off. Where
  the app reports what it did, an answer in which it used a tool is thrown away.
  Copilot does not report that, so there the switches are the only guard.
- **A limit has to be able to stop something.** Dollars only work when every call
  has a known price. Otherwise the run is limited by calls, and says so.
- **Accounts are explicit.** A key is used only for the AI chosen by name.
  Copilot gets the token of the run's own GitHub account, never whichever account
  `gh` has active.
- **Keys stay away from generated code.** The project's tests run without any AI
  or GitHub key in their environment, and each app sees only its own.
- **Credit follows the work.** Commits and pull requests name the AI that did it.
  Only Claude gets a co-author address; a guessed one could credit a stranger.

## What this does not solve

Stated plainly, because a factory that hides its limits is worse than one that
has them.

- **Integration.** We isolate and we report conflicts. We do not compose
  independently-good diffs into one coherent change. Nobody does.
- **Review throughput.** The lenses reduce what a human must read. They do not
  remove the human, and the human is still the bottleneck.
- **Spec drift.** The spec is frozen for a run. Across many runs it drifts from
  the code. spec-kit added a `converge` command for exactly this and all it does
  is re-diff and append more tasks — an acknowledgement, not a solution.
- **Cross-run learning.** The context store dies with the run. Nothing carries
  forward. Projects that claim otherwise have not shown it works.
- **Test-author isolation in brownfield.** Greenfield makes it structural -
  there is no implementation to look at. Brownfield relies on ordering and a
  prompt rule, which is weaker, and we say so rather than claiming otherwise.
- **Archetype coverage.** Five archetypes. A request outside them falls back to
  `library`, which is thin on purpose. The honest fix is writing the archetype,
  not stretching one that nearly fits - stretching it supplies defaults that
  are quietly wrong, which is worse than supplying none.
- **Assumption quality.** The factory records what it decided. It cannot know
  which of those decisions you would have objected to. The list is a prompt for
  a human, not a substitute for one.
- **Every AI being equally good.** The gates are the same for all of them, so a
  weak model does not get bad work through. It fails, or runs into its limit.
- **Cost prediction.** We cap spend. We cannot forecast it before the run.
- **Reviewing a PR nobody specified.** When a pull request carries no spec
  block and closes no issue, the rubric is its own title and description — so
  the business-requirements lens is grading the change against the author's
  summary of the change. It still catches a summary that does not match the
  diff, which is worth something, but it cannot catch a change that does the
  wrong thing and says so accurately.
- **Self-review.** The check agent reviews work built by sibling agents on the
  same models. Separate prompts, separate contexts and a computed verdict
  reduce the correlation; they do not make it zero. A blind spot shared by the
  builder and the reviewer stays a blind spot, and this is the argument for
  keeping the human on the merge button.
- **Weak codebases.** No tests means no ground truth means no factory. This
  design works best where discipline already exists, which is the honest and
  slightly disappointing truth about all of them.

## Where to go next

In rough order of value:

1. **A failing-test-first task type.** Make the coder write the failing test
   before the fix, so `G2-verify` proves the bug existed.
2. **Persist the context store across runs**, keyed by repo, and measure
   whether it actually helps. Measure, do not assume.
3. **A fourth lens for your domain** — security, API compatibility, migrations.
   One job each. Add it in [`LENSES`](minifactory/review.py).
4. **An eval set.** Twenty real tasks from your repo's history, scored on gate
   outcomes. Without this, every change to the prompts is a vibe.
