"""The Agent-Computer Interface.

SWE-agent's finding, in one line: the *shape of the tools* moves the needle
more than the wording of the prompt. So:

  * every edit is checked immediately and the error comes back in the tool
    result, where the model will actually read it;
  * `edit_file` refuses an ambiguous match instead of guessing;
  * reads are windowed and line-numbered, so the model can cite a location;
  * paths are resolved against a root and anything that escapes it is refused;
  * the explorer physically cannot write. Privilege separation, not politeness.
"""
from __future__ import annotations

import fnmatch
import py_compile
import re
import subprocess
import tempfile
from pathlib import Path

from .ais import clean_env


class ToolError(RuntimeError):
    pass


MAX_READ_LINES = 400
MAX_OUTPUT_CHARS = 8000
MAX_READ_CHARS = 48000     # a 400-line window must arrive whole, or a reviewer reads half a diff


def _clip(s: str, limit: int = MAX_OUTPUT_CHARS) -> str:
    if len(s) <= limit:
        return s
    return s[:limit] + f"\n...[clipped, {len(s) - limit} more chars]"


# android_verify | python unittest | node --test (TAP)
_FAILING = re.compile(r"^\s*(?:FAILED-TEST |(?:FAIL|ERROR): |not ok \d+ - )(.+?)\s*$", re.M)
# node --test (spec, its default since Node 23). The time differs on every run, so it is not the name.
_FAILING_NODE = re.compile(r"^\s*\u2716 (.+?) \(\d[\d.]*ms\)\s*$", re.M)
# pytest's short summary. The message after " - " is not the name either.
_FAILING_PYTEST = re.compile(r"^(?:FAILED|ERROR) (\S+\.py(?:::.+?)?)(?: - .*)?$", re.M)


def failing_tests(output: str) -> set[str]:
    """The names of the failing tests, for every runner we can read."""
    return {name for pattern in (_FAILING, _FAILING_NODE, _FAILING_PYTEST)
            for name in pattern.findall(output)}


def could_not_load(name: str) -> bool:
    """Is this "failure" a test file that never loaded, rather than a test that ran?

    unittest reports such a file as a _FailedTest; node and pytest report its path.
    """
    return "_FailedTest" in name or bool(re.search(r"\.(?:py|[cm]?[jt]s)$", name))


