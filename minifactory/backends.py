"""Every AI other than Claude, behind the same `call`.

None of them is given tools. They are asked for the next actions as JSON, and
this process checks and carries those out, so path guards, frozen files and
worktree isolation hold whichever AI is used. It is also the only form all of
them can speak: some models refuse tool calls on the common chat endpoint, and
the command line apps have no way to accept someone else's tools.

The apps are agents in their own right. Each is started in an empty folder with
its own tools, servers and project files off, and an answer in which one used a
tool anyway is thrown away.
"""
from __future__ import annotations

import json
import os
import subprocess
import tempfile
import time
import urllib.error
import urllib.request
from pathlib import Path
from types import SimpleNamespace

from . import ais, config
from .llm import LLMError, briefing, reply_schema, transcript


class Passing(LLMError):
    """Worth another try: a timeout, a busy server, an answer cut short."""


class BadReply(ValueError):
    """The AI answered, but not in a form that can be carried out."""


# ---------------------------------------------------------------------------
# Reading an answer
# ---------------------------------------------------------------------------
_TYPES = {"string": str, "array": list, "object": dict, "boolean": bool}


def check(value, schema: dict, at: str) -> None:
    """The parts of JSON Schema that schemas.py uses."""
    kind = schema.get("type")
    if kind == "integer":
        good = isinstance(value, int) and not isinstance(value, bool)
    elif kind == "number":
        good = isinstance(value, (int, float)) and not isinstance(value, bool)
    else:
        good = isinstance(value, _TYPES.get(kind, object))
    if not good:
        raise BadReply(f"{at} must be of type {kind}")
    if "enum" in schema and value not in schema["enum"]:
        raise BadReply(f"{at} must be one of {', '.join(map(str, schema['enum']))}")
    if kind == "array":
        if len(value) < schema.get("minItems", 0):
            raise BadReply(f"{at} needs at least {schema['minItems']} item(s)")
        for i, item in enumerate(value):
            check(item, schema.get("items", {}), f"{at}[{i}]")
    if kind == "object":
        props = schema.get("properties", {})
        if missing := [k for k in schema.get("required", []) if k not in value]:
            raise BadReply(f"{at} is missing {', '.join(missing)}")
        if extra := [k for k in value if k not in props] if schema.get("additionalProperties") is False else []:
            raise BadReply(f"{at} has unknown {', '.join(extra)}")
        for k, v in value.items():
            check(v, props.get(k, {}), f"{at}.{k}")


def read_actions(text: str, tools: list) -> list[dict]:
    """The actions in an answer. Text around the JSON is tolerated, wrong JSON is not."""
    found, text = None, (text or "").rpartition("</think>")[2]
    decoder, i = json.JSONDecoder(), text.find("{")
    while i >= 0:
        try:
            value, end = decoder.raw_decode(text, i)
        except ValueError:
            i = text.find("{", i + 1)
            continue
        if isinstance(value, dict) and "actions" in value:
            found = value
        i = text.find("{", end)
    if found is None:
        raise BadReply("there is no complete JSON object with `actions` in it")
    actions, known = found["actions"], {t["name"]: t for t in tools}
    if not isinstance(actions, list) or not actions:
        raise BadReply("`actions` must be a list with at least one action")
    for n, a in enumerate(actions):
        if not isinstance(a, dict) or a.get("tool") not in known:
            raise BadReply(f"actions[{n}].tool must be one of {', '.join(known)}")
        check(a.get("input"), known[a["tool"]]["input_schema"], f"actions[{n}].input")
    return actions


def _usage(inp=0, out=0, cached=0, usd=None):
    return SimpleNamespace(input_tokens=max(0, inp - cached), output_tokens=out,
                           cache_read_input_tokens=cached, cache_creation_input_tokens=0, usd=usd)


