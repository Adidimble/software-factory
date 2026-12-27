```json
{
  "name": "node",
  "summary": "Node.js with the built-in test runner, no dependencies.",
  "triggers": ["node", "javascript", "typescript", "js", "ts", "npm", "express", "react"],
  "test_cmd": "node --test tests/",
  "acceptance_dir": "tests/acceptance",
  "acceptance_file": "tests/acceptance/acceptance.test.js",
  "source_dir": "src",
  "detect_files": ["package.json", "*.js", "*.ts"],
  "gitignore": ["node_modules/", "dist/", "*.log"]
}
```

## Layout to scaffold

```
<project>/
  package.json                 { "type": "module" }
  src/index.js                 public surface, imported by tests
  tests/acceptance/acceptance.test.js
  README.md
  .gitignore
```

## How tests import the code

ES modules, because `package.json` declares `"type": "module"`:

```javascript
import { describe, it } from "node:test";
import assert from "node:assert/strict";
import { add } from "../../src/index.js";
```

Note the explicit `.js` extension - ES module resolution requires it.

## Conventions

- Node 18+ and `node:test`, so there is no dependency to install and no test
  framework to choose.
- `assert.throws(fn, ErrorType)` for error cases.
- `assert.ok(Math.abs(a - b) < 1e-9)` for floats, not `assert.equal`.
- Named exports over a default export, so tests can import one function.
