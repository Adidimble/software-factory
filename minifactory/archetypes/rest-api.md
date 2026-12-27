```json
{
  "name": "rest-api",
  "summary": "An HTTP service exposing resources over JSON.",
  "triggers": ["api", "rest", "endpoint", "http", "service", "backend", "server"],
  "stack_default": "python",
  "interface_default": "http"
}
```

## What a REST API means when nobody says

- JSON in, JSON out.
- Correct status codes: 200/201 on success, 400 on bad input, 404 on missing,
  422 on validation failure, 500 only for genuine faults.
- Input validated at the boundary, never trusted.
- Routes testable in-process, without binding a real port.

## Standard acceptance criteria

- WHEN a valid request is made to each endpoint, THEN the documented status and
  response shape shall be returned.
- WHEN a request body fails validation, THEN the response shall be 4xx and name
  the offending field.
- WHEN a resource does not exist, THEN the response shall be 404, not 200 with
  an empty body and not 500.

## Things to flag as assumptions when unstated

- **Persistence**: in-memory store, not a database - a database is a deployment
  dependency nobody asked for.
- **Authentication**: none. This is a large assumption; state it loudly.
- No pagination, rate limiting, CORS policy, or API versioning.
- No deployment, container, or CI configuration.

## Risks a reviewer should look for

- 200 returned for an error case.
- Unvalidated input reaching the store.
- Tests that mock the framework instead of exercising the route.
- Secrets or connection strings written into the repository.
