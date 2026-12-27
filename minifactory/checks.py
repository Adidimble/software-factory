"""Deterministic checks over a diff.

Anything a regular expression can decide, a regular expression decides. Models
are for judgement; they are a poor and expensive substitute for grep, and they
are not reproducible, which matters when the output is a blocking review.

These run before the lenses and their results are handed to the lenses as
evidence, so a lens spends its turns reasoning about a finding rather than
hunting for it.
"""
from __future__ import annotations

import math
import re
from collections import Counter
from dataclasses import dataclass

# --- secrets ----------------------------------------------------------------
SECRET_PATTERNS = [
    ("aws_access_key", re.compile(r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b")),
    ("private_key", re.compile(r"-----BEGIN (?:RSA |EC |OPENSSH |PGP )?PRIVATE KEY-----")),
    ("github_token", re.compile(r"\bgh[pousr]_[A-Za-z0-9]{36,}\b")),
    ("slack_token", re.compile(r"\bxox[abprs]-[A-Za-z0-9-]{10,}\b")),
    ("google_api_key", re.compile(r"\bAIza[0-9A-Za-z_\-]{35}\b")),
    ("stripe_key", re.compile(r"\b[sr]k_(?:live|test)_[A-Za-z0-9]{16,}\b")),
    ("jwt", re.compile(r"\beyJ[A-Za-z0-9_\-]{10,}\.[A-Za-z0-9_\-]{10,}\.[A-Za-z0-9_\-]{10,}\b")),
    ("anthropic_key", re.compile(r"\bsk-ant-[A-Za-z0-9_\-]{20,}\b")),
    ("openai_key", re.compile(r"\bsk-[A-Za-z0-9]{32,}\b")),
    ("password_assignment", re.compile(
        r"(?i)\b(?:password|passwd|secret|api_?key|token|credential)\s*[:=]\s*"
        r"[\"'][^\"'\s]{8,}[\"']")),
    ("connection_string", re.compile(
        r"(?i)\b(?:postgres|postgresql|mysql|mongodb(?:\+srv)?|redis|amqp)://"
        r"[^\s:@/]+:[^\s:@/]+@")),
]

PLACEHOLDER = re.compile(
    r"(?i)(example|sample|dummy|placeholder|your[-_]?|xxx+|changeme|redacted|\*{4,}|"
    r"<[^>]{3,30}>|\$\{[^}]+\}|os\.environ|process\.env|getenv)")

# --- risky code -------------------------------------------------------------
RISK_PATTERNS = [
    ("shell_injection", re.compile(r"(?:subprocess\.\w+\([^)]*shell\s*=\s*True|os\.system\(|"
                                   r"child_process\.exec\()"),
     "a shell is invoked; if any part of the command comes from input this is command injection"),
    ("eval_exec", re.compile(r"\b(?:eval|exec)\s*\(|new\s+Function\s*\("),
     "arbitrary code execution from a string"),
    ("unsafe_deser", re.compile(r"\b(?:pickle\.loads?|yaml\.load\s*\((?![^)]*Safe)|"
                                r"marshal\.loads)\b"),
     "deserialising untrusted data can execute code"),
    # Two shapes, because a diff often shows only one of them: the query built
    # inline inside execute(), and the query assembled into a variable several
    # lines before anyone executes it.
    ("sql_string_build", re.compile(
        r"(?i)(?:execute|query)\s*\(\s*[f\"'].*(?:SELECT|INSERT|UPDATE|DELETE)"
        r".*(?:\{|\+|%s*[\"']?\s*%)"
        r"|[\"'][^\"']*\b(?:SELECT|INSERT\s+INTO|UPDATE|DELETE\s+FROM)\b[^\"']*[\"']"
        r"\s*(?:\+|%|\.format\s*\()"
        r"|f[\"'][^\"']*\b(?:SELECT|INSERT\s+INTO|UPDATE|DELETE\s+FROM)\b[^\"']*\{"),
     "SQL assembled by string formatting rather than parameters"),
    ("verify_disabled", re.compile(r"(?i)verify\s*=\s*False|rejectUnauthorized\s*:\s*false|"
                                   r"CURLOPT_SSL_VERIFYPEER\s*,\s*(?:0|false)"),
     "TLS certificate verification turned off"),
    ("path_traversal", re.compile(r"(?:open|readFile|sendFile|join)\s*\([^)]*"
                                  r"(?:request\.|req\.|params\[|args\[|argv\[)"),
     "a path built from request input without normalisation"),
    ("broad_except", re.compile(r"except\s*(?:Exception)?\s*:\s*(?:\n\s*pass|\s*pass)"),
     "an exception is swallowed silently"),
    ("debug_left_on", re.compile(r"(?i)\bdebug\s*=\s*True|app\.run\([^)]*debug\s*=\s*True"),
     "debug mode enabled in committed code"),
    ("wildcard_cors", re.compile(r"(?i)access-control-allow-origin[\"'\s:]*\*|"
                                 r"cors\([^)]*origin\s*:\s*[\"']\*"),
     "CORS opened to every origin"),
]

DEP_FILES = ("requirements.txt", "package.json", "pyproject.toml", "go.mod",
             "Gemfile", "pom.xml", "Cargo.toml", "build.gradle")
TEST_PATH = re.compile(r"(?:^|/)(?:tests?|spec|__tests__)/|(?:_test|\.test|\.spec|test_)")
ASSERT_LINE = re.compile(r"\b(?:assert\w*|expect|should|t\.(?:Error|Fatal))\b")


@dataclass
class Signal:
    kind: str
    location: str
    detail: str
    severity: str = "must_fix"   # must_fix | accepted_risk | note


def _entropy(s: str) -> float:
    if not s:
        return 0.0
    counts = Counter(s)
    return -sum((c / len(s)) * math.log2(c / len(s)) for c in counts.values())


def _parse_hunks(diff: str):
    """Yield (path, line_no, line, kind) for every +/- line in a unified diff."""
    path, new_no = "?", 0
    for raw in diff.splitlines():
        if raw.startswith("+++ b/"):
            path, new_no = raw[6:].strip(), 0
            continue
        if raw.startswith("--- ") or raw.startswith("diff --git"):
            continue
        if raw.startswith("@@"):
            m = re.search(r"\+(\d+)", raw)
            new_no = int(m.group(1)) - 1 if m else 0
            continue
        if raw.startswith("+"):
            new_no += 1
            yield path, new_no, raw[1:], "added"
        elif raw.startswith("-"):
            yield path, new_no, raw[1:], "removed"
        else:
            new_no += 1


def scan(diff: str) -> list[Signal]:
    """Every deterministic signal we can get from the diff alone."""
    out: list[Signal] = []
    added_tests = removed_asserts = added_asserts = 0
    deleted_test_files: set[str] = set()
    touched: set[str] = set()

    for path, line_no, text, kind in _parse_hunks(diff):
        touched.add(path)
        loc = f"{path}:{line_no}"

        if kind == "added":
            for name, pattern in SECRET_PATTERNS:
                if pattern.search(text):
                    if PLACEHOLDER.search(text):
                        out.append(Signal("secret_placeholder", loc,
                                          f"looks like a {name} but reads as a placeholder "
                                          f"or an env lookup", "note"))
                    else:
                        out.append(Signal("secret", loc,
                                          f"a live-looking {name} is being committed", "must_fix"))
                    break
            for token in re.findall(r"[\"']([A-Za-z0-9+/=_\-]{32,})[\"']", text):
                if _entropy(token) > 4.4 and not PLACEHOLDER.search(text):
                    out.append(Signal("high_entropy_string", loc,
                                      f"a {len(token)}-character high-entropy literal "
                                      f"(entropy {_entropy(token):.1f}); if it is a credential "
                                      f"it must come from the environment", "accepted_risk"))
                    break
            for name, pattern, why in RISK_PATTERNS:
                if pattern.search(text):
                    out.append(Signal(name, loc, why,
                                      "must_fix" if name in
                                      ("shell_injection", "eval_exec", "unsafe_deser",
                                       "sql_string_build", "verify_disabled")
                                      else "accepted_risk"))
            if TEST_PATH.search(path) and ASSERT_LINE.search(text):
                added_asserts += 1
            if TEST_PATH.search(path) and re.match(r"\s*(?:def test|it\(|test\()", text):
                added_tests += 1
            if any(path.endswith(d) for d in DEP_FILES):
                dep = text.strip().strip(',"')
                if path.endswith(".gradle") and not re.match(
                        r"(?:\w*[iI]mplementation|api|compileOnly|classpath|id)\b", dep):
                    continue
                if dep and not dep.startswith(("#", "//", "{", "}", "[", "]")):
                    out.append(Signal("dependency_added", loc,
                                      f"new dependency `{dep[:60]}` - every one is a supply-chain "
                                      f"and licence decision", "accepted_risk"))
        else:  # removed
            if TEST_PATH.search(path):
                if ASSERT_LINE.search(text):
                    removed_asserts += 1
                if re.match(r"\s*(?:def test|it\(|test\()", text):
                    deleted_test_files.add(path)

    if removed_asserts:
        out.append(Signal(
            "assertions_removed", ", ".join(sorted(deleted_test_files)) or "tests",
            f"{removed_asserts} assertion line(s) removed from tests, and {added_asserts} added. "
            f"A change that makes the suite pass by weakening it is the most expensive defect "
            f"a review can miss, because every gate downstream trusts the green result.",
            "must_fix" if removed_asserts > added_asserts else "accepted_risk"))

    code_files = [p for p in touched if not TEST_PATH.search(p)
                  and p.split(".")[-1] in ("py", "js", "ts", "go", "rb", "java", "rs", "php")]
    if code_files and added_tests == 0 and added_asserts == 0:
        out.append(Signal("no_new_tests", ", ".join(sorted(code_files)[:4]),
                          f"{len(code_files)} code file(s) changed and no test assertion was "
                          f"added anywhere in the diff", "accepted_risk"))
    return out


def render(signals: list[Signal]) -> str:
    if not signals:
        return "_No deterministic signal fired._"
    rows = ["| severity | kind | location | detail |", "|---|---|---|---|"]
    for s in signals:
        rows.append(f"| {s.severity} | {s.kind} | `{s.location}` | "
                    f"{s.detail.replace('|', '/')[:200]} |")
    return "\n".join(rows)
