"""Which AI does the work.

The factory needs two models from an AI: a `strong` one that reads the request,
writes the spec and decides what happens next, and a `fast` one that writes code
and reviews it. Everything else in the package asks for "strong" or "fast" and
never names a model, so adding an AI means adding a row here.

An API key is only ever used when its AI was chosen by name. A key that happens
to be lying around must not change who pays.
"""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from urllib.parse import urlsplit

from . import config


class ChoiceError(ValueError):
    """The chosen AI cannot be used as asked. The text is meant for a person."""


@dataclass(frozen=True)
class AI:
    id: str
    name: str
    kind: str                       # app: signed in to | key: paid per use | own: yours
    strong: str = ""
    fast: str = ""
    models: tuple = ()              # suggestions only; any name can be typed
    pays: str = ""
    exe: str = ""
    install: str = ""
    signin: str = ""
    key: str = ""                   # the environment variable that holds the key
    keys_page: str = ""
    url: str = ""
    note: str = ""
    counts: str = "prices"          # how cost is known: told by the AI | prices | calls (it is not)


_OPENAI = ("gpt-6.3-astra", "gpt-6.2-sol", "gpt-6.1-terra", "gpt-6-luna")

AIS = {a.id: a for a in (
    AI("claude", "Claude Code", "app", "claude-opus-5-6", "claude-sonnet-5-6",
       ("claude-fable-5-2", "claude-opus-5-6", "claude-sonnet-5-6", "claude-haiku-5-5"),
       pays="Your Claude plan", exe="claude", install="npm install -g @anthropic-ai/claude-code",
       signin="claude auth login", counts="told",
       note="On a Claude plan, dollar amounts are what the same work would cost through the API."),
    AI("codex", "OpenAI Codex", "app", "gpt-6.2-sol", "gpt-6.1-terra", _OPENAI,
       pays="Your ChatGPT plan", exe="codex", install="npm install -g @openai/codex",
       signin="codex login",
       note="Dollar amounts are what the same work would cost at OpenAI's API prices."),
    AI("gemini", "Gemini CLI", "app", "pro", "flash", ("auto", "pro", "flash", "flash-lite"),
       pays="Your Google plan", exe="gemini", install="npm install -g @google/gemini-cli",
       signin="gemini", counts="calls",
       note="Google stopped offering Gemini CLI to free and Google One accounts in June 2026. "
            "With one of those, use Google Gemini with an API key instead."),
    AI("copilot", "GitHub Copilot", "app", "gpt-6-astra", "gpt-5.3-codex",
       ("auto", "gpt-6-astra", "gpt-6-sol", "gpt-5.3-codex", "claude-haiku-4.5"),
       pays="Your Copilot plan", exe="copilot", install="npm install -g @github/copilot",
       signin="gh auth login", counts="calls",
       note="Uses the Copilot plan of the GitHub account the run works as."),
    AI("anthropic", "Anthropic API", "key", "claude-opus-5-6", "claude-sonnet-5-6",
       ("claude-fable-5-2", "claude-opus-5-6", "claude-sonnet-5-6", "claude-haiku-5-5"),
       pays="Per use", key="ANTHROPIC_API_KEY", keys_page="https://platform.claude.com/settings/keys",
       install="pip install anthropic"),
    AI("openai", "OpenAI API", "key", "gpt-6.2-sol", "gpt-6.1-terra", _OPENAI,
       pays="Per use", key="OPENAI_API_KEY", keys_page="https://platform.openai.com/api-keys",
       url="https://api.openai.com/v1"),
    AI("google", "Google Gemini API", "key", "gemini-4-carbon", "gemini-helium",
       ("gemini-4-carbon", "gemini-4-neon", "gemini-4-hydrogen", "gemini-helium"),
       pays="Per use", key="GEMINI_API_KEY", keys_page="https://aistudio.google.com/apikey",
       url="https://generativelanguage.googleapis.com/v1beta/openai"),
    AI("openrouter", "OpenRouter", "key", "~anthropic/claude-opus-latest", "~anthropic/claude-sonnet-latest",
       ("~anthropic/claude-opus-latest", "~anthropic/claude-sonnet-latest", "~openai/gpt-astra-latest",
        "~openai/gpt-sol-latest", "~google/gemini-pro-latest", "~google/gemini-flash-latest",
        "~x-ai/grok-latest", "~deepseek/deepseek-pro-latest", "~moonshotai/kimi-latest",
        "~z-ai/glm-latest", "qwen/qwen3-coder"),
       pays="Per use", key="OPENROUTER_API_KEY", keys_page="https://openrouter.ai/settings/keys",
       url="https://openrouter.ai/api/v1", note="One key for models from many companies.",
       counts="told"),
    AI("ollama", "Ollama", "own", pays="Free, on this computer", url="http://localhost:11434/v1",
       install="https://ollama.com/download", counts="calls",
       note="Runs on your own hardware. Give the model a context length of at least 64,000 tokens "
            "in Ollama's settings, or it silently forgets the start of long tasks. Small models "
            "often cannot finish a build."),
    AI("custom", "Another service", "own", pays="Depends on the service", key="MINIFACTORY_AI_KEY",
       counts="calls",
       note="Any service with an OpenAI-compatible address: LM Studio, Groq, Mistral, "
            "a company gateway."),
)}

