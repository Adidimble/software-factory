```json
{
  "name": "library",
  "summary": "Generic fallback: an importable module with a public surface.",
  "triggers": [],
  "stack_default": "python",
  "interface_default": "library"
}
```

## The fallback archetype

Used when no specific archetype matches. It carries only the assumptions that
hold for almost any piece of software, so it should feel thin - if it feels
like it is forcing a shape onto the request, the right move is to write a new
archetype file rather than to stretch this one.

## Defaults

- A small public surface: the few functions or classes the request names, and
  nothing else exported.
- Errors raised, not returned as sentinel values or printed.
- Pure functions where the request does not call for state.
- No I/O, no network, no global configuration unless asked for.

## Standard acceptance criteria

- WHEN each named capability is exercised with ordinary input, THEN it shall
  produce the stated result.
- WHEN it is given invalid input, THEN it shall raise a clear error rather than
  returning something wrong.
- WHEN the public surface is imported, THEN it shall import without side
  effects.

## Things to flag as assumptions when unstated

- Synchronous, single-threaded.
- No persistence, no caching, no logging configuration.
- No packaging or publishing.

## Risks a reviewer should look for

- Public surface wider than the request justifies.
- Side effects at import time.
- Errors swallowed and replaced with `None`.