class Workspace:
    """A rooted view of one worktree. All paths are relative to `root`."""

    def __init__(self, root: Path, writable: bool, test_cmd: list[str] | None = None,
                 frozen: list[str] | None = None):
        self.root = Path(root).resolve()
        self.writable = writable
        self.test_cmd = test_cmd or []
        self.baseline_failing: set[str] = set()   # red before this task started
        self.last_failing: set[str] = set()
        self.last_compiled = False
        self.last_finished = False      # the command started and exited by itself
        # Frozen paths are the acceptance suite. Making this a tool-level refusal
        # rather than a prompt instruction closes the single most expensive hole
        # in agentic coding: an agent that cannot fix the code edits the test
        # until it passes, and every gate downstream then trusts a green run that
        # proves nothing.
        self.frozen = {Path(f).as_posix() for f in (frozen or [])}

    # -- guards -------------------------------------------------------------
    def _resolve(self, rel: str) -> Path:
        p = (self.root / rel).resolve()
        try:
            p.relative_to(self.root)
        except ValueError:
            raise ToolError(f"path escapes the workspace root: {rel}")
        return p

    def _require_write(self, rel: str = "") -> None:
        if not self.writable:
            raise ToolError("this agent is read-only; it cannot modify files")
        if rel and Path(rel).as_posix() in self.frozen:
            raise ToolError(
                f"{rel} is FROZEN: it is the acceptance suite that defines whether "
                "your work is correct, and no implementer may edit it. If you believe "
                "a test is wrong, stop and report done=false naming the test and why. "
                "Changing it would make the whole run meaningless."
            )

    # -- read ---------------------------------------------------------------
    def list_dir(self, path: str = ".") -> str:
        d = self._resolve(path)
        if not d.exists():
            raise ToolError(f"no such directory: {path}")
        rows = []
        for item in sorted(d.iterdir()):
            if item.name in {".git", "__pycache__"}:
                continue
            kind = "dir " if item.is_dir() else "file"
            size = "" if item.is_dir() else f" {item.stat().st_size}b"
            rows.append(f"{kind} {item.relative_to(self.root).as_posix()}{size}")
        return _clip("\n".join(rows) or "(empty)")

    def read_file(self, path: str, start: int = 1, limit: int = MAX_READ_LINES) -> str:
        f = self._resolve(path)
        if not f.exists():
            raise ToolError(f"no such file: {path}")
        lines = f.read_text(encoding="utf-8", errors="replace").splitlines()
        start = max(1, int(start))
        chunk = lines[start - 1: start - 1 + int(limit)]
        body = "\n".join(f"{start + i:>5}| {ln}" for i, ln in enumerate(chunk))
        tail = "" if start - 1 + len(chunk) >= len(lines) else f"\n...[{len(lines) - (start - 1 + len(chunk))} more lines]"
        return _clip(f"{path} ({len(lines)} lines)\n{body}{tail}", MAX_READ_CHARS)

    def grep(self, pattern: str, glob: str = "**/*.py") -> str:
        hits = []
        for f in sorted(self.root.rglob("*")):
            if not f.is_file() or ".git" in f.parts or "__pycache__" in f.parts:
                continue
            rel = f.relative_to(self.root).as_posix()
            if not fnmatch.fnmatch(rel, glob) and not fnmatch.fnmatch(f.name, glob):
                continue
            try:
                for i, line in enumerate(f.read_text(encoding="utf-8", errors="replace").splitlines(), 1):
                    if pattern in line:
                        hits.append(f"{rel}:{i}: {line.strip()[:160]}")
            except OSError:
                continue
        return _clip("\n".join(hits[:200]) or f"no matches for {pattern!r} in {glob}")

    # -- write (coder only) --------------------------------------------------
    def write_file(self, path: str, content: str) -> str:
        self._require_write(path)
        f = self._resolve(path)
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text(content, encoding="utf-8", newline="\n")
        return f"wrote {path} ({len(content.splitlines())} lines)\n{self._lint(f, path)}"

    def edit_file(self, path: str, old: str, new: str) -> str:
        self._require_write(path)
        f = self._resolve(path)
        if not f.exists():
            raise ToolError(f"no such file: {path}")
        text = f.read_text(encoding="utf-8")
        count = text.count(old)
        if count == 0:
            raise ToolError(
                f"`old` not found in {path}. Read the file again and copy the exact text, "
                "including indentation."
            )
        if count > 1:
            raise ToolError(
                f"`old` matches {count} places in {path}; it must match exactly one. "
                "Include surrounding lines to disambiguate."
            )
        f.write_text(text.replace(old, new, 1), encoding="utf-8", newline="\n")
        return f"edited {path}\n{self._lint(f, path)}"

    def delete_file(self, path: str) -> str:
        self._require_write(path)
        f = self._resolve(path)
        if not f.is_file():
            raise ToolError(f"no such file: {path}")
        f.unlink()
        return f"deleted {path}"

    def _lint(self, f: Path, rel: str) -> str:
        """Immediate feedback. This is the single highest-value tool behaviour."""
        if f.suffix != ".py":
            return "lint: skipped (not python)"
        try:
            py_compile.compile(str(f), cfile=tempfile.mktemp(suffix=".pyc"), doraise=True)
            return "lint: OK"
        except py_compile.PyCompileError as exc:
            return f"lint: SYNTAX ERROR - fix this before doing anything else\n{exc}"

    def made_progress(self) -> bool:
        """Did the last run turn some red tests green and break nothing?

        A task that is one part of a larger build cannot make the whole suite
        pass, and must still be judged by the suite. So: it compiles, every
        failure left was failing before, and at least one is gone.
        """
        return (self.last_compiled and bool(self.last_failing)
                and self.last_failing < self.baseline_failing)

    # -- ground truth --------------------------------------------------------
    def run_tests(self, timeout: int = 240) -> tuple[bool, str]:
        # Whatever the last run said is not true of this one.
        self.last_failing, self.last_compiled, self.last_finished = set(), False, False
        if not self.test_cmd:
            return False, "no test command configured"
        # Do not let the test run dirty the repo with bytecode: a tracked .pyc
        # that changes on every run makes branch switching fail and makes every
        # diff noisy.
        # Nor hand it any keys: a model wrote this code minutes ago.
        env = {**clean_env(), "PYTHONDONTWRITEBYTECODE": "1", "PYTHONIOENCODING": "utf-8"}
        try:
            proc = subprocess.run(
                self.test_cmd, cwd=self.root, capture_output=True,
                text=True, encoding="utf-8", errors="replace", timeout=timeout, env=env,
            )
        except subprocess.TimeoutExpired:
            return False, f"tests timed out after {timeout}s"
        except OSError as exc:
            return False, f"could not run tests: {exc}"
        out = (proc.stdout or "") + (("\n" + proc.stderr) if proc.stderr else "")
        self.last_finished = True
        self.last_failing = failing_tests(out)      # before clipping
        self.last_compiled = "COMPILE ERROR" not in out
        return proc.returncode == 0, _clip(out.strip() or f"(exit {proc.returncode}, no output)")