DEFAULT_CALLS = 400                 # a real build with one round of fixes used about 270
#: A model name ends up on a command line. On Windows some of these tools are
#: .cmd files, where a stray & or % would be run rather than passed on.
MODEL = re.compile(r"^[A-Za-z0-9~][A-Za-z0-9._:/@~\[\]-]{0,119}$")
LOCAL_HOSTS = ("localhost", "127.0.0.1", "::1")


@dataclass(frozen=True)
class Choice:
    id: str = "claude"
    strong: str = ""
    fast: str = ""
    url: str = ""

    @property
    def ai(self) -> AI:
        return AIS[self.id]

    @property
    def in_dollars(self) -> bool:
        """Can a dollar limit stop this run? Only if every call has a known cost."""
        return self.ai.counts == "told" or (
            self.ai.counts == "prices" and all(config.price(m) for m in (self.strong, self.fast)))

    def model(self, tier: str) -> str:
        return {"strong": self.strong, "fast": self.fast}.get(tier, tier)

    def to_json(self) -> dict:
        return {k: v for k, v in self.__dict__.items() if v}


def choose(id: str = "", strong: str = "", fast: str = "", url: str = "", env=None) -> Choice:
    """A complete, checked choice. Anything left empty gets that AI's default."""
    env = os.environ if env is None else env
    id = (id or default(env)).strip().lower()
    if id not in AIS:
        raise ChoiceError(f"There is no AI called {id}. Choose one of: {', '.join(AIS)}.")
    ai = AIS[id]
    strong, fast = strong.strip(), fast.strip()
    if not ai.strong:                                     # no fixed list: one model may do both
        strong = strong or fast
        fast = fast or strong
        if not strong:
            raise ChoiceError(f"Name the model that {ai.name} should use.")
    strong, fast = strong or ai.strong, fast or ai.fast
    for m in (strong, fast):
        if not MODEL.match(m):
            raise ChoiceError(f"{m[:60]!r} is not a model name.")
    return Choice(id, strong, fast, address(url or env.get("MINIFACTORY_AI_URL", "")) if id == "custom" else "")


def address(url: str) -> str:
    """The key is sent here, so it may only travel encrypted or stay on this computer."""
    url = url.strip().rstrip("/")
    try:
        u = urlsplit(url)
        host, _ = u.hostname, u.port
    except ValueError:
        host = None
    if not host or u.username or u.password or u.query or u.fragment or re.search(r"\s", url):
        raise ChoiceError("Give the service's address, for example https://api.groq.com/openai/v1.")
    if u.scheme != "https" and not (u.scheme == "http" and host in LOCAL_HOSTS):
        raise ChoiceError("The address has to start with https://, unless the service runs on this computer.")
    return url.removesuffix("/chat/completions")


def default(env=None) -> str:
    env = os.environ if env is None else env
    if env.get("MINIFACTORY_AI"):
        return env["MINIFACTORY_AI"]
    if env.get("MINIFACTORY_BACKEND") == "api":           # the older name for the same wish
        return "anthropic"
    return next((a.id for a in AIS.values() if a.exe and find(a.exe)), "claude")


def from_config(raw: dict) -> Choice:
    """The AI a saved run used. Runs from before there was a choice used Claude Code."""
    return choose(**{"id": "claude", **(raw.get("ai") or {})})


def set_limits(budget, choice: Choice, max_usd: float = 0, max_calls: int = 0) -> None:
    """Dollars where every call has a price, otherwise a number of calls. 0 is no limit,
    and one of the two is always set: a run nothing can stop is the thing to avoid."""
    if choice.in_dollars:
        budget.max_calls = max_calls or (budget.max_calls if budget.max_usd else 0)
        budget.max_usd = max_usd or budget.max_usd or 5.0
    else:
        budget.max_calls = max_calls or budget.max_calls or DEFAULT_CALLS
        budget.max_usd = 0.0


# ---------------------------------------------------------------------------
# Credit where it is due
# ---------------------------------------------------------------------------
def _claude_name(model: str) -> str:
    m = re.match(r"claude-([a-z]+)-(\d+)(?:-(\d{1,2}))?(?:-|$)", model)
    return f"Claude {m[1].capitalize()} {m[2]}{'.' + m[3] if m[3] else ''}" if m else "Claude"


def _models(c: Choice) -> list[str]:
    return list(dict.fromkeys((c.strong, c.fast)))      # one name when both jobs use it


