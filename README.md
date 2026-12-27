# minifactory

A software factory you can read in one sitting. Point it at a GitHub repository
and give it a sentence; get a specified, tested, reviewed pull request — with an
explicit list of every assumption it had to make to get there, and a second
agent that checks the result against what was actually asked for.

```bash
# the whole loop, without touching GitHub: build it, write the PR, check the PR
python -m minifactory.cli build "make me a calculator" \
  --repo you/calc --new-repo --mock --check
```

That request says almost nothing. The factory builds the whole conventional
thing anyway, and tells you exactly what it decided on your behalf:

```
  BUILD    greenfield / calculator / python
  STATED REQUIREMENTS  (none - the request was open-ended)
  ASSUMPTIONS SUPPLIED  (veto any and re-run)
         * ASM-1  A library plus a CLI, not a GUI or a web app.
         * ASM-2  Individual operations, not a string expression parser.
           ASM-3  IEEE double precision; no rounding or decimal policy.
           ASM-4  Nothing is persisted to disk.
           ASM-5  No history, memory or undo.
           ASM-6  No scientific functions: no powers, roots, trig or logs.
           (* = load-bearing: reversing it changes the architecture)
  GATES
           PASS  G0-coverage   the request stated no specifics; nothing to cover
           PASS  G1-spec       5 criteria (5 assumed)
           PASS  G2a-redfirst  suite failed against stubs as required (5 new failing test(s))
           PASS  G2-verify     tests pass on the integration branch
           PASS  G3-review     no open must_fix findings
```

Now say more, and watch what changes:

```bash
python -m minifactory.cli run \
  "build me a calculator with a history feature and percentage support" \
  --repo build/calc2 --new --mock
```

```
  STATED REQUIREMENTS
           [AC-6]  "with a history feature and"
           [AC-7]  "feature and percentage support"
  ASSUMPTIONS SUPPLIED
         * ASM-1  A library plus a CLI, not a GUI or a web app.
         * ASM-2  Individual operations, not a string expression parser.
           ASM-3  IEEE double precision; no rounding or decimal policy.
           ASM-4  Nothing is persisted to disk.
  GATES
           PASS  G0-coverage   all 2 stated requirement(s) covered
           PASS  G1-spec       7 criteria (5 assumed, 2 stated)
```

Two things happened. The stated requirements were quoted **in the user's own
words**, and a gate now refuses the run unless each one is covered by an
acceptance criterion. And `ASM-5 "No history"` disappeared, because it is no
longer an assumption — it was asked for.

The resulting projects differ accordingly:

```
build/calc  → add, divide, multiply, subtract                        5 tests
build/calc2 → ... plus Calculator().history() and percent_of()       11 tests
```

Both suites pass. Neither was written by the agent that wrote the code.

## The rule

> **Anything stated wins. Anything unstated gets the conventional answer, written down.**

Both halves are load-bearing. A factory that builds only the literal request
produces a calculator that adds and nothing else. A factory that fills the gaps
silently produces work you would have vetoed in five seconds. So it fills them,
and hands you the list.

## The pipeline

```
  "make me a calculator"
        │
   ┌────▼──────────────────────────────────────────┐
   │ 1 INTAKE    what did they actually SAY?       │  verbatim quotes → REQ-n
   │             which archetype is this?          │  priors from archetypes/
   │             which stack?                      │
   ├───────────────────────────────────────────────┤
   │ 2 SPEC      stated → acceptance criteria      │  G0: every REQ covered
   │             unstated → defaults + ASM-n       │  G1: criteria are testable
   ├───────────────────────────────────────────────┤
   │ 3 SCAFFOLD  layout + stubs that raise         │  greenfield only
   │             (brownfield: map the imports)     │
   ├───────────────────────────────────────────────┤
   │ 4 TESTS     written from the SPEC, by an      │  → then FROZEN
   │             agent that has seen no code       │
   ├───────────────────────────────────────────────┤
   │ 5 RED PROOF the suite must FAIL on stubs      │  G2a: or it asserts nothing
   ├───────────────────────────────────────────────┤
   │ 6 BUILD     stateless orchestrator:           │  G2: your test command
   │             explore → code → verify → review  │  G3: no open must_fix
   └────┬──────────────────────────────────────────┘
        ▼
   HALT  →  needs_you queue
```

