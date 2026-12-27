"""LLM access: Claude, through its app or its API, and a scripted provider (mock).

Every other AI is in backends.py, behind the same `call`. The mock provider exists so you can watch the whole factory run - gates,
worktrees, review lenses, HALT - with no API key and no spend. It replays a
hand-written trace for the bundled example task.
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import tempfile
import time
import uuid
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from . import ais, config
from .ais import clean_env


class LLMError(RuntimeError):
    pass


# ---------------------------------------------------------------------------
# Tools as JSON, for every AI that is asked for actions instead of given tools
# ---------------------------------------------------------------------------
def reply_schema(tools) -> dict:
    return {
        "type": "object",
        "properties": {
            "note": {"type": "string", "description": "One sentence: what you are doing."},
            "actions": {"type": "array", "minItems": 1, "items": {"anyOf": [
                {"type": "object",
                 "properties": {"tool": {"type": "string", "enum": [t["name"]]},
                                "input": t["input_schema"]},
                 "required": ["tool", "input"], "additionalProperties": False}
                for t in tools]}},
        },
        "required": ["note", "actions"], "additionalProperties": False,
    }


def briefing(system: str, tools) -> str:
    menu = "\n".join(f"- {t['name']}: {t['description']}" for t in tools)
    return (f"{system}\n\n## Your tools\n{menu}\n\n"
            "You have no other tools. Act by returning `actions`; they are executed in "
            "order and the results come back next turn. Batch independent actions - for "
            "example several write_file calls followed by run_tests - because each turn "
            "is a round trip. Send a finishing action (report, report_findings, finish) "
            "on its own, once you have seen the results it depends on.")


def transcript(messages) -> str:
    out = []
    for m in messages:
        if isinstance(m["content"], str):
            out.append(m["content"])
            continue
        for b in m["content"]:
            if isinstance(b, dict):
                err = " (ERROR)" if b.get("is_error") else ""
                out.append(f"\n===== RESULT of {b['tool_use_id']}{err} =====\n{b['content']}")
            elif b.type == "tool_use":
                out.append(f"\n===== YOU CALLED {b.name} [{b.id}] =====\n"
                           + json.dumps(b.input, ensure_ascii=False))
            else:
                out.append(f"\n===== YOU SAID =====\n{b.text}")
    return "\n".join(out)


# ---------------------------------------------------------------------------
# Real provider
# ---------------------------------------------------------------------------
class AnthropicProvider:
    def __init__(self, key: str = "") -> None:
        try:
            import anthropic  # noqa: F401
        except ImportError as exc:  # pragma: no cover
            raise LLMError(
                "anthropic SDK not installed. Run:  pip install anthropic\n"
                "Then authenticate with:  ant auth login   # or set ANTHROPIC_API_KEY"
            ) from exc
        import anthropic

        self._anthropic = anthropic
        self.client = anthropic.Anthropic(**({"api_key": key} if key else {}))

    def call(self, *, model, system, user, tools, effort, who="", max_tokens=config.MAX_TOKENS):
        """One request. `system` is cached; `user` is the volatile part.

        Note on cache design: the system prompt is byte-stable across every turn
        of a given role, so it sits before the cache breakpoint. The rendered
        state goes after it, because it changes every turn by design.
        """
        kwargs: dict[str, Any] = {
            "model": model,
            "max_tokens": max_tokens,
            "system": [{"type": "text", "text": system, "cache_control": {"type": "ephemeral"}}],
            "messages": user,
            "output_config": {"effort": effort},
        }
        if tools:
            # Forced tool_choice is rejected on current models; `auto` + strict
            # schemas + an explicit instruction in the prompt is the way.
            kwargs["tools"] = tools
            kwargs["tool_choice"] = {"type": "auto"}
        try:
            resp = self.client.messages.create(**kwargs)
        except self._anthropic.APIStatusError as exc:
            raise LLMError(f"API error {exc.status_code}: {exc}") from exc
        except self._anthropic.APIConnectionError as exc:
            raise LLMError(f"connection error: {exc}") from exc

        if resp.stop_reason == "refusal":
            raise LLMError(f"model declined: {getattr(resp, 'stop_details', None)}")
        if resp.stop_reason == "schema_enforcement_failed":
            raise LLMError("schema enforcement failed - discard this response, do not run its tool calls")
        return resp


# ---------------------------------------------------------------------------
# Claude Code CLI provider
# ---------------------------------------------------------------------------
def run_app(cmd: list[str], **kw):
    """Run an AI's own program. These apps update themselves, and for a few seconds
    while they do the program is not there, or not yet allowed to start."""
    for wait in (5, 10, 15, 30, 60, 0):
        try:
            return subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace", **kw)
        except OSError as exc:
            if not wait:
                raise LLMError(f"{Path(cmd[0]).name} could not be started: {exc}") from exc
        time.sleep(wait)


class ClaudeCodeProvider:
    """Uses the machine's existing Claude Code login instead of an API key.

    The CLI is used as a bare model: every built-in tool is off, settings and
    MCP servers are not loaded, and it runs in an empty directory. It can only
    *name* actions, as schema-checked JSON. This process still executes them,
    so path guards, frozen files and worktree isolation hold exactly as before.
    """

    CALL_TIMEOUT = 600

    def __init__(self) -> None:
        self.exe = self._find()
        self.cwd = tempfile.mkdtemp(prefix="minifactory-model-")
        # who -> (session id, first message, messages already sent, cost so far). Continuing a
        # session sends only what is new and reads the rest from the prompt
        # cache; replaying the transcript each turn costs several times as much.
        self.sessions: dict[str, tuple[str, str, int, float]] = {}

    @staticmethod
    def _find() -> str:
        found = shutil.which("claude")
        if not found:
            raise LLMError("Claude Code is not installed. Install it, or choose another AI with --ai.\n"
                           "To see the choices:  python -m minifactory.cli ais")
        # On Windows `claude` is a .cmd shim, and cmd.exe mangles JSON arguments.
        native = Path(found).parent / "node_modules/@anthropic-ai/claude-code/bin/claude.exe"
        return str(native) if native.exists() else found

    def call(self, *, model, system, user, tools, effort, who="", max_tokens=config.MAX_TOKENS):
        full = briefing(system, tools)
        fd, sysfile = tempfile.mkstemp(suffix=".md", dir=self.cwd)
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(full)
        cmd = [self.exe, "-p", "--model", model, "--effort", effort, "--tools", "",
               "--restricted", "--strict-mcp-config",
               "--system-prompt-file", sysfile,
               "--json-schema", json.dumps(reply_schema(tools)), "--output-format", "json"]
        first = str(user[0]["content"])
        known = self.sessions.pop(who, None)
        resume = known if known and known[1] == first and known[2] < len(user) else None
        err = ""
        for attempt in range(3):
            if resume and attempt == 0:
                sid = resume[0]
                prompt = transcript([m for m in user[resume[2]:] if m["role"] == "user"])
                session = ["--resume", sid]
            else:       # new conversation, or the resume failed: send everything
                sid = str(uuid.uuid4())
                prompt, session = transcript(user), ["--session-id", sid]
            try:
                p = run_app(cmd + session, input=prompt, cwd=self.cwd,
                            timeout=self.CALL_TIMEOUT, env=clean_env())
                data = json.loads(p.stdout)
            except subprocess.TimeoutExpired:
                err = f"timed out after {self.CALL_TIMEOUT}s"
                continue
            except json.JSONDecodeError:
                err = (p.stderr or p.stdout or "no output")[:400]
                time.sleep(3 * (attempt + 1))
                continue
            out = data.get("structured_output")
            if not data.get("is_error") and out and out.get("actions"):
                break
            err = str(data.get("result"))[:400]
            time.sleep(3 * (attempt + 1))
        else:
            raise LLMError(f"claude CLI failed for {who}: {err}")

        total = data.get("total_cost_usd") or 0.0
        self.sessions[who] = (data.get("session_id") or sid, first, len(user), total)
        turn = sum(1 for m in user if m["role"] == "assistant") + 1
        blocks = [SimpleNamespace(type="tool_use", id=f"t{turn}.{i}", name=a["tool"],
                                  input=a["input"]) for i, a in enumerate(out["actions"], 1)]
        u = data.get("usage", {})
        usage = SimpleNamespace(
            input_tokens=u.get("input_tokens", 0), output_tokens=u.get("output_tokens", 0),
            cache_read_input_tokens=u.get("cache_read_input_tokens", 0),
            cache_creation_input_tokens=u.get("cache_creation_input_tokens", 0),
            # The CLI reports a running total per session, so charge the difference.
            usd=None if data.get("total_cost_usd") is None else
                max(0.0, total - (resume[3] if resume and sid == resume[0] else 0.0)))
        return SimpleNamespace(content=blocks, stop_reason="tool_use", usage=usage, model=model)


# ---------------------------------------------------------------------------
# Scripted provider
# ---------------------------------------------------------------------------
def _blk_text(text):
    return SimpleNamespace(type="text", text=text)


def _blk_tool(name, inp, idx=0):
    return SimpleNamespace(type="tool_use", id=f"mock_{name}_{idx}", name=name, input=inp)


class MockProvider:
    """Replays `minifactory.mockscript.SCRIPT`, keyed by role prefix.

    The script reacts to the request, so a vague intent and a detailed one
    produce genuinely different runs - which is the behaviour worth watching.
    """

    def __init__(self, intent: str = "") -> None:
        from .mockscript import SCRIPT

        self.script = SCRIPT
        self.ctx = {"intent": intent}
        self.counters: dict[str, int] = {}

    def call(self, *, model, system, user, tools, effort, who="orchestrator", max_tokens=config.MAX_TOKENS):
        who = who or "orchestrator"
        # Exact caller first ("pr_lens:security"), then the bare role. Six PR
        # lenses share a role but must not share an answer, or the review looks
        # like one opinion repeated six times.
        role = who if who in self.script else who.split(":")[0]
        n = self.counters.get(who, 0)
        self.counters[who] = n + 1
        turns = self.script.get(role, [])
        if callable(turns):
            turns = turns({**self.ctx, "brief": str(user[0]["content"])})
        if n >= len(turns):
            turns = self.script.get(f"{who.split(':')[0]}_overflow",
                                    [[("__text__", "no scripted action")]])
            step = turns[0]
        else:
            step = turns[n]

        blocks = []
        stop = "tool_use"
        for i, (name, inp) in enumerate(step):
            if name == "__text__":
                blocks.append(_blk_text(inp))
                stop = "end_turn"
            else:
                blocks.append(_blk_tool(name, inp, i))
        usage = SimpleNamespace(
            input_tokens=1400, output_tokens=220,
            cache_read_input_tokens=0, cache_creation_input_tokens=0,
        )
        return SimpleNamespace(content=blocks, stop_reason=stop, usage=usage, model="mock")


class Chosen:
    """Turns "strong" and "fast" into the chosen AI's model names."""

    def __init__(self, provider, choice: ais.Choice) -> None:
        self.provider, self.choice = provider, choice

    def call(self, *, model, **kw):
        name = self.choice.model(model)
        resp = self.provider.call(model=name, **kw)
        resp.model = name
        if self.choice.ai.counts == "calls" and getattr(resp.usage, "usd", 0) is None:
            resp.usage.usd = 0.0          # a price for a model of the same name elsewhere is not its price
        return resp

    def __getattr__(self, name):
        return getattr(self.provider, name)


def make_provider(mock: bool, intent: str = "", choice: ais.Choice | None = None, env=None) -> Chosen:
    """Scripted, or the chosen AI. Keys come from `env` and are only read for the AI
    that was chosen, so one lying around cannot change who is billed."""
    env = os.environ if env is None else env
    if mock:
        return Chosen(MockProvider(intent), ais.choose("claude"))
    try:
        choice = choice or ais.choose(env=env)
    except ais.ChoiceError as exc:
        raise LLMError(str(exc)) from exc
    if choice.id == "claude":
        return Chosen(ClaudeCodeProvider(), choice)
    if choice.id == "anthropic":
        return Chosen(AnthropicProvider(env.get("ANTHROPIC_API_KEY", "")), choice)
    from . import backends
    return Chosen(backends.make(choice, env), choice)


def tool_calls(resp) -> list:
    return [b for b in resp.content if getattr(b, "type", None) == "tool_use"]


def text_of(resp) -> str:
    return "\n".join(b.text for b in resp.content if getattr(b, "type", None) == "text").strip()