def _guess(sent: str, got: str, usd=None):
    """For an AI that does not say how much it read: about four characters a token."""
    return _usage(len(sent) // 4, len(got) // 4, usd=usd)


# ---------------------------------------------------------------------------
class JsonProvider:
    """A subclass says how to `ask`: text in, text and usage out."""

    name = "the AI"
    TRIES = 3
    TIMEOUT = 600

    def ask(self, *, model: str, system: str, prompt: str, schema: dict, effort: str):
        raise NotImplementedError

    def call(self, *, model, system, user, tools, effort, who="", max_tokens=config.MAX_TOKENS):
        schema = reply_schema(tools)
        full = (f"{briefing(system, tools)}\n\n## How to answer\n"
                "Answer with one JSON object and nothing else: no explanation, no code fence. "
                "It must match this JSON Schema. Every field is required.\n"
                + json.dumps(schema, ensure_ascii=False))
        prompt, correction, why, total = transcript(user), "", "", None
        for attempt in range(self.TRIES):
            try:
                text, used = self.ask(model=model, system=full, prompt=prompt + correction,
                                      schema=schema, effort=effort)
            except Passing as exc:
                why = str(exc)
                if attempt + 1 < self.TRIES:
                    time.sleep(3 * (attempt + 1))
                continue
            total = used if total is None else _add(total, used)
            try:
                actions = read_actions(text, tools)
                break
            except BadReply as exc:
                why = f"its answers could not be used: {exc}"
                correction = (f"\n\n===== YOUR LAST ANSWER WAS NOT USED =====\n{exc}.\n"
                              "Answer again with only the JSON object.")
        else:
            raise LLMError(f"{self.name} failed ({model}): {why}")
        turn = sum(1 for m in user if m["role"] == "assistant") + 1
        return SimpleNamespace(
            content=[SimpleNamespace(type="tool_use", id=f"t{turn}.{i}", name=a["tool"], input=a["input"])
                     for i, a in enumerate(actions, 1)],
            stop_reason="tool_use", usage=total, model=model)


def _add(a, b):
    both = {k: getattr(a, k) + getattr(b, k) for k in vars(a) if k != "usd"}
    return SimpleNamespace(**both, usd=None if a.usd is None and b.usd is None else (a.usd or 0) + (b.usd or 0))


# ---------------------------------------------------------------------------
# Command line apps
# ---------------------------------------------------------------------------
class AppProvider(JsonProvider):
    exe = ""

    def __init__(self) -> None:
        self.path = ais.find(self.exe)
        if not self.path:
            ai = ais.AIS[self.exe]
            raise LLMError(f"{ai.name} is not installed. Run:  {ai.install}\nThen sign in with:  {ai.signin}")
        self.cwd = tempfile.mkdtemp(prefix="minifactory-model-")

    def _file(self, text: str, suffix: str) -> str:
        fd, path = tempfile.mkstemp(suffix=suffix, dir=self.cwd)
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(text)
        return path.replace("\\", "/")

    def _run(self, args: list[str], prompt: str, env: dict):
        try:
            return subprocess.run([self.path, *args], input=prompt, cwd=self.cwd, env=env,
                                  capture_output=True, text=True, encoding="utf-8", errors="replace",
                                  timeout=self.TIMEOUT)
        except subprocess.TimeoutExpired:
            raise Passing(f"no answer within {self.TIMEOUT}s") from None
        except OSError as exc:
            raise LLMError(f"{self.name} could not be started: {exc}") from exc

    @staticmethod
    def _tail(p) -> str:
        return (p.stderr or p.stdout or "no output").strip()[-400:]


class CodexProvider(AppProvider):
    name, exe = "OpenAI Codex", "codex"
    #: Work it did itself. A plain answer has none of these.
    OWN_WORK = {"command_execution", "file_change", "mcp_tool_call", "web_search"}
    OFF = ("features.shell_tool=false", "features.apps=false", "features.multi_agent=false",
           "web_search=disabled", "project_doc_max_bytes=0")

    def ask(self, *, model, system, prompt, schema, effort):
        rules, shape = self._file(system, ".md"), self._file(json.dumps(schema), ".json")
        args = ["exec", "--model", model, "--sandbox", "read-only", "--skip-git-repo-check",
                "--ephemeral", "--ignore-user-config", "--ignore-rules", "--json",
                "--output-schema", shape]
        for pair in (*self.OFF, f"model_reasoning_effort={effort}", f"model_instructions_file={rules}"):
            args += ["-c", pair]
        p = self._run([*args, "-"], prompt, ais.clean_env("CODEX_API_KEY"))
        text, used, wrong = "", None, ""
        for line in p.stdout.splitlines():
            try:
                e = json.loads(line)
            except ValueError:
                continue
            if not isinstance(e, dict):
                continue
            item = e.get("item") or {}
            if item.get("type") in self.OWN_WORK:
                raise Passing("it used a tool of its own, so the answer was thrown away")
            if e.get("type") == "item.completed" and item.get("type") == "agent_message":
                text = item.get("text", "")
            elif e.get("type") == "turn.completed":
                u = e.get("usage") or {}
                used = _usage(u.get("input_tokens", 0), u.get("output_tokens", 0), u.get("cached_input_tokens", 0))
            elif e.get("type") in ("turn.failed", "error"):
                wrong = str((e.get("error") or {}).get("message") or e.get("message") or e)[:400]
        if not text:
            raise Passing(wrong or self._tail(p))
        return text, used or _guess(system + prompt, text)


class GeminiProvider(AppProvider):
    name, exe = "Gemini CLI", "gemini"

    def __init__(self) -> None:
        super().__init__()
        # The folder's own settings, so nothing an organisation set for the computer is
        # replaced. Naming only things that do not exist leaves it no tools or servers.
        folder = Path(self.cwd, ".gemini")
        folder.mkdir()
        (folder / "settings.json").write_text(json.dumps(
            {"tools": {"core": ["none"]}, "mcp": {"allowed": ["none"]}}), encoding="utf-8")

    def ask(self, *, model, system, prompt, schema, effort):
        env = {**ais.clean_env("GEMINI_API_KEY", "GOOGLE_API_KEY"),
               "GEMINI_SYSTEM_MD": self._file(system, ".md")}
        p = self._run(["--model", model, "--output-format", "json", "--skip-trust", "--extensions", "none",
                       "--prompt", "Answer with the JSON object only."], prompt, env)
        try:
            data = json.loads(p.stdout[p.stdout.index("{"):])
        except ValueError:
            raise Passing(self._tail(p)) from None
        if data.get("error") or not data.get("response"):
            raise Passing(str((data.get("error") or {}).get("message") or self._tail(p))[:400])
        stats = data.get("stats") or {}
        if ((stats.get("tools") or {}).get("totalCalls") or 0) > 0:
            raise Passing("it used a tool of its own, so the answer was thrown away")
        tokens = [m.get("tokens") or {} for m in (stats.get("models") or {}).values() if isinstance(m, dict)]
        total = lambda k: sum(t.get(k) or 0 for t in tokens)
        if not total("prompt"):
            return data["response"], _guess(system + prompt, data["response"])
        return data["response"], _usage(total("prompt"), total("candidates") + total("thoughts"), total("cached"))


class CopilotProvider(AppProvider):
    """Copilot falls back to whichever GitHub account `gh` has active, which on a shared
    computer may be the wrong person's. So it always gets a token, and always from the
    account this run works as, and its own settings folder is replaced by an empty one."""

    name, exe = "GitHub Copilot", "copilot"

    def __init__(self, account: str = "") -> None:
        super().__init__()
        self.account = account
        self.home = Path(self.cwd, "home")
        self.home.mkdir()

    def _token(self) -> str:
        if os.environ.get("COPILOT_GITHUB_TOKEN"):
            return os.environ["COPILOT_GITHUB_TOKEN"]
        from . import forge
        try:
            fg = forge.GitHubForge(account=self.account)
            token = fg._env().get("GH_TOKEN", "") if fg.account else ""
        except forge.ForgeError as exc:
            raise LLMError(f"GitHub Copilot needs a GitHub sign-in: {exc}") from exc
        if not token:
            raise LLMError("Say which GitHub account pays for Copilot: set MINIFACTORY_GH_ACCOUNT to its name.")
        return token

    def ask(self, *, model, system, prompt, schema, effort):
        env = {**ais.clean_env(), "COPILOT_GITHUB_TOKEN": self._token(), "COPILOT_HOME": str(self.home)}
        # Its one allowed tool is asking the user, and that is switched off as well.
        p = self._run(["--silent", f"--model={model}", f"--effort={effort}", "--available-tools=ask_user",
                       "--no-ask-user", "--disable-builtin-mcps", "--no-custom-instructions",
                       "--no-auto-update"], f"{system}\n\n---\n\n{prompt}", env)
        text = p.stdout.strip()
        if p.returncode or not text:
            raise Passing(self._tail(p))
        return text, _guess(system + prompt, text, usd=0.0)       # part of the plan, never priced


# ---------------------------------------------------------------------------
# HTTP services
# ---------------------------------------------------------------------------
class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *a, **k):
        return None                    # the key must not follow a redirect to another address


