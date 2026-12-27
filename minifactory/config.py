"""Configuration: models, prices, budgets, gate policy.

Every number here is a *limit*, not a suggestion. A factory without limits is
an expensive random text generator.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

# --- Models -----------------------------------------------------------------
# The orchestrator reasons about strategy and never touches code, so it gets the
# strongest model. Workers do bounded, well-specified jobs, so they get a cheaper
# one. Review lenses are read-only and parallel, so they get the cheap one too.
# Which models these are depends on the chosen AI: see ais.py.
ORCHESTRATOR_MODEL = "strong"
WORKER_MODEL = "fast"
LENS_MODEL = "fast"

# Effort is the first cost/quality lever. Long-horizon planning repays it;
# bounded worker tasks usually do not.
ORCHESTRATOR_EFFORT = "high"
WORKER_EFFORT = "medium"
LENS_EFFORT = "medium"

# USD per 1M tokens: (input, output), checked December 2026. Cache reads are
# ~0.1x input. An AI that reports its own cost overrides this. A model that is not
# listed has no known price, and its runs are limited by calls instead.
PRICES = {
    "claude-fable-5-2": (8.00, 40.00),
    "claude-opus-5-6": (4.00, 20.00),
    "claude-sonnet-5-6": (2.00, 10.00),
    "claude-haiku-5-5": (0.10, 0.50),
    "gpt-6.3-astra": (8.00, 40.00),
    "gpt-6.2-astra": (8.00, 40.00),
    "gpt-6.2-sol": (2.00, 10.00),
    "gpt-6.1-sol": (2.00, 10.00),
    "gpt-6.1-terra": (1.00, 5.00),
    "gpt-6-luna": (0.10, 0.50),
    "gemini-4-carbon": (4.00, 20.00),
    "gemini-4-neon": (3.00, 15.00),
    "gemini-4-hydrogen": (1.50, 7.50),
    "gemini-helium": (1.50, 7.50),
}


def price(model: str) -> tuple[float, float] | None:
    return PRICES.get(model)


MAX_TOKENS = 16000  # non-streaming default; see claude-api guidance


@dataclass
class Budget:
    """Termination discipline. Every one of these is a HALT condition."""

    max_orchestrator_turns: int = 12
    max_subagent_turns: int = 16
    max_lens_turns: int = 10
    max_coder_attempts: int = 3        # per task, then the task is blocked
    max_usd: float = 3.00              # 0: this AI has no prices, so max_calls limits it
    max_calls: int = 0                 # 0: no limit on the number of AI calls
    max_wall_seconds: int = 1800
    subagent_timeout_seconds: int = 300

    def used_up(self, usage) -> str:
        """Why no further AI call may be made, or nothing."""
        if self.max_usd and usage.usd >= self.max_usd:
            return f"spend limit reached (${usage.usd:.2f} of ${self.max_usd:.2f})"
        if self.max_calls and usage.calls >= self.max_calls:
            return f"limit on AI calls reached ({usage.calls} of {self.max_calls})"
        return ""

    def spent(self, usage) -> str:
        return (f"${usage.usd:.3f} / ${self.max_usd:.2f}" if self.max_usd
                else f"{usage.calls} / {self.max_calls or 'unlimited'} AI calls")


@dataclass
class GatePolicy:
    """Which gates must pass before the run can report `done`."""

    require_stated_requirement_coverage: bool = True   # G0
    require_spec_acceptance_criteria: bool = True      # G1
    require_red_first_proof: bool = True               # G2a
    require_green_tests: bool = True       # ground truth
    require_no_open_must_fix: bool = True
    require_human_approval: bool = True    # the merge button stays human


@dataclass
class FactoryConfig:
    repo: Path
    test_cmd: list[str]
    intent: str
    run_dir: Path
    budget: Budget = field(default_factory=Budget)
    gates: GatePolicy = field(default_factory=GatePolicy)
    mock: bool = False
    auto_approve: bool = False
    stack_override: str = ""
    interactive: bool = False
    approve_spec: bool = False      # stop after the spec until a human approves it
    ai: dict = field(default_factory=dict)      # ais.Choice as saved; empty means Claude Code

    def to_json(self) -> dict:
        return {
            "repo": str(self.repo),
            "test_cmd": self.test_cmd,
            "intent": self.intent,
            "run_dir": str(self.run_dir),
            "budget": self.budget.__dict__,
            "gates": self.gates.__dict__,
            "mock": self.mock,
            "auto_approve": self.auto_approve,
            "stack_override": self.stack_override,
            "interactive": self.interactive,
            "approve_spec": self.approve_spec,
            "ai": self.ai,
        }