Steps 1–5 are **fixed, in code**. They are not strategic decisions, and a
factory that *can* skip writing tests eventually will. Step 6 is model-driven,
because there the order genuinely depends on what gets found.

## Five gates, and they outrank the agent

| Gate | Refuses |
|---|---|
| **G0-coverage** | a stated requirement with no acceptance criterion pointing at it |
| **G1-spec** | criteria that are not in testable (EARS) form, or no public surface |
| **G2a-redfirst** | an acceptance suite that *passed* before the code existed, or that nothing shows ever ran |
| **G2-verify** | your real test command failing on the integration branch |
| **G3-review** | an unresolved `must_fix` finding |

`finish(done)` past a closed gate is logged as `gate=FINISH passed=False` and
refused. A failing test command is not enough for G2a either: it runs once
before the new suite is added and once after, and a failure has to be new. This
one is always red, so the run stops there, before any code is paid for:

```bash
python -m minifactory.cli run "make me a calculator" --repo build/x --new --mock \
  --test-cmd "python -c \"import sys; sys.exit(1)\""
```

## Teaching it a new domain

No Python. Drop a markdown file in [archetypes/](minifactory/archetypes/):

```markdown
```json
{"name": "scraper", "summary": "...", "triggers": ["scrape", "crawl"],
 "stack_default": "python"}
```
## What a scraper means when nobody says
...
## Things to flag as assumptions when unstated
...
```

Same for [stacks/](minifactory/stacks/) — Python and Node ship; each declares
its layout, test command and acceptance path. Shipped archetypes: `calculator`,
`cli-tool`, `rest-api`, `todo-app`, and `library` (the thin fallback that never
wins on keywords).

## Connected to GitHub

Two commands close the loop. One turns a sentence into a pull request; the other
decides whether a pull request should be merged.

```bash
# work in an existing repository and raise a PR
minifactory build "add rate limiting to the upload endpoint" \
  --repo acme/api --test-cmd "pytest -q" --post

# start a brand-new repository and raise the first PR into it
minifactory build "a CLI that converts CSV to JSON" \
  --repo acme/csv2json --new-repo --post

# check any pull request - the factory's or a colleague's
minifactory review 128 --repo acme/api --test-cmd "pytest -q" --post
```

**Nothing is written to GitHub unless you pass `--post`.** Without it the run is
a dry run: the repository is read, the work is really built and really tested on
a local branch, and the exact PR body is written to the run directory for you to
read. `--post` is the only thing that pushes, opens or comments.

`build --check` runs the check agent on the result. It works in a dry run too —
the branch is reviewed exactly as the pull request would be, same lenses, same
scan, same test command.

When a dry run looks right, send that exact result without rebuilding it:

```bash
minifactory publish <run-id> --repo you/name --new-repo
```

It refuses to create a repository unless `gh` is signed in as its owner.

### What goes in the pull request

The body is the contract, not a courtesy. It carries what you asked for quoted
verbatim and mapped to the criteria covering it, every assumption with its
reasoning and whether it is load-bearing, the gate table, the red-first proof —
and the full spec inside a machine-readable block.

That block is what the check agent reads back. The thing that was promised is
the thing that gets checked.

### What the check agent does

```
PR #128  Add rate limiting to the upload endpoint
VERDICT  REQUEST CHANGES
TESTS    FAIL - FAILED (failures=1)
RUBRIC   the minifactory spec block in the PR body
FINDINGS 1 blocker / 2 important / 3 nit     $0.41
```

In order:

1. **Ground truth first.** Your test command runs at the PR head. Nothing a
   model says later can overrule a red suite.