class ChatProvider(JsonProvider):
    """Anything that speaks OpenAI's chat completions."""

    WAITS = (2, 5, 10, 20, 40)         # free plans allow a few calls a minute

    def __init__(self, name: str, url: str, key: str = "", free: bool = False) -> None:
        self.name, self.url, self.key, self.free = name, url, key, free
        self.dropped: dict[str, set] = {}      # options a model turned out not to accept
        local = ais.urlsplit(url).hostname in ais.LOCAL_HOSTS
        self.opener = urllib.request.build_opener(
            _NoRedirect, *([urllib.request.ProxyHandler({})] if local else []))

    def ask(self, *, model, system, prompt, schema, effort):
        options = {"response_format": {"type": "json_schema", "json_schema": {
                       "name": "next_actions", "strict": True, "schema": schema}},
                   "reasoning_effort": effort}
        dropped = self.dropped.setdefault(model, set())
        while True:
            body = {"model": model,
                    "messages": [{"role": "system", "content": system}, {"role": "user", "content": prompt}],
                    **{k: v for k, v in options.items() if k not in dropped}}
            code, text = self._post(body)
            if code == 200:
                break
            left = [k for k in options if k not in dropped]
            if code not in (400, 422) or not left:
                raise LLMError(f"{self.name} refused the request ({code}): {_reason(text)}")
            # Older and smaller models lack one of these. The answer is checked either way.
            hints = {"reasoning_effort": "reasoning", "response_format": "schema"}
            about = [k for k in left if k in text or hints[k] in text.lower()]
            dropped.add((about or left)[0])
        try:
            data = json.loads(text)
            choice = data["choices"][0]
            message = choice["message"]
        except (ValueError, KeyError, IndexError, TypeError):
            raise Passing(f"unexpected answer: {_reason(text)}") from None
        if message.get("refusal"):
            raise LLMError(f"{model} declined: {str(message['refusal'])[:300]}")
        if choice.get("finish_reason") == "length":
            raise Passing("the answer was cut off at the model's length limit")
        if choice.get("finish_reason") == "content_filter":
            raise LLMError(f"{self.name} blocked the answer with its content filter")
        content = message.get("content")
        content = content if isinstance(content, str) else ""
        u = data.get("usage") or {}
        usd = 0.0 if self.free else u.get("cost")
        if not u.get("prompt_tokens"):
            return content, _guess(system + prompt, content, usd)
        return content, _usage(u["prompt_tokens"], u.get("completion_tokens") or 0,
                               (u.get("prompt_tokens_details") or {}).get("cached_tokens") or 0, usd)

    def _post(self, body: dict) -> tuple[int, str]:
        """Waits out a busy service, and gives up at once where waiting cannot help."""
        headers = {"Content-Type": "application/json", "User-Agent": "minifactory"}
        if self.key:
            headers["Authorization"] = f"Bearer {self.key}"
        for wait in (*self.WAITS, None):
            req = urllib.request.Request(f"{self.url}/chat/completions", json.dumps(body).encode(), headers)
            try:
                with self.opener.open(req, timeout=self.TIMEOUT) as r:
                    return r.status, r.read(20_000_000).decode("utf-8", "replace")
            except urllib.error.HTTPError as exc:
                text = exc.read(20_000).decode("utf-8", "replace")
                if self.key:                    # errors are saved with the run
                    text = text.replace(self.key, "[key]")
                if (exc.code != 429 and exc.code < 500) or "insufficient_quota" in text:
                    return exc.code, text
                if wait is None:
                    raise Passing(f"still busy ({exc.code}): {_reason(text)}") from None
                asked = exc.headers.get("Retry-After", "")
                time.sleep(min(90, max(wait, int(asked) if asked.isdigit() else 0)))
            except TimeoutError:
                raise Passing(f"no answer within {self.TIMEOUT}s") from None
            except OSError as exc:
                raise Passing(f"{self.url} could not be reached: {getattr(exc, 'reason', exc)}") from None


def _reason(text: str) -> str:
    try:
        data = json.loads(text)
        data = data[0] if isinstance(data, list) else data
        error = data.get("error") or data
        text = str(error.get("message") or error) if isinstance(error, dict) else str(error)
    except (ValueError, AttributeError, IndexError):
        pass
    return " ".join(text.split())[:400]


APPS = {"codex": CodexProvider, "gemini": GeminiProvider}


def make(choice: ais.Choice, env) -> JsonProvider:
    ai = choice.ai
    if choice.id == "copilot":
        return CopilotProvider(env.get("MINIFACTORY_GH_ACCOUNT", ""))
    if choice.id in APPS:
        return APPS[choice.id]()
    key = env.get(ai.key, "") if ai.key else ""
    if ai.kind == "key" and not key:
        raise LLMError(f"{ai.name} needs a key. Get one at {ai.keys_page} and set {ai.key}.")
    return ChatProvider(ai.name, choice.url or ai.url, key, free=choice.id == "ollama")
