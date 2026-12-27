"""Tool schemas.

All tools are `strict: True`, which means every property is required and
`additionalProperties` is false. Strict schemas are how you stop an agent
inventing a field you never handle. Note there is no forced `tool_choice`:
current models reject it, so the prompt names the tool instead.
"""
from __future__ import annotations


def _tool(name, description, props, required):
    return {
        "name": name,
        "description": description,
        "strict": True,
        "input_schema": {
            "type": "object",
            "properties": props,
            "required": required,
            "additionalProperties": False,
        },
    }


S = {"type": "string"}
SARR = {"type": "array", "items": {"type": "string"}}

# --- Orchestrator -----------------------------------------------------------
# The orchestrator has NO file tools and NO shell. It can only delegate,
# verify, escalate and finish. This is not a safety nicety: an orchestrator
# that can edit files will quietly do the work itself, badly, instead of
# delegating and verifying.
ORCHESTRATOR_TOOLS = [
    _tool(
        "dispatch_explorer",
        "Send a READ-ONLY agent to answer a question about the codebase. "
        "You must declare `artifacts_required`: the named knowledge artifacts it "
        "has to bring back. Those become rows in the context store.",
        {
            "title": S,
            "question": {"type": "string", "description": "What it must find out, concretely."},
            "artifacts_required": {**SARR, "description": "e.g. ['module_layout','where_division_belongs']"},
            "context_refs": {**SARR, "description": "ctx_* ids to inject. [] for none."},
        },
        ["title", "question", "artifacts_required", "context_refs"],
    ),
    _tool(
        "dispatch_coder",
        "Send a WRITE agent to implement one task in its own git worktree. "
        "Give it exact instructions and an acceptance criterion it can check itself.",
        {
            "title": S,
            "instructions": {"type": "string", "description": "Precise. Name files. Name the change."},
            "acceptance": {"type": "string", "description": "How it proves it is done, e.g. the AC id plus the test command."},
            "artifacts_required": SARR,
            "context_refs": SARR,
        },
        ["title", "instructions", "acceptance", "artifacts_required", "context_refs"],
    ),
    _tool(
        "run_verification",
        "Run the project's real test command against the integration branch. "
        "This is the only source of truth about whether the change works.",
        {"reason": S},
        ["reason"],
    ),
    _tool(
        "request_review",
        "Stage the diff and run every review lens in parallel against it.",
        {"reason": S},
        ["reason"],
    ),
    _tool(
        "escalate",
        "Stop and put a question in the human queue. Use when the spec is wrong, "
        "ambiguous, or the work needs a decision you are not entitled to make.",
        {"question": S, "blocking_condition": S},
        ["question", "blocking_condition"],
    ),
    _tool(
        "finish",
        "Terminate the run with a status. `done` is only legal when every gate passes.",
        {
            "status": {"type": "string", "enum": ["done", "blocked"]},
            "summary": S,
        },
        ["status", "summary"],
    ),
]

# --- Explorer (read-only) ---------------------------------------------------
EXPLORER_TOOLS = [
    _tool("list_dir", "List a directory.", {"path": S}, ["path"]),
    _tool("read_file", "Read a window of a file, line-numbered.",
          {"path": S, "start": {"type": "integer"}, "limit": {"type": "integer"}},
          ["path", "start", "limit"]),
    _tool("grep", "Find a literal substring across files.",
          {"pattern": S, "glob": S}, ["pattern", "glob"]),
    _tool(
        "report",
        "Finish. You MUST fill every artifact your dispatcher asked for. "
        "An artifact is a self-contained fact another agent can act on without "
        "re-reading the repo.",
        {
            "artifacts": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {"name": S, "body": S},
                    "required": ["name", "body"],
                    "additionalProperties": False,
                },
            },
            "summary": S,
        },
        ["artifacts", "summary"],
    ),
]

