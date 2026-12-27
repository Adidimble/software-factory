"""Zero-dependency test runner. Exit code is the factory's ground truth.

Whatever this says, goes. No agent's opinion overrides it.
"""
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))

import calc  # noqa: E402

FAILURES = []


def eq(got, want):
    assert got == want, f"got {got!r}, want {want!r}"


def raises(exc_type, fn):
    try:
        fn()
    except exc_type:
        return
    except Exception as exc:  # noqa: BLE001
        raise AssertionError(f"raised {type(exc).__name__}, expected {exc_type.__name__}") from exc
    raise AssertionError(f"did not raise {exc_type.__name__}")


def check(name, fn):
    try:
        fn()
        print(f"  PASS {name}")
    except Exception as exc:  # noqa: BLE001
        FAILURES.append(name)
        print(f"  FAIL {name}: {type(exc).__name__}: {exc}")


check("add", lambda: eq(calc.add(2, 3), 5))
check("subtract", lambda: eq(calc.subtract(5, 3), 2))
check("divide", lambda: eq(calc.divide(6, 3), 2))
check("divide_float", lambda: eq(calc.divide(7, 2), 3.5))
check("divide_by_zero", lambda: raises(ValueError, lambda: calc.divide(1, 0)))

print(f"\n{len(FAILURES)} failure(s)" + (": " + ", ".join(FAILURES) if FAILURES else ""))
sys.exit(1 if FAILURES else 0)