2. **A deterministic scan** of the diff: credentials by pattern *and* entropy
   (with placeholders like `AKIAIOSFODNN7EXAMPLE` excluded), shell and SQL
   built by string concatenation, unsafe deserialisation, TLS verification
   turned off, debug flags left on, dependencies added, assertions deleted,
   code landing with no new test. Regex findings are cheap, repeatable, and not
   subject to a model having an off day.
3. **Six lenses in parallel**, each given one job and the diff *by path*, never
   pasted into a prompt: does it deliver the business requirement · what that
   worked might stop working · what an attacker can reach · where the bug is ·
   does green mean anything · what happens on deploy.
4. **Central triage.** Severity is decided in one place, not by the lens that
   found it. A blocker nobody is sure of becomes an important finding. A
   "failure scenario" under 25 characters is a worry, not a finding, and is
   dropped. The same defect seen by three lenses is one row.
5. **The verdict is computed, not asked for:**

   ```python
   if tests.ran and not tests.ok:  return "request_changes"
   if findings.blocker:            return "request_changes"
   if findings.important:          return "comment"
   return "approve"
   ```

   Step 5 is the one to notice. A model asked "should this merge?" will answer
   agreeably, especially about work a sibling agent produced. This verdict is a
   function of red tests and surviving blockers, so it cannot be talked round.

Without `--test-cmd` the review still runs, but says so plainly: *tests not run
— pass `--test-cmd` to make the verdict binding.*

The rubric comes from the strongest source available, in order: the spec block
in the PR body → the bodies of any issues the PR says it closes → the PR's own
title and description. Which one it used is printed, and goes in the review.

## The interface

```bash
python -m minifactory.cli ui        # opens http://127.0.0.1:8787
```

Pick a GitHub account and a repository (or name a new one), describe what you
want, choose the AI, and set a limit. The run writes its spec and waits: approve it,
or say what to change. Then watch the stages, stop or continue the run, read
the result, and publish it as a pull request. **Needs you** lists everything
waiting on you in any repository. `Try a demo run` walks through it for free.

- **Factory floor** shows every run at the station it has reached: spec, tests,
  build, review, PR check, pull request. The belt moves only while something runs.
- **A run's page** has its result, spec, code changes and activity, plus the crew:
  who is working now, and what each stage has cost.
- **History** searches every run.

- **AI** lists every AI the factory can work with, what is ready, and how to set
  up the rest. Test one, choose its models, and make it the one for new work.

Each stage keeps one colour everywhere, and there is a dark and a light theme.

**Fix these** sends PR check findings back to the builder. Tick the ones you
want, add anything else in your own words, and it fixes them, has a separate
reader confirm each one, and runs the PR check again. It works before you
publish and while the pull request is open; then the button becomes **Update
pull request**. What you leave unticked counts as accepted and is not raised
again, except a blocker. **Undo these fixes** returns to the version before.

Choosing an existing repository also lists its open issues and pull requests.
**Work on this** turns an issue into a request you can edit first, and merging
the resulting pull request closes the issue. Pull request state, checks and
reviews refresh on their own; failing checks and requested changes appear under
**Needs you**.

To limit the factory to certain GitHub accounts, for example when a work login
is on the same computer, create `accounts.json` next to this file:
`{"only": ["your-account"]}`. Every other account is hidden and refused.

- One run works on a repository at a time, and two overall. The rest queue.
- Runs are separate processes. Closing the browser or the server leaves them
  going; the page picks them up again. If the computer sleeps, a run can lose
  its connection. It then shows as interrupted and can be continued.
- Nothing reaches GitHub until you press Publish or Update, and the button names the
  account, repository and visibility it will use.
- The server listens on this computer only and refuses calls from other sites.
- An API key typed into the page stays in memory until the factory closes. It is
  not saved, shown again, or visible to the tests of the project being built.

## Commands

