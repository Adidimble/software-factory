```json
{
  "name": "todo-app",
  "summary": "Create, list, complete and remove items in a task list.",
  "triggers": ["todo", "task list", "to-do", "tasks", "checklist", "reminder"],
  "stack_default": "python",
  "interface_default": "library+cli"
}
```

## What a todo app means when nobody says

The four operations everyone means: add, list, complete, remove. Each item has
text and a done flag, and a stable identifier that does not change when another
item is removed.

## Standard acceptance criteria

- WHEN an item is added, THEN it shall appear in the list, not done.
- WHEN an item is completed, THEN its done state shall change and it shall
  remain in the list.
- WHEN an item is removed, THEN it shall not appear and the identifiers of other
  items shall be unchanged.
- WHEN an operation names an identifier that does not exist, THEN it shall raise
  a clear error rather than failing silently.

## Things to flag as assumptions when unstated

- **Persistence**: in-memory only. "My todos disappeared" is the most common
  complaint about an unspecified todo app, so this assumption is load-bearing -
  state it first.
- No due dates, priorities, tags, recurrence, or search.
- Single user, no accounts.
- Identifiers are opaque; list order is insertion order.

## Risks a reviewer should look for

- List index used as the identifier, so removing item 1 renumbers item 2.
- Completing an item deleting it.
- Mutable default arguments shared across instances.
