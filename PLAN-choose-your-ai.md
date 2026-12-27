# Change plan: let people choose their AI

**Goal.** Anyone can use the factory with the AI they already have, not only Claude.

## What changes for the person using it

1. **New work** gets a "Which AI does the work?" section. It lists every AI, says which are ready on this
   computer, and gives the install, sign-in or key step for the others.
2. Two models can be picked: a **lead model** (reads the request, writes the spec, decides) and a **worker model**
   (writes code, reviews). Both have a sensible default, and any model name can be typed.
3. **Test it** makes one tiny call to each model, so a wrong name or sign-in shows up before a run starts.
4. A stopped run can **continue with a different AI**, for example when one hits its usage limit.
5. The command line has the same choices: `--ai`, `--model`, `--fast-model`, and `minifactory ais` to list them.

## Which AIs

| Kind | Choices | Who pays |
|---|---|---|
| Apps you sign in to | Claude Code, OpenAI Codex, Gemini CLI, GitHub Copilot | your existing plan |
| API key | Anthropic, OpenAI, Google Gemini, OpenRouter (hundreds of models) | per use |
| Your own | Ollama on this computer, or any OpenAI-compatible address (LM Studio, Groq, a company gateway) | you |

## Gaps in the idea, and how each is closed

| Gap | Answer |
|---|---|
| Each AI has its own way of using tools | None of them use tools. Every AI returns the next actions as JSON; the factory checks it, sends mistakes back, and carries the actions out itself |
| These apps can run commands and read files on their own | Their tools are switched off, they start in an empty folder, and an answer in which one used a tool anyway is thrown away |
| Several AIs never say what they cost, so a dollar limit would do nothing | Those runs get a limit on the number of AI calls instead, and the page says so |
| API keys could leak | A pasted key stays in memory until the factory closes. It is never written to a file, shown again, or visible to the project's tests |
| A key lying around could change who pays | A key is only used when its AI is chosen by name |
| Copilot quietly uses whichever GitHub account is active | It is given the token of the run's own account, and `accounts.json` applies |
| Commits and pull requests would still credit Claude | They name the AI that did the work |
| Resume and fix rounds could switch AI by accident | The choice is saved with the run |

## Order of work

1. Engine: list of AIs, adapters, JSON checking, call limit, credit line
2. Command line
3. Page: picker, setup help, key entry, test button, change AI on continue
4. Tests with stand-ins for every AI; a real test with the ones available here
5. Docs