```bash
minifactory ui         [--port 8787] [--no-browser]
minifactory build "<intent>" --repo OWNER/NAME [--new-repo] [--public]
                             [--base BRANCH] [--post] [--check]
                             [--test-cmd "..."] [--stack python|node]
                             [--interactive] [--mock] [--max-usd 5.00]
                             [--approve-spec]          # pause once the spec is written
                             [--issue N]               # merging the PR closes issue N
minifactory resume <run> [--approve-spec | --revise "..."] [--max-usd N] [--note "..."]
minifactory resume <run> --fix F-1,F-4 --check          # fix PR check findings
minifactory undo-fix <run>   # back to the version before the last fixes
minifactory publish <run>    # send a finished, checked run to GitHub, or update its PR
minifactory review <pr> --repo OWNER/NAME [--test-cmd "..."] [--post]
minifactory ais [--test NAME]                            # which AIs are ready

# build, resume, review and run also take:
#   --ai NAME  --model LEAD  --fast-model WORKER  --ai-url URL  --max-calls N

minifactory run "<intent>" --repo PATH [--new] [--stack python|node]
                           [--interactive] [--mock] [--auto-approve]
                           [--test-cmd "..."] [--max-usd 2.00]
minifactory show       # last run: build, requirements, assumptions, gates, spec
minifactory queue      # what is waiting on a human
```

`run` is the same factory against a local directory, with no GitHub involved.
`build` is `run` plus a clone, a push and a pull request.