# --- Coder (write, sandboxed to its worktree) -------------------------------
CODER_TOOLS = [
    _tool("list_dir", "List a directory.", {"path": S}, ["path"]),
    _tool("read_file", "Read a window of a file, line-numbered.",
          {"path": S, "start": {"type": "integer"}, "limit": {"type": "integer"}},
          ["path", "start", "limit"]),
    _tool("grep", "Find a literal substring across files.",
          {"pattern": S, "glob": S}, ["pattern", "glob"]),
    _tool("write_file", "Create or overwrite a file. The result includes a syntax check.",
          {"path": S, "content": S}, ["path", "content"]),
    _tool(
        "edit_file",
        "Replace an exact, unique snippet. The result includes a syntax check. "
        "If `old` is not unique the edit is refused - add surrounding lines.",
        {"path": S, "old": S, "new": S}, ["path", "old", "new"],
    ),
    _tool("delete_file", "Delete one file, for example scratch output you created.", {"path": S}, ["path"]),
    _tool("run_tests", "Run the project's test command in your worktree. Use it before reporting.",
          {"reason": S}, ["reason"]),
    _tool(
        "report",
        "Finish. Set done=false if the tests do not pass; lying here poisons the run.",
        {
            "done": {"type": "boolean"},
            "summary": S,
            "artifacts": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {"name": S, "body": S},
                    "required": ["name", "body"],
                    "additionalProperties": False,
                },
            },
        },
        ["done", "summary", "artifacts"],
    ),
]

# --- Review lens ------------------------------------------------------------
LENS_TOOLS = [
    _tool("read_file", "Read a window of a file, line-numbered.",
          {"path": S, "start": {"type": "integer"}, "limit": {"type": "integer"}},
          ["path", "start", "limit"]),
    _tool("grep", "Find a literal substring across files.",
          {"pattern": S, "glob": S}, ["pattern", "glob"]),
    _tool(
        "report_findings",
        "Report what you found. An empty list is a valid and common answer. "
        "Do not report style preferences.",
        {
            "findings": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {
                        "location": {"type": "string", "description": "file.py:line"},
                        "claim": {"type": "string", "description": "The defect, in one sentence."},
                        "failure_scenario": {"type": "string", "description": "Concrete input -> wrong output."},
                        "severity": {"type": "string", "enum": ["must_fix", "accepted_risk"]},
                    },
                    "required": ["location", "claim", "failure_scenario", "severity"],
                    "additionalProperties": False,
                },
            }
        },
        ["findings"],
    ),
]


# --- Fix verification -------------------------------------------------------
VERIFY_FIX_TOOLS = [t for t in LENS_TOOLS if t["name"] != "report_findings"] + [
    _tool(
        "report_verdicts",
        "Give one verdict per finding id. Call exactly once, after reading the code.",
        {"verdicts": {"type": "array", "items": {
            "type": "object",
            "properties": {
                "id": S,
                "resolved": {"type": "boolean"},
                "evidence": {"type": "string",
                             "description": "file:line and what the code there now does."},
            },
            "required": ["id", "resolved", "evidence"], "additionalProperties": False}}},
        ["verdicts"],
    ),
]

# --- Intake -----------------------------------------------------------------
# One structured call that reads the request and nothing else. It extracts what
# the user ACTUALLY said - verbatim - and picks the archetype and stack. The
# verbatim quote is the point: a paraphrase starts drifting immediately and then
# nobody can tell whether the factory honoured the request or its own reading.
INTAKE_TOOLS = [
    _tool(
        "intake_result",
        "Record what the request states and which priors apply. Call exactly once.",
        {
            "archetype": {"type": "string",
                          "description": "Name from the catalogue, or 'library' if none fits."},
            "archetype_reason": S,
            "stack": {"type": "string", "description": "Name from the stack catalogue."},
            "stack_reason": S,
            "stated_requirements": {
                "type": "array",
                "description": "Only what the user literally said. An empty list is "
                               "correct and common - do not invent entries.",
                "items": {
                    "type": "object",
                    "properties": {
                        "quote": {"type": "string", "description": "The user's exact words, copied."},
                        "reading": {"type": "string", "description": "What you take it to mean."},
                    },
                    "required": ["quote", "reading"],
                    "additionalProperties": False,
                },
            },
            "summary": S,
        },
        ["archetype", "archetype_reason", "stack", "stack_reason", "stated_requirements", "summary"],
    ),
]

