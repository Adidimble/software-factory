```json
{
  "name": "cli-tool",
  "summary": "A command-line program that takes arguments and does a job.",
  "triggers": ["cli", "command line", "terminal", "command-line", "script", "tool"],
  "stack_default": "python",
  "interface_default": "cli"
}
```

## What a CLI tool means when nobody says

- A single entry point invoked by name with arguments.
- `--help` that actually describes what it does.
- Exit code 0 on success, non-zero on failure. This is the contract other
  programs rely on, and it is the thing most often forgotten.
- Errors on stderr, results on stdout, so output can be piped.

## Standard acceptance criteria

- WHEN invoked with `--help`, THEN usage shall be printed and the exit code
  shall be 0.
- WHEN invoked with valid arguments, THEN the result shall go to stdout and the
  exit code shall be 0.
- WHEN invoked with missing or invalid arguments, THEN a message naming the
  problem shall go to stderr and the exit code shall be non-zero.
- WHEN a file argument does not exist, THEN the error shall name the path.

## Conventions

- Use the language's standard argument parser; do not hand-roll `sys.argv`.
- Keep the logic in an importable function and the entry point thin, so the
  behaviour is testable without spawning a process.

## Things to flag as assumptions when unstated

- No config file, no environment variables, no subcommands.
- No colour output, no progress bars, no interactive prompts - a tool that
  prompts cannot be scripted.
- Reads named files rather than stdin, unless streaming was implied.

## Risks a reviewer should look for

- Exit code 0 on failure - the single most common CLI defect.
- Diagnostics printed to stdout, corrupting piped output.
- `print()` inside the logic function, making it untestable.
