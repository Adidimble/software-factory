"""Provenance. Every event, every token, every dollar - appended, never rewritten.

This is what turns "the agent did something" into an auditable change.
"""
from __future__ import annotations

import json
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path

from . import config


@dataclass
class Usage:
    input_tokens: int = 0
    output_tokens: int = 0
    cache_read_tokens: int = 0
    cache_write_tokens: int = 0
    usd: float = 0.0
    calls: int = 0

    def add(self, model: str, u) -> float:
        """Accumulate one API response's usage; returns the cost of that call."""
        inp = getattr(u, "input_tokens", 0) or 0
        out = getattr(u, "output_tokens", 0) or 0
        cr = getattr(u, "cache_read_input_tokens", 0) or 0
        cw = getattr(u, "cache_creation_input_tokens", 0) or 0
        p_in, p_out = config.price(model) or (0.0, 0.0)
        cost = (
            inp * p_in
            + cr * p_in * 0.1       # cache reads are ~10% of input price
            + cw * p_in * 1.25      # cache writes are ~125%
            + out * p_out
        ) / 1_000_000
        told = getattr(u, "usd", None)
        cost = cost if told is None else told    # an AI that reports its real cost wins
        self.input_tokens += inp
        self.output_tokens += out
        self.cache_read_tokens += cr
        self.cache_write_tokens += cw
        self.usd += cost
        self.calls += 1
        return cost

    @property
    def text(self) -> str:
        """Some AIs never say what they cost. Then the calls are the honest number."""
        return f"${self.usd:.3f}" if self.usd else f"{self.calls} AI calls"

    def as_dict(self) -> dict:
        return dict(self.__dict__)


class StopRequested(RuntimeError):
    """Someone asked the run to stop. Raised between steps, never mid-write."""


class BudgetReached(StopRequested):
    """The limit is used up. Raised before a model call, not after."""


class Metered:
    """A provider that asks what is left before every call.

    Checking once per orchestrator turn is not enough: one turn can start four
    reviewers with several calls each. Calls already in flight still finish, so
    the overshoot is at most those.
    """

    def __init__(self, provider, ledger, budget):
        self._provider, self._ledger, self._budget = provider, ledger, budget

    def call(self, **kw):
        if over := self._budget.used_up(self._ledger.usage):
            raise BudgetReached(over)
        return self._provider.call(**kw)

    def __getattr__(self, name):
        return getattr(self._provider, name)


def awake() -> float:
    """Seconds the computer has been awake. A laptop that slept for two days has not
    worked for two days, and must not use up the run's time limit doing it."""
    if sys.platform == "win32":                # elsewhere monotonic() already skips sleep
        import ctypes
        ticks = ctypes.c_ulonglong()
        if ctypes.windll.kernel32.QueryUnbiasedInterruptTime(ctypes.byref(ticks)):
            return ticks.value / 10_000_000
    return time.monotonic()


class Ledger:
    """Append-only JSONL event log + live console echo."""

    def __init__(self, run_dir: Path, quiet: bool = False):
        self.run_dir = run_dir
        self.path = run_dir / "ledger.jsonl"
        self.started = awake()
        self.usage = Usage()
        self.quiet = quiet
        run_dir.mkdir(parents=True, exist_ok=True)
        if self.path.exists():
            with self.path.open("rb+") as fh:
                if fh.seek(0, 2) and (fh.seek(-1, 2), fh.read(1))[1] != b"\n":
                    fh.write(b"\n")            # killed mid-line: keep the next event off it

    def events(self) -> list[dict]:
        """What is on record. A line cut off when the run was killed is skipped."""
        out = []
        for line in self.path.read_text(encoding="utf-8", errors="replace").split("\n"):
            try:
                out.append(json.loads(line))
            except ValueError:
                continue
        return out

    @property
    def elapsed(self) -> float:
        return awake() - self.started

    def event(self, _kind: str, **fields) -> None:
        """`_kind` is underscored so an event field may itself be named `kind`."""
        rec = {"t": round(self.elapsed, 2), "ts": round(time.time(), 1), "kind": _kind, **fields}
        with self.path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(rec, ensure_ascii=False, default=str) + "\n")
        if not self.quiet:
            self._echo(rec)

    def charge(self, resp, who: str) -> float:
        """Record one answer under the model that really gave it."""
        model = getattr(resp, "model", "")
        cost = self.usage.add(model, resp.usage)
        self.event(
            "llm_call", who=who, model=model, usd=round(cost, 5),
            total_usd=round(self.usage.usd, 4),
        )
        if (self.run_dir / "stop").exists():
            raise StopRequested("stopped on request")
        return cost

    # -- console ------------------------------------------------------------
    _ICONS = {
        "run_start": "[>]", "intake": "[i]", "requirement": "[\"]",
        "assumption": "[~]", "spec": "[S]", "clarify": "[?]", "phase": "[=]",
        "freeze": "[L]", "tests_before": "[b]", "redproof": "[r]", "gate": "[G]", "dispatch": "[+]",
        "subagent_done": "[<]", "tool": "[.]", "verify": "[T]", "review": "[R]",
        "finding": "[!]", "halt": "[#]", "llm_call": "[$]", "worktree": "[W]",
        "integrate": "[M]", "escalate": "[!]",
    }

    def _echo(self, rec: dict) -> None:
        kind = rec["kind"]
        if kind == "llm_call":
            return  # too chatty for the console; it is in the ledger
        icon = self._ICONS.get(kind, "[ ]")
        detail = " ".join(
            f"{k}={v}" for k, v in rec.items()
            if k not in ("t", "ts", "kind") and v not in (None, "", [], {})
        )
        if len(detail) > 220:
            detail = detail[:217] + "..."
        print(f"{rec['t']:>7.1f}s {icon} {kind:<14} {detail}", file=sys.stderr, flush=True)
