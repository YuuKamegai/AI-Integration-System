# Local Coding Model Evaluation Plan

## Goal

Select the best research-server Ollama model for low-risk coding-team work using
reproducible repository-shaped cases rather than vendor benchmark claims.

## Scope

- Candidates: `qwen3-coder:30b`, `ornith:35b`, `qwen3.6:35b`, and
  `qwen3-coder-next:q4_K_M`.
- Endpoint: supplied at runtime; never replace `config/models.yaml` during evaluation.
- Workloads: repository scouting, review, debugging, test design, and bounded patch design.
- Output: machine-readable JSON containing per-run telemetry, deterministic scores,
  failures, and aggregate rankings.

Non-goals are autonomous file modification, changing production routing during the
benchmark, evaluating secrets or production configuration, and treating model-authored
self-scores as evidence.

## Approach

1. Define versioned YAML cases with exact expected facts and forbidden claims.
2. Call the existing OpenAI-compatible Ollama endpoint with strict JSON Schema output.
3. Score only deterministic properties: schema validity, required fact coverage,
   forbidden-claim avoidance, case-specific answer keys, latency, and token usage.
4. Run a smoke stage for every model. Continue to the full suite only when the model
   returns valid structured output within the timeout.
5. Rank primarily by deterministic quality, then reliability, then latency. Keep raw
   model text in the report for supervisor review.

## Tasks

1. Add focused failing tests for case loading, scoring, aggregation, and failure capture.
2. Implement a `python -m ai_team.model_eval` benchmark runner.
3. Add repository-shaped evaluation cases without secrets or mutable operations.
4. Run unit checks, lint, and strict type checking.
5. Execute smoke and full evaluations against the research server.
6. Review raw outputs and recommend model routing; do not change routing automatically.

## Dependencies

- Research Ollama endpoint reachable at `http://<research-server-host>:11434`.
- Candidate tags remain available for the duration of the run.
- Shared-server capacity permits sequential evaluation.

## Acceptance Criteria

- Cases and expected evidence are version controlled.
- The runner accepts endpoint, model list, case file, repeats, timeout, and output path.
- One failed model/case is recorded and does not abort other models.
- Reports include configuration, timestamps, per-run status, latency, usage, score,
  aggregate success rate, and aggregate deterministic score.
- Unit tests, Ruff, and mypy pass.
- At least one smoke run is attempted for every candidate; full runs use only models
  that pass the smoke gate.
- The final recommendation cites measured evidence and preserves the current routing
  until the user approves a separate configuration change.

## Validation Commands

```powershell
$env:UV_CACHE_DIR = "$PWD\.ai-team\uv-cache"
uv run pytest tests/unit/test_model_eval.py -q -p no:cacheprovider
uv run ruff check src/ai_team/model_eval.py tests/unit/test_model_eval.py
uv run mypy
python -m ai_team.model_eval --help
```

## Risks And Escalation

- Stop a model after a timeout or structured-output failure in the smoke stage.
- Run sequentially by default to avoid harming other research-server users.
- Stop the complete benchmark if the endpoint becomes unstable or repeated connection
  failures affect two consecutive models.
- Do not read `.env*`, credentials, private datasets, or production configuration.
- Do not change model routing based only on model self-report or public benchmarks.

## Rollback

The benchmark is additive and does not alter routing. Rollback consists of removing the
new runner, tests, cases, plan, and generated untracked report. No database or service
migration is involved.

## Execution Results

Executed against the runtime-configured research endpoint on 2026-07-13. Reports are stored under
`.ai-team/reports/model-eval/` and are intentionally not routing inputs.

### Smoke gate

- `qwen3-coder:30b`: 2/2 structured responses; quality 0.857.
- `qwen3-coder-next:q4_K_M`: 2/2 structured responses after disabling reasoning;
  quality 0.857.
- `ornith:35b`: 0/2; returned useful Markdown but ignored the required JSON shape.
- `qwen3.6:35b`: 0/2; returned useful Markdown but ignored the required JSON shape.

The first smoke attempt also established that thinking-capable models can spend the
entire output allowance before producing content. The controlled run therefore used
`reasoning_effort: none`, `temperature: 0`, and `max_tokens: 512`.

### Full gate

The two smoke-qualified models ran five cases twice:

| Model | Success | Quality | Median latency |
|---|---:|---:|---:|
| `qwen3-coder:30b` | 10/10 | 0.833 | 2.68 s |
| `qwen3-coder-next:q4_K_M` | 8/10 | 0.786 | 6.22 s |

No forbidden term was emitted. Both Coder-Next failures occurred on the state-transition
case: the response exceeded the bounded output and produced truncated JSON. Its answer
also incorrectly described the explicitly permitted `running -> validating` transition
as invalid. The measured recommendation is therefore to retain `qwen3-coder:30b` as
`local_default`. No routing change was made.

### Deterministic validation

- `199 passed` with pytest.
- Ruff passed for the complete repository.
- mypy strict passed for 43 source files.
