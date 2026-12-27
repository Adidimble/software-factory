"""Archetypes and stacks: the factory's priors about what things normally are.

"Make me a calculator" is not underspecified because the user was lazy. It is
underspecified because a calculator has a conventional shape that both parties
assume. The factory's job is to supply that shape, say out loud that it did,
and let anything the user actually stated override it.

An archetype is a human-editable markdown file: a machine-readable ```json
header followed by prose the spec writer reads. Adding a new archetype or stack
is adding a file - no Python changes.
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass
from pathlib import Path

_JSON_FENCE = re.compile(r"```json\s*\n(.*?)\n```", re.S)

ROOT = Path(__file__).parent


@dataclass
class Doc:
    name: str
    meta: dict
    body: str
    path: Path

    @property
    def triggers(self) -> list[str]:
        return [t.lower() for t in self.meta.get("triggers", [])]


def _load_dir(sub: str) -> dict[str, Doc]:
    out: dict[str, Doc] = {}
    d = ROOT / sub
    if not d.exists():
        return out
    for f in sorted(d.glob("*.md")):
        text = f.read_text(encoding="utf-8")
        m = _JSON_FENCE.search(text)
        if not m:
            continue
        meta = json.loads(m.group(1).replace("{minifactory}", ROOT.as_posix()))
        body = text[m.end():].strip()
        name = meta.get("name") or f.stem
        out[name] = Doc(name=name, meta=meta, body=body, path=f)
    return out


def archetypes() -> dict[str, Doc]:
    return _load_dir("archetypes")


def stacks() -> dict[str, Doc]:
    return _load_dir("stacks")


def catalogue(docs: dict[str, Doc]) -> str:
    """A short menu for the model to choose from - names, triggers, one line."""
    rows = []
    for d in docs.values():
        rows.append(f"- **{d.name}** - {d.meta.get('summary', '')}  "
                    f"(triggers: {', '.join(d.triggers) or 'none'})")
    return "\n".join(rows)


def keyword_shortlist(intent: str, docs: dict[str, Doc], limit: int = 4) -> list[str]:
    """Cheap pre-filter. The model still makes the call - keyword matching alone
    is brittle, but it keeps the prompt short."""
    text = intent.lower()
    scored = []
    for d in docs.values():
        score = sum(1 for t in d.triggers if t in text)
        if score:
            scored.append((score, d.name))
    scored.sort(reverse=True)
    return [n for _, n in scored[:limit]]