# --- Spec synthesis ---------------------------------------------------------
# Structured, not prose, so the coverage gate can be a predicate rather than a
# regex over markdown.
SPEC_TOOLS = [
    _tool(
        "emit_spec",
        "Emit the complete specification. Call exactly once.",
        {
            "title": S,
            "scope": {"type": "string", "description": "One paragraph: what is being built."},
            "acceptance_criteria": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {
                        "text": {"type": "string",
                                 "description": "EARS form: 'WHEN <trigger>, THEN it shall <observable behaviour>.'"},
                        "provenance": {
                            "type": "string",
                            "enum": ["stated", "inferred", "assumed"],
                            "description": "stated = the user asked for it; inferred = a direct "
                                           "consequence of something they asked for; assumed = "
                                           "convention they never mentioned.",
                        },
                        "covers": {**SARR, "description": "REQ ids this satisfies. [] if none."},
                    },
                    "required": ["text", "provenance", "covers"],
                    "additionalProperties": False,
                },
            },
            "assumptions": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {
                        "claim": {"type": "string", "description": "The default you chose."},
                        "because": {"type": "string", "description": "Why it is the conventional default."},
                        "load_bearing": {
                            "type": "boolean",
                            "description": "True if reversing it would change the architecture "
                                           "rather than add a function.",
                        },
                    },
                    "required": ["claim", "because", "load_bearing"],
                    "additionalProperties": False,
                },
            },
            "open_questions": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {
                        "question": S,
                        "default_taken": S,
                        "material": {"type": "boolean",
                                     "description": "True if the answer would change what gets built."},
                    },
                    "required": ["question", "default_taken", "material"],
                    "additionalProperties": False,
                },
            },
            "out_of_scope": SARR,
            "public_surface": {
                **SARR,
                "description": "The names the acceptance tests will import, e.g. "
                               "['add(a, b)', 'divide(a, b)', 'Calculator.history()'].",
            },
            "risks": SARR,
        },
        ["title", "scope", "acceptance_criteria", "assumptions", "open_questions",
         "out_of_scope", "public_surface", "risks"],
    ),
]

# --- Test author ------------------------------------------------------------
# Same file tools as a coder, but its `report` names the files it wrote so the
# factory can freeze them.
TEST_AUTHOR_TOOLS = [t for t in CODER_TOOLS if t["name"] != "report"] + [
    _tool(
        "report",
        "Finish. List every acceptance file you wrote - they will be frozen and "
        "no implementer will be able to edit them.",
        {
            "done": {"type": "boolean"},
            "summary": S,
            "files": {**SARR, "description": "Repo-relative paths of the test files you wrote."},
            "artifacts": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {"name": S, "body": S},
                    "required": ["name", "body"],
                    "additionalProperties": False,
                },
            },
        },
        ["done", "summary", "files", "artifacts"],
    ),
]


# --- PR review lenses -------------------------------------------------------
# Severity is proposed here but decided centrally in prcheck._triage: a lens
# sees one slice and will grade its own finding critical. `confidence` and
# `reachability` exist so a lens can be useful while being honest that it is
# not certain - which is what stops a review crying wolf.
PR_LENS_TOOLS = [
    _tool("read_file", "Read a window of a file, line-numbered.",
          {"path": S, "start": {"type": "integer"}, "limit": {"type": "integer"}},
          ["path", "start", "limit"]),
    _tool("grep", "Find a literal substring across the repository. Use this to find "
                  "the callers of anything the diff changed.",
          {"pattern": S, "glob": S}, ["pattern", "glob"]),
    _tool("list_dir", "List a directory.", {"path": S}, ["path"]),
    _tool(
        "report_findings",
        "Report what you found. An empty list is a valid and common answer for a "
        "healthy pull request. Call exactly once.",
        {
            "findings": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {
                        "location": {"type": "string", "description": "path:line, or path"},
                        "claim": {"type": "string", "description": "The defect in one sentence."},
                        "failure_scenario": {
                            "type": "string",
                            "description": "Concrete: the input or operating condition, and the "
                                           "wrong result. Not a worry - a scenario.",
                        },
                        "severity": {
                            "type": "string",
                            "enum": ["blocker", "important", "nit"],
                            "description": "blocker = must not merge; important = should fix; "
                                           "nit = minor.",
                        },
                        "confidence": {
                            "type": "string",
                            "enum": ["certain", "likely", "possible"],
                            "description": "Be honest. `possible` is useful; a wrong `certain` "
                                           "costs the author more time than the bug.",
                        },
                        "suggestion": {"type": "string",
                                       "description": "What to do instead, in one sentence."},
                    },
                    "required": ["location", "claim", "failure_scenario", "severity",
                                 "confidence", "suggestion"],
                    "additionalProperties": False,
                },
            },
            "summary": {"type": "string",
                        "description": "One sentence on what you checked and what you concluded."},
        },
        ["findings", "summary"],
    ),
]