def trailer(c: Choice) -> str:
    """The last line of every commit. Only Claude has a co-author address we know
    to be right; a guessed address could credit a stranger's GitHub account."""
    if c.id in ("claude", "anthropic"):
        return f"\n\nCo-Authored-By: {_claude_name(c.strong)} <noreply@anthropic.com>"
    return f"\n\nAssisted-by: {c.ai.name} ({", ".join(_models(c))})"


def made_with(c: Choice) -> str:
    if c.id == "claude":
        return "🤖 Generated with [Claude Code](https://claude.com/claude-code)"
    return f"🤖 Generated with {c.ai.name} ({" and ".join(f"`{m}`" for m in _models(c))})"


# ---------------------------------------------------------------------------
# What is ready on this computer
# ---------------------------------------------------------------------------
def find(exe: str) -> str:
    """The program's path, or "". VS Code puts a `copilot` on the PATH that only offers
    to install the real one, so that does not count."""
    for folder in os.environ.get("PATH", "").split(os.pathsep):
        if folder and "copilot-shim" not in folder and (hit := shutil.which(exe, path=folder)):
            return hit
    return ""


SECRETS = tuple({a.key for a in AIS.values() if a.key} | {
    "CODEX_API_KEY", "GOOGLE_API_KEY", "GH_TOKEN", "GITHUB_TOKEN", "COPILOT_GITHUB_TOKEN"})


def clean_env(*keep: str) -> dict:
    """The environment without keys, for programs that have no business seeing them:
    a project's own tests, and every AI other than the one the key belongs to."""
    return {k: v for k, v in os.environ.items() if k.upper() not in SECRETS or k.upper() in keep}


def _run(*cmd: str) -> tuple[int, str]:
    try:
        p = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace",
                           timeout=20, stdin=subprocess.DEVNULL, env=clean_env("CODEX_API_KEY"))
        return p.returncode, p.stdout or ""
    except (OSError, subprocess.TimeoutExpired):
        return -1, ""


def _local_models(url: str) -> list[str] | None:
    """Models a service on this computer offers, or None if nothing answers."""
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open(f"{url}/models", timeout=2) as r:
            rows = json.loads(r.read(2_000_000)).get("data") or []
        return [m["id"] for m in rows if isinstance(m.get("id"), str) and MODEL.match(m["id"])][:200]
    except (OSError, ValueError, AttributeError, TypeError):
        return None


def status(ai: AI, env=None) -> dict:
    """state: ready | unsure (cannot be told without a call) | sign_in | install | key | offline | empty"""
    env = os.environ if env is None else env
    out = {"state": "ready", "models": list(ai.models)}
    if ai.exe:
        path = find(ai.exe)
        if not path:
            out["state"] = "install"
        elif ai.id == "claude":
            code, text = _run(path, "auth", "status")
            try:
                out["state"] = "ready" if json.loads(text).get("loggedIn") else "sign_in"
            except ValueError:
                out["state"] = "unsure"                   # an older version without this command
        elif ai.id == "codex":
            out["state"] = "ready" if _run(path, "login", "status")[0] == 0 else "sign_in"
        else:
            out["state"] = "unsure"
    elif ai.id == "ollama":
        models = _local_models(ai.url)
        out.update(state="offline" if models is None else "ready" if models else "empty", models=models or [])
    elif ai.id == "custom":
        out["state"] = "unsure"
    elif ai.key and not env.get(ai.key):
        out["state"] = "key"
    return out


def describe(ai: AI, env=None) -> dict:
    """Everything the page needs. Says that a key exists, never what it is."""
    env = os.environ if env is None else env
    return {"id": ai.id, "name": ai.name, "kind": ai.kind, "strong": ai.strong, "fast": ai.fast,
            "pays": ai.pays, "install": ai.install, "signin": ai.signin, "key": ai.key,
            "keys_page": ai.keys_page, "note": ai.note, "counts": ai.counts,
            "priced": list(config.PRICES) if ai.counts == "prices" else [], "has_key": bool(ai.key and env.get(ai.key)),
            **status(ai, env)}


def try_out(choice: Choice, env=None) -> list[dict]:
    """One tiny call per model: the only real proof that a name and a sign-in work."""
    from . import llm, schemas
    tool = schemas._tool("say_ready", "Say that you are ready.", {"word": {"type": "string"}}, ["word"])

    def one(model: str) -> dict:
        row = {"model": model, "ok": False, "text": ""}
        try:
            provider = llm.make_provider(False, choice=choice, env=env)
            resp = provider.call(model=model, system="You are checking a connection.", tools=[tool],
                                 user=[{"role": "user", "content": "Call say_ready with the word ready."}],
                                 effort="low", who="test")
            row["ok"] = [c.name for c in llm.tool_calls(resp)] == ["say_ready"]
            row["text"] = "" if row["ok"] else "It answered, but not in the form the factory needs."
        except llm.LLMError as exc:
            row["text"] = str(exc)[:500]
        return row

    with ThreadPoolExecutor(max_workers=2) as pool:
        return list(pool.map(one, dict.fromkeys((choice.strong, choice.fast))))
