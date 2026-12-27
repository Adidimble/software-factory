```json
{
  "name": "python",
  "summary": "Python 3, zero third-party dependencies, stdlib unittest.",
  "triggers": ["python", "py", "django", "flask", "fastapi", "pytest"],
  "test_cmd": "python -m unittest discover -s tests -v",
  "acceptance_dir": "tests/acceptance",
  "acceptance_file": "tests/acceptance/test_acceptance.py",
  "source_dir": "src",
  "detect_files": ["pyproject.toml", "setup.py", "requirements.txt", "*.py"],
  "gitignore": ["__pycache__/", "*.pyc", ".venv/", "dist/", "*.egg-info/"]
}
```

## Layout to scaffold

```
<project>/
  src/<package>/__init__.py      public surface, imported by tests
  tests/__init__.py
  tests/acceptance/__init__.py
  tests/acceptance/test_acceptance.py    the frozen acceptance suite
  README.md
  .gitignore
```

`tests/acceptance/__init__.py` and `tests/__init__.py` must both exist or
`unittest discover` will not find the acceptance suite. An existing project may
lack them: then add them along with the suite.

## How tests import the code

Acceptance tests must import the public surface the way a real user would.
Add this preamble once, at the top of the acceptance file, so the suite runs
from a bare checkout with no install step and no `PYTHONPATH`:

```python
import os
import sys
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "src"))
```

## Conventions

- Python 3.10+. No third-party packages unless the request names one: a
  dependency is a deployment decision the user did not make.
- `unittest`, not pytest, for the same reason - it is in the standard library.
- Compare floats with `assertAlmostEqual`, never `assertEqual`.
- Use `assertRaises` as a context manager and assert on the error type the spec
  names, not on the message text.
