# Markdown Evaluation And Read-only Delegation Persistence Plan

## Goal

Re-evaluate Markdown-capable coding models without weakening the production JSON
contract, and make successful or failed read-only MCP delegations queryable through the
durable task-status tools.

## Scope And Approach

1. Add an explicit `json` or `markdown` benchmark response mode. JSON remains the
   default. Markdown mode removes the response schema from the request, wraps returned
   text as an evaluation answer, and applies the same deterministic evidence and
   forbidden-term scoring.
2. Persist read-only MCP delegation before execution, record its attempt telemetry and
   result, and transition it to `completed` or `failed`.
3. Reject duplicate persisted task IDs instead of silently overwriting history.
4. Re-run `ornith:35b` and `qwen3.6:35b` in Markdown mode with the existing five cases
   and compare them against the previously measured JSON-mode baseline.

## Tasks

1. Add failing tests for Markdown payloads, scoring, CLI/report metadata, and failure
   isolation.
2. Add failing MCP tests proving delegated tasks and attempts are durable and failures
   become `failed` rather than `unknown`.
3. Implement both bounded changes.
4. Run focused and repository-wide deterministic checks.
5. Execute research-server smoke and full Markdown evaluation.
6. Query an actual MCP-delegated task with both status tools.

## Acceptance Criteria

- JSON remains the default benchmark response mode.
- Markdown mode is explicit in CLI arguments and output reports.
- Markdown answers use the same evidence and forbidden-term scoring.
- A successful read-only delegation is queryable as `completed` with an attempt row.
- A failed read-only delegation is queryable as `failed` with failure details.
- Duplicate task IDs are rejected without overwriting the original task.
- Focused tests, full pytest, Ruff, mypy, and `git diff --check` pass.
- Both requested models receive smoke attempts and qualifying models receive full runs.

## Validation Commands

```powershell
python -m pytest tests/unit/test_model_eval.py tests/unit/test_mcp_tools.py -q -p no:cacheprovider
ruff check .
mypy
python -m ai_team.model_eval --help
```

## Risks, Stop Conditions, And Rollback

- Markdown acceptance applies only to the benchmark; production agent schemas remain
  strict JSON.
- Runs remain sequential. Stop after repeated timeouts or endpoint instability.
- No routing change is made automatically.
- Database writes are additive task and attempt rows; no schema migration is needed.
- Rollback removes the response-mode branch and the read-only lifecycle calls. Existing
  historical task rows remain valid.

## Execution Results

### Markdown model evaluation

Executed against the runtime-configured research endpoint with reasoning disabled,
`temperature: 0`, and `max_tokens: 512`.

| Model | Success | Quality | Median latency | Tokens |
|---|---:|---:|---:|---:|
| `qwen3.6:35b` | 10/10 | 1.000 | 3.75 s | 2,896 |
| `ornith:35b` | 10/10 | 0.952 | 4.12 s | 3,440 |

Both models had zero forbidden-term hits. Ornith's only score loss was a lexical scoring
miss: it correctly said the state "remains" unchanged but did not use one of the
configured evidence phrases. The Markdown result is stored at
`.ai-team/reports/model-eval/2026-07-13-markdown-full.json`.

### Read-only MCP persistence

Root cause: `delegate_local_readonly` returned an agent outcome without ever creating a
task, recording an attempt, or transitioning durable state. Status tools correctly read
SQLite and therefore had no row to return.

The fixed lifecycle is `create -> running -> attempt -> completed/failed`. A fresh stdio
JSON-RPC process verified task `MCP-PERSIST-SMOKE-001` as `completed`; its attempt records
model `qwen3-coder:30b`, token usage, duration, and result. `get_validation_report`
returns `ok: true`, an empty result list, and `validation_ok: false`, because read-only
review has no validator run and missing validation must not be reported as passed.

The pre-existing Codex MCP process had loaded the old module before the patch. It was
stopped, and the in-turn connector remained closed; the next MCP connection will load
the fixed implementation.

### Deterministic validation

- Focused tests: 27 passed.
- Full suite: 204 passed.
- Ruff passed for the repository.
- mypy strict passed for 43 source files.
- `git diff --check` passed.
