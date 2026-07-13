# qwen3.6 Primary Local Routing Plan

## Goal

Make `qwen3.6:35b` the first local model attempted for every local worker role while
retaining `qwen3-coder:30b` as a bounded fallback for failures that can reasonably be
resolved by changing models. Connect both models to the research Ollama server through
an ignored local environment file without mutating the persistent PowerShell environment.

## Scope

- Configure the research Ollama endpoint and ordered primary/fallback model routes.
- Add a structured-output fallback gateway with per-model attempt telemetry.
- Persist fallback attempts and the actually successful model for MCP read-only tasks.
- Resolve `OLLAMA_BASE_URL` from the ignored `.env` file and document CLI usage.
- Verify unit behavior and one real read-only MCP task against the research server.

## Non-goals

- Changing cloud high-risk routing.
- Making a permanent user-level environment-variable change.
- Falling back on policy, security, authentication, or other non-model failures.
- Replacing structured worker schemas with free-form Markdown.

## Approach

1. Add `local_fallback` and an ordered fallback mapping to `config/models.yaml`; keep
   local roles routed to `local_default`, whose concrete model becomes `qwen3.6:35b`.
2. Add a gateway wrapper that attempts configured models in order. It retries the next
   model only for connection, timeout, model-not-found, invalid-JSON, schema-violation,
   empty-response, context-overflow, and model-server internal errors.
3. Capture model, success/failure, failure type, token usage, latency, and request attempt
   count for each model. Preserve the final successful model in the normal agent result.
4. Teach MCP persistence to write one attempt row per model attempt when this telemetry is
   available, while retaining compatibility with injected test gateways.
5. Override the loopback-safe tracked model endpoint from runtime `OLLAMA_BASE_URL`.

## Tasks

1. Write focused failing tests for config order, fallback behavior, and attempt telemetry.
2. Implement the fallback gateway and MCP persistence integration.
3. Update model/MCP configuration and operating documentation.
4. Run focused tests, full tests, lint, typecheck, diff checks, and real-server E2E.
5. Update `task.md` with measured evidence and residual risk.

## Acceptance Criteria

- `qwen3.6:35b` is the concrete `local_default` model, while its research-server
  endpoint is supplied only through ignored local environment configuration.
- All local roles still route through `local_default`; high-risk routes remain cloud-based.
- Eligible primary failures invoke `qwen3-coder:30b`, while non-eligible errors do not.
- Telemetry distinguishes the selected primary, each attempted model, the final model, and
  fallback reason.
- MCP launchers inherit runtime settings loaded from `.env` without changing the user's
  global environment or tracking the concrete host.
- A real read-only task records `qwen3.6:35b` as the model when the primary succeeds.

## Validation

```powershell
uv run ai-team task validate .ai-team/task-contracts/MODEL-FALLBACK-001.yaml
uv run ai-team task validate .ai-team/task-contracts/MODEL-ROUTING-001.yaml
uv run pytest tests/unit/test_gateway_fallback.py tests/unit/test_mcp_tools.py tests/unit/test_gateway_config.py -q -p no:cacheprovider
uv run pytest -q -p no:cacheprovider
uv run ruff check src tests
uv run mypy src
git diff --check
```

## Risks, Stop Conditions, And Rollback

- Stop real-server validation after two consecutive network/model failures and report the
  server state rather than broadening network configuration.
- Do not expose or read `.env*` or credentials.
- If fallback changes existing gateway semantics outside the agreed failure classes, revert
  the wrapper integration and retain only the configuration change.
- Rollback is restoring the prior `local_default` entry and removing the fallback mapping;
  no database migration or destructive state change is required.

## Outcome

- `local_default` now resolves to `qwen3.6:35b` and `local_fallback` to
  `qwen3-coder:30b`, both on the research-server endpoint.
- The ordered gateway preserves the existing meaning of `attempts` (HTTP attempts for the
  responding model) and exposes model-crossing attempts separately for persistence.
- Focused tests passed (36), the pre-existing Ollama integration suite passed (14), and the
  full repository suite passed (218), together with Ruff, strict mypy, and diff checks.
- A fresh stdio MCP process completed `QWEN36-PRIMARY-E2E-001` with
  `selected_model=qwen3.6:35b`, `model=qwen3.6:35b`, and no fallback. SQLite recorded one
  successful attempt with 3,358 tokens and 35.85 seconds duration.
- The E2E repository-scout answer contained speculative symbols even though its paths were
  real. This does not affect routing verification, but reinforces that deterministic
  validators and supervisor review remain required for accepting model-authored content.