Needs the [GitHub CLI](https://cli.github.com/) authenticated (`gh auth login`)
for anything that touches GitHub. `run`, `show` and `queue` never do.

`--interactive` asks the material open questions once, up front. Without it the
run proceeds on the defaults and records them — a factory that blocks on a
prompt is not a factory.

`--mock` scripts **the model**, and that includes the reviewers: findings in a
mock review are canned text, not an assessment of the code. Worktrees, the test
run, the red-first proof, the diff scan and the gates are real. It builds a
greenfield calculator. The one existing codebase it can change is the bundled
example; for any other brownfield repo, run live.

```bash
python -m minifactory.cli run --mock --repo example \
  "Add division to the calc library, with a clear error when dividing by zero"
```

A `--test-cmd` of your own must run the tests the factory adds. G2a reads the
names of failing tests from unittest, pytest, `node --test` and the Android
verifier. With any other runner it needs your suite to be green to begin with.

## Running it live

```bash
python -m minifactory.cli ais                     # what is ready here, and what the others need
python -m minifactory.cli ais --test codex        # one tiny real call to each of its models

python -m minifactory.cli build "add rate limiting to the upload endpoint" \
  --repo acme/api --test-cmd "pytest -q" --ai codex --max-usd 2.00 --post --check
```

### Choosing the AI

| `--ai` | Needs | Who pays | Limited by |
|---|---|---|---|
| `claude` | Claude Code, signed in | your Claude plan | dollars |
| `codex` | OpenAI Codex, signed in | your ChatGPT plan | dollars, at API prices |
| `gemini` | Gemini CLI, signed in | your Google plan | AI calls |
| `copilot` | Copilot CLI and a GitHub account with Copilot | your Copilot plan | AI calls |
| `anthropic` | `ANTHROPIC_API_KEY` and `pip install anthropic` | per use | dollars |
| `openai` | `OPENAI_API_KEY` | per use | dollars |
| `google` | `GEMINI_API_KEY` | per use | dollars |
| `openrouter` | `OPENROUTER_API_KEY` | per use | dollars |
| `ollama` | Ollama running, `--model` | free | AI calls |
| `custom` | `--ai-url`, `--model`, maybe `MINIFACTORY_AI_KEY` | depends | AI calls |

Without `--ai` it uses `MINIFACTORY_AI` if that is set, otherwise the first
installed app in this order. An API key in the environment never changes the
choice, so it cannot change who pays.

`--model` is the lead: it reads the request, writes the spec and decides.
`--fast-model` is the worker: it writes the code and reviews it. Any model name
works. One without a known price is limited by `--max-calls` instead of dollars.
`resume` keeps the run's AI unless you pass another, which is how you carry on
when one reaches its usage limit. Defaults and prices are in
[ais.py](minifactory/ais.py) and [config.py](minifactory/config.py).

**What has been proven.** Claude Code has done full builds. The path that
OpenAI, Google, OpenRouter, Ollama and `custom` share has done one
full build of a small app, start to finish, with nothing but plain HTTP answers
(39 calls; Claude models stood behind the service, so OpenAI's and Google's own
models have not been tried yet).
Codex, Gemini CLI and Copilot are written from their documentation and tested
against stand-ins, not yet against the real programs: run `ais --test` first.

Your repo is left on the branch it started on. Work lives on
`factory/int-<run-id>` — pushed and opened as a pull request by `build --post`,
or left for you to inspect by `run`. The factory never merges anything.

### Android projects

The `android` stack is tested without an Android SDK: `aapt2` links the
manifest and resources, `javac` compiles against the real AOSP classes, and
Robolectric launches the screens in the JVM. The APK itself is built by the
GitHub Actions workflow the factory adds to the project. The toolchain (about
1 GB) lives in `%LOCALAPPDATA%/minifactory/android`.

## What a run leaves behind

```
runs/<timestamp>/
  spec.md spec.json   the contract, with provenance on every criterion
  state.json          requirements, assumptions, questions, tasks, findings
  red_proof.txt       the suite failing before any code existed
  staged.diff         what the review lenses actually read
  verify.txt          ground-truth output
  ledger.jsonl        every event and every token, append-only
  result.json         machine-readable terminal status
runs/needs_you.md     the human queue
```

## Layout

| File | What lives there |
|---|---|
| [intake.py](minifactory/intake.py) | the underspecification pipeline: quotes in, spec out |
| [knowledge.py](minifactory/knowledge.py) + [archetypes/](minifactory/archetypes/) + [stacks/](minifactory/stacks/) | the priors |
| [state.py](minifactory/state.py) | `RunState.render()` — the stateless orchestrator's whole input |
| [orchestrator.py](minifactory/orchestrator.py) | fixed phases, then the model-driven loop |
| [gates.py](minifactory/gates.py) | the five predicates and the HALT protocol |
| [tools.py](minifactory/tools.py) | lint-on-edit, path guards, frozen-file refusal |
| [review.py](minifactory/review.py) | four parallel build-time lenses + triage |
| [forge.py](minifactory/forge.py) | GitHub via `gh`, plus the dry-run and local stand-ins |
| [delivery.py](minifactory/delivery.py) | a finished run → a pull request body that can be checked |
| [checks.py](minifactory/checks.py) | the deterministic diff scan: secrets, risk patterns, test deltas |
| [prcheck.py](minifactory/prcheck.py) | the PR check agent: six lenses, triage, computed verdict |
| [ais.py](minifactory/ais.py) | which AI does the work: the list, the choice, its limits, what is ready |
| [llm.py](minifactory/llm.py) + [backends.py](minifactory/backends.py) | one `call` for every AI, and the check on what it answers |
| [fixes.py](minifactory/fixes.py) | PR check findings back into work, and the way back |
| [ui/](minifactory/ui/) | the local web interface: starts runs, reads `runs/`, holds no state |
| [locks.py](minifactory/locks.py) | which run is alive, and one run per clone |
| [prompts/](minifactory/prompts/) | every agent's system prompt, as plain markdown |

**The prompts are source code.** Most behaviour changes are edits there.

## Its own tests

```bash
python -m unittest discover -s tests -v    # 176 tests, about a minute
```

They cover the mechanisms that must not be talk-past-able: frozen files,
ambiguous-edit refusal, path escape, the coverage gate, the red-first gate,
triage dedup, what each AI is allowed to do — and, for the GitHub layer, secret detection against placeholders,
the triage demotion ladder, the computed verdict (including that red tests
override a clean review), and the round trip where the spec delivery writes into
a PR body is the spec the checker reads back out.

## Read next

[ARCHITECTURE.md](ARCHITECTURE.md) — every mechanism, the problem it solves,
the open-source system that taught it, and where it lives. Plus a frank list of
what this still does not solve.

## Licence

[MIT](LICENSE)
