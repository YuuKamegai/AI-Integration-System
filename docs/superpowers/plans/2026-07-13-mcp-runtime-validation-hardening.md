# MCP Runtime and Read-only Validation Hardening Plan

## Goal

Make `ai_team_local` resolve its Ollama runtime configuration independently of the
client's current working directory, distinguish missing validation from failed
validation, and expose the model that actually completed a delegated task.

## Scope

- Anchor MCP `.env` loading to the repository that owns `config_dir`.
- Persist deterministic read-only postconditions as validation evidence.
- Add a backward-compatible validation state to `get_validation_report`.
- Add actual-model and fallback metadata to `get_task_status` without a DB migration.
- Keep all MCP diagnostics on stderr so stdout remains valid JSON-RPC only.
- Update operating documentation and verify from both repository and foreign CWDs.

## Non-goals

- Changing model names or fallback order in `config/models.yaml`.
- Installing or removing Ollama models.
- Changing global MCP registrations or exposing the configured endpoint.
- Counting local output as accepted cloud-token savings without supervisor acceptance.
- Adding a database migration or changing existing persisted task rows.

## Design

### Runtime settings

Add `load_runtime_settings(config_dir)` in `ai_team.settings`. It resolves
`config_dir.parent / ".env"` to an absolute path and passes it to Pydantic Settings.
Environment variables retain their normal precedence over `.env`. `McpToolService`
uses this loader; CLI commands that intentionally use their current directory keep
the existing `Settings()` behavior.

### Read-only validation

After an agent returns, record one `ValidationResult` named
`read_only_postconditions`. It passes only when the existing agent outcome is
`trustworthy` and has no hallucinated file references. A failed postcondition does
not get silently converted into success; it is visible through the validation API.

### Validation API

Keep `validation_ok: bool` for existing clients. Add:

- `validation_state="not_run"` when no rows exist;
- `validation_state="passed"` when all rows passed;
- `validation_state="failed"` when any row failed.

This removes the semantic ambiguity that previously made an empty read-only result
look like a failed validator run.

### Task status observability

Build status metadata from existing attempt rows:

- `actual_model`: the last successful attempt model;
- `fallback_reason`: the first failed attempt's failure type;
- `attempt_count`: number of persisted attempts.

Do not expose raw prompts, model output, endpoint values, or secrets.

### Stdio purity

Configure structlog with a stderr logger factory before starting the MCP stdio loop.
This preserves diagnostic logging without allowing model-call audit events to corrupt
newline-delimited or Content-Length-framed JSON-RPC responses.

## Task Contracts

1. `MCP-RUNTIME-REVIEW-001`: read-only design and test-surface review.
2. `MCP-RUNTIME-IMPL-001`: supervisor-owned endpoint resolution implementation.
3. `MCP-VALIDATION-IMPL-001`: validation-state and status observability implementation.

Networking/configuration decisions remain with the supervising Codex model. The
local worker is used for bounded read-only review, not authority over the endpoint.

## Acceptance Criteria

- Building `McpToolService` from `Use-LLLM` CWD resolves the same non-secret runtime
  base URL as building it from `AI-Integration-System` CWD.
- A trusted read-only task stores a passing `read_only_postconditions` row.
- An untrusted read-only task stores a failing row.
- Empty validation rows return `validation_state="not_run"` and
  `validation_ok=false`.
- Completed fallback tasks report selected and actual models separately, with the
  fallback reason and attempt count.
- Existing MCP response fields remain available.
- Model-call diagnostics never appear on MCP stdout.
- Full pytest, Ruff, mypy, diff check, foreign-CWD reproduction, and live MCP smoke
  checks pass.

## Validation Commands

```powershell
uv run pytest -q -p no:cacheprovider
uv run ruff check src tests
uv run mypy src
git diff --check
```

## Risks and Stop Conditions

- Stop if runtime resolution requires committing the concrete endpoint.
- Stop if backward compatibility requires removing existing response fields.
- Escalate rather than migrate the DB schema for this repair.
- Do not accept local-agent self-report without deterministic test and DB evidence.

## Rollback

Revert the settings loader call, synthetic validation row, and response-only status
metadata. No persisted schema change is involved; old task data remains readable.

## Implementation Evidence

- Unit and repository suite: 225 tests passed.
- Ruff and strict mypy passed.
- Foreign-CWD construction selected the repository-owned non-loopback endpoint.
- Fresh Use-LLLM-CWD stdio task `MCP-RUNTIME-E2E-002` used `qwen3.6:35b`
  directly, reported no fallback, and persisted a passing
  `read_only_postconditions` validation.
- MCP stdout remained valid JSON-RPC while runtime diagnostics were sent to stderr.
