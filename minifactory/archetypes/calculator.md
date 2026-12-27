```json
{
  "name": "calculator",
  "summary": "Evaluates arithmetic on numbers and returns a result.",
  "triggers": ["calculator", "calc", "arithmetic", "compute", "math"],
  "stack_default": "python",
  "interface_default": "library+cli"
}
```

## What "a calculator" means when nobody says

A calculator is one of the most over-assumed artefacts in software. Almost
nobody who asks for one states what they mean, and almost everybody means the
same core. That core is:

- the four operations: add, subtract, multiply, divide
- on real numbers, not just integers
- with division by zero as a loud, named error rather than a crash
- callable from a program, and runnable from a terminal

Everything beyond that is a choice, and a choice is an assumption that must be
written down.

## Standard acceptance criteria

Adapt the wording; keep the substance.

- WHEN two numbers are added, THEN the result shall be their sum.
- WHEN two numbers are subtracted / multiplied, THEN likewise.
- WHEN the divisor is zero, THEN the operation shall raise a named error, not
  return infinity, NaN, or None.
- WHEN operands are not whole numbers, THEN the result shall keep the fractional
  part (`7 / 2` is `3.5`, never `3`).
- WHEN a non-numeric operand is supplied, THEN the operation shall raise a
  clear type error rather than producing a string concatenation or a silent
  coercion.

## Conventions

- Pure functions over a stateful object, unless history or memory is requested.
  State invites bugs that have nothing to do with arithmetic.
- Raise the language's standard error types; do not invent an exception
  hierarchy for four functions.
- Floating point is the default numeric model. If the request mentions money,
  currency, invoices, or accounting, that default is wrong - use exact decimal
  arithmetic and say so as an assumption.

## Things to flag as assumptions when unstated

Each of these is a real fork. If the request is silent, pick the first option,
and record it as an assumption with this reasoning:

- **Interface**: library + CLI (not a GUI, not a web app) - no interface was named.
- **Expression parsing**: individual operations only, not a string expression
  parser like `"2 + 3 * 4"` - that is a parser project, an order of magnitude
  larger, and nobody asking for "a calculator" expects to wait for it.
- **History / memory / undo**: absent - not mentioned.
- **Persistence**: none; nothing is written to disk.
- **Precision**: IEEE double, no rounding policy.
- **Scientific functions** (power, root, trig, log): absent.
- **Operator precedence and parentheses**: not applicable without a parser.

## Risks a reviewer should look for

- Integer division (`//`) used where true division was meant - passes `6 / 3`
  and silently fails `7 / 2`.
- `ZeroDivisionError` left to propagate when the spec asked for a named error.
- A string operand producing `"2" + "3" == "23"` instead of an error.
- Float equality asserted exactly in tests (`0.1 + 0.2 == 0.3` is false).
