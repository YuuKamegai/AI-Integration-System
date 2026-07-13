# task.md — Implementation Progress Tracker

Single source of truth for project status. Update the checkboxes and "Status" as
work progresses. Each slice maps to a section of
[`ai_coding_team_implementation_plan.md`](./ai_coding_team_implementation_plan.md).

**Legend:** `[ ]` not started · `[~]` in progress · `[x]` done (acceptance criteria
verified by machine checks, not self-report).

**Current focus:** Cross-cutting hardening. (Slices 0–12 complete.)

> **Env note:** `uv` (`C:\Users\yuu18\.local\bin`) and **Ollama 0.30.11**
> (`C:\Users\yuu18\AppData\Local\Programs\Ollama`) are installed; both are on the
> persistent User PATH. Python is provided by uv. `ai-team doctor`
> reports all-green (python/git/ollama). `qwen3-coder:30b` is pulled for local
> code-generation delegation.

---

## Phase A — Safe MVP (read-only, no target-repo changes)

### Slice 0 — Foundation  · Status: DONE ✅
- [x] Init Python project with `uv`; add Pydantic, Typer, httpx, structlog, pytest
- [x] Create `src/ai_team` package + CLI entry point
- [x] `TaskContract` Pydantic model (path-traversal/conflict guards, content_hash, escalation)
- [x] `AgentResult` Pydantic model
- [x] `ValidationResult` Pydantic model
- [x] `.env` + YAML config loading (`settings.py`, secrets via `SecretStr`)
- [x] `ai-team doctor` command (checks Python, Git, Ollama)
- [x] Unit tests (22 passing; ruff + mypy --strict clean)
- **Accept:** ✅ `pytest` passes · ✅ `doctor` shows Python/Git/Ollama status · ✅ invalid
  contract → Pydantic validation error · ✅ no secrets in logs (SecretStr masking)

### Slice 1 — Ollama Gateway  · Status: DONE ✅
- [x] Connect to Ollama OpenAI-compatible endpoint (model + base_url from config)
- [x] Separate system/user prompts; JSON Schema from Pydantic model
- [x] Validate response JSON with Pydantic; JSON-repair fallback (code-fence + brace span)
- [x] Timeout + exponential backoff; store response time & token usage
- [x] Failure classification (connection/timeout/model_not_found/invalid_json/
      schema_violation/empty_response/context_overflow/internal_error)
- [x] Integration test with mock Ollama (`httpx.MockTransport`, 14 cases)
- **Accept:** ✅ valid response → Pydantic object · ✅ bounded retries on timeout
  (asserted call count) · ✅ schema mismatch raises `GatewayError`, never success ·
  ✅ raw output to audit log (incl. on failure) · ✅ API key used for request but
  never written to audit log
- **Code:** `src/ai_team/agents/gateway.py` (`OllamaGateway`, `ModelConfig`,
  `GatewayResponse`, `FailureType`, `GatewayError`, `TokenUsage`). 39 tests pass;
  ruff + mypy --strict clean.
- **Note:** end-to-end against a real model uses `qwen3-coder:30b`.

### Slice 2 — Task Contract  · Status: DONE ✅
- [x] Finalize Task Contract schema (Slice 0); YAML loader (`contract_loader.load_contract`)
- [x] Path policy: relative-only, reject `..` traversal (Slice 0, enforced on load)
- [x] Detect allowed/forbidden file conflicts (Slice 0, enforced on load)
- [x] Shell command allowlist check (`PolicyEngine.check_commands`: argv[0] vs
      `execution.allowed_commands`; rejects shell metacharacters `| & ; > < $( ...`)
- [x] Risk classifier → escalation rules (`PolicyEngine.classify_risk`: unions built-in
      `HIGH_RISK_CATEGORIES` with policy `risk.auto_escalate`; reasons recorded)
- [x] `ai-team task init` / `task validate` CLI; contract hash; change history
      (`ContractHistory` JSONL, records only on hash change)
- [x] Invalid-contract test cases (bad path, bad command, high-risk surfacing)
- **Accept:** ✅ rejects bad paths (ValidationError on load) / bad commands (allowlist) ·
  ✅ auto-detects high-risk (escalation surfaced in report + CLI) · ✅ stable sha256 hash ·
  ✅ tracks contract changes (append-only on hash change)
- **Code:** `domain/contract_loader.py`, `domain/contract_history.py`,
  `orchestrator/policy.py` (`PolicyEngine`, `RiskAssessment`, `ContractValidationReport`),
  `cli.py` (`task init|validate`). `config/policies.yaml` gained
  `execution.allowed_commands`. 64 tests pass; ruff + mypy --strict clean.

### Slice 3 — Read-only Agents  · Status: DONE ✅
- [x] Common agent interface; role prompts as Markdown in `config/roles/`
- [x] `repository-scout` (file list from git/fs, NOT LLM); chunk large files
- [x] `log-analyst` (test-log summary, error classification)
- [x] `reviewer` (first-pass diff review)
- [x] Structured JSON results; per-agent max input size; eval data saved
- **MVP scope:** `repository_scout`, `summarize_test_failure`, `review_diff`
- **Accept:** ✅ agents don't write files · ✅ candidate files exist · ✅ detect nonexistent
  files in output · ✅ return summaries not full logs · ✅ record result variance
- **Code:** `agents/base.py` (`ReadOnlyAgent` pipeline), `agents/read_only.py`
  (`repository_scout`, `summarize_test_failure`, `review_diff`), `agents/roles.py`
  (Markdown role-prompt loader), `agents/schemas.py`, `agents/file_lister.py`
  (deterministic), `agents/eval.py` (result-variance recording),
  `agents/settings.py` + `config/agents.yaml`. 102 tests pass; ruff + mypy --strict clean.

> **Checkpoint:** After Slice 3, deploy on a real project and evaluate local-model
> accuracy, speed, context limits, summary quality. Improve role prompts / input
> selection / chunking / schema / model / timeout / retry before proceeding.

---

## Phase B — Limited Implementation

### Slice 4 — Git Worktree Manager  · Status: DONE ✅
- [x] Git CLI wrapper (`shell=False` argv); verify target is a git repo; verify base branch clean
- [x] `ai/TASK-ID` branch naming; create `.worktrees/TASK-ID`; record base commit
- [x] Post-run diff (incl. untracked); split success/failure cleanup; orphan cleanup
- **Accept:** ✅ main dir untouched · ✅ reject duplicate Task ID · ✅ base commit recorded ·
  ✅ detect out-of-worktree writes · ✅ manual recovery after crash
- **Code:** `src/ai_team/git/worktree.py` (`WorktreeManager`, `WorktreeInfo`,
  `WorktreeStatus`, `WorktreeError`), `cli.py` (`worktree create`, `worktree status`,
  `worktree list`, `worktree cleanup`, `worktree cleanup-orphans`) +
  `tests/integration/test_worktree.py`. 115 tests pass; ruff + mypy --strict clean.

### Slice 5 — Command Runner  · Status: DONE ✅
- [x] `shell=False` runner; command allowlist; cwd restricted to worktree
- [x] Filtered env; timeout + process-tree kill; max output size
- [x] Output to file, summary to LLM; record exit code & duration
- **Accept:** ✅ no non-allowlisted commands · ✅ no cwd outside worktree · ✅ reliable
  timeout stop · ✅ stdout/stderr separated · ✅ `.env` never passed to LLM env
- **Code:** `src/ai_team/execution/command_runner.py` (`CommandRunner`,
  `CommandRunResult`, `CommandRunnerError`) + `tests/unit/test_command_runner.py`.
  122 tests pass; ruff + mypy --strict clean.

### Slice 6 — Validation Pipeline  · Status: DONE ✅
- [x] Validator interface; ordered: boundary → changed-files → diff-size →
      forbidden-pattern → format → lint → typecheck → unit → integration → security
      → local reviewer → cloud review (if required)
- [x] Result aggregation + severity; retryable classification
- **Accept:** ✅ any required validator fail ≠ success · ✅ results persisted · ✅ "tests not
  run" ≠ "tests passed" · ✅ measured result beats agent claim
- **Code:** `src/ai_team/validation/pipeline.py` (`ValidationPipeline`,
  `ValidationReport`) + `tests/unit/test_validation_pipeline.py`. 131 tests pass;
  ruff + mypy --strict clean.

### Slice 7 — Local Implementer  · Status: DONE ✅
- [x] Implementer role prompt; context limited to contract + related files
- [x] Output = unified diff; diff parser; allowed-files & size checks
- [x] `git apply --check` → apply to worktree → run validation pipeline → AgentResult
- [x] Retry loop with prior-failure feedback; bounded to at most two retries
- **Accept:** ✅ can't change forbidden files · ✅ unappliable diff → fail · ✅ no validation
  pass → not done · ✅ detect deleted tests · ✅ max 2 retries
- **Code:** `src/ai_team/implementation/diff.py` (`parse_unified_diff`,
  `enforce_diff_policy`), `src/ai_team/implementation/local.py` (`LocalImplementer`,
  `ImplementerPatch`, `LocalImplementationResult`), `config/roles/implementer.md`,
  and MCP implementation delegation in `src/ai_team/mcp/server.py`. 176 tests pass;
  ruff + mypy --strict clean.

---

## Phase C — Auto-escalation

### Slice 8 — Retry and Escalation  · Status: DONE ✅
- [x] Failure taxonomy; retryable errors; prevent identical retries
- [x] Add prior-failure summary on retry; enforce max attempts
- [x] Cloud escalation payload (compressed); pre-implementation escalation for
      high-risk; human-approval-pending state; persist escalation reason
- **Accept:** ✅ no infinite retry · ✅ escalate on repeated failure · ✅ no full logs to
  cloud · ✅ high-risk not auto-merged · ✅ restore approval-pending state
- **Code:** `src/ai_team/orchestrator/escalation.py` (`EscalationManager`,
  `AttemptRecord`, `RetryDecision`, `EscalationPayload`, `ApprovalState`) +
  `tests/unit/test_escalation.py`. 139 tests pass; ruff + mypy --strict clean.

### Slice 10 — Claude / Codex / MCP Integration  · Status: DONE ✅
- [x] Minimal MCP service (read-only tools first): `delegate_local_readonly`,
      `get_task_status`, `get_validation_report`
- [x] Add implementation tool boundary; auto-reject high-risk; expose tool manifest for
      Claude Code/Codex transport wrappers
- [x] Supervisor prompt
- **Accept:** ✅ call read-only agent through MCP service · ✅ no implementation without
  contract · ✅ status retrievable · ✅ validation fail ≠ success · ✅ E2E tool path
  covered with fake gateway/store tests
- **Code:** `src/ai_team/mcp/server.py` (`McpToolService`, tool manifest),
  `config/roles/supervisor.md` + `tests/unit/test_mcp_tools.py`. 155 tests pass;
  ruff + mypy --strict clean.

---

## Phase D — Long-running Operation

### Slice 9 — Persistent Orchestrator  · Status: DONE ✅
- [x] SQLite schema + SQLAlchemy models (Task, Attempt, ValidationRun)
- [x] Repository pattern; state-transition rules (reject invalid); dependency
      resolution; task queue; restart recovery; locks; checkpoints
- **Accept:** ✅ recover running tasks after restart · ✅ no double-exec · ✅ respect deps ·
  ✅ keep failure history · ✅ DB backup
- **Code:** `src/ai_team/persistence/models.py`, `src/ai_team/persistence/repository.py`
  (`PersistentOrchestratorStore`) + `tests/unit/test_persistence.py`. Added
  `sqlalchemy>=2.0`. 147 tests pass; ruff + mypy --strict clean.

### Slice 11 — Long-running Operation  · Status: DONE ✅
- [x] Worker process; heartbeat; stale-task detection
- [x] Global + task budgets; disk quota; log rotation; graceful shutdown; crash
      recovery; `ai-team stop --force`
- **Accept:** ✅ stop new runs on budget exceed · ✅ restore git after force-stop · ✅ detect
  stale process · ✅ logs don't fill disk · ✅ human can always stop
- **Code:** `src/ai_team/operations/control.py` (`LongRunningController`,
  `OperationLimits`) + `cli.py` (`stop --force`) + `tests/unit/test_operations.py`.
  162 tests pass; ruff + mypy --strict clean.

### Slice 12 — Optimization  · Status: DONE ✅
- [x] Metrics schema; task tagging; per-model success rates; escalation-reason rollup
- [x] Token-savings estimate; human-fix volume; dashboard; routing rules in YAML;
      A/B test; auto-disable low-quality models
- **Accept:** ✅ view per-model success · ✅ track cloud tokens · ✅ evaluate net local
  savings · ✅ auto-stop on failure-rate spike · ✅ routing changes need no code edits
- **Code:** `src/ai_team/telemetry/optimization.py` (`OptimizationReporter`,
  `RoutingOptimizer`, dashboard schemas), `cli.py` (`metrics dashboard`),
  `config/models.yaml` (`optimization` routing knobs) + `tests/unit/test_optimization.py`.
  167 tests pass; ruff + mypy --strict clean.

---

## Cross-cutting (apply throughout)

- [ ] Secret handling: no `.env`/credentials in LLM context or logs; mask logs; no
      plaintext keys in DB
- [ ] File access: no read/write outside repo root; reject path traversal; detect
      symlink escape; exclude hidden/binary files
- [ ] Adversarial tests: prompt injection in repo docs, `.env`-read instructions in
      README, embedded shell commands, symlink escape, context-overflow logs,
      test-deletion masquerading as success, false completion reports
- [x] Local MCP startup hardening: Codex/Claude configs use the venv Python
      module launcher to avoid uv-cache permissions and Windows application-control blocks; covered by
      `tests/unit/test_local_mcp_config.py` and a stdio initialize/tools-list smoke test.

### Model Evaluation — Research Ollama coding models · Status: DONE ✅

- [x] Define staged evaluation plan with deterministic scoring and stop conditions.
- [x] Create bounded Task Contract `MODEL-EVAL-001`.
- [x] Implement versioned cases and `python -m ai_team.model_eval` runner using TDD.
- [x] Pass focused tests, Ruff, and mypy.
- [x] Smoke-test all four candidates on the research server.
- [x] Run the full suite for smoke-qualified models and review raw outputs.
- **Plan:** `docs/superpowers/plans/2026-07-13-local-coding-model-evaluation.md`
- **Result:** Retain `qwen3-coder:30b`: 10/10 success, quality 0.833, median
  2.68 s versus Coder-Next 8/10, quality 0.786, median 6.22 s. Ornith and Qwen3.6
  failed the strict structured-output smoke gate. Full validation: 199 tests, Ruff,
  and mypy all passed. Routing was not changed.

### Markdown Model Evaluation + Read-only MCP Persistence · Status: DONE ✅

- [x] Diagnose persistent `unknown task` after read-only delegation.
- [x] Define separate bounded Task Contracts for evaluation and persistence.
- [x] Add explicit Markdown benchmark response mode without weakening JSON default.
- [x] Persist read-only task lifecycle and attempt telemetry.
- [x] Pass focused and repository-wide validation.
- [x] Re-evaluate `ornith:35b` and `qwen3.6:35b` on the research server.
- [x] Verify real delegated task through status and validation-report tools.
- **Plan:** `docs/superpowers/plans/2026-07-13-markdown-eval-and-readonly-persistence.md`
- **Result:** Markdown full run: Qwen3.6 10/10, quality 1.000, median 3.75 s;
  Ornith 10/10, quality 0.952, median 4.12 s. Read-only delegation now persists
  task, attempt, telemetry, and completed/failed status; fresh stdio verification
  returned the delegated task instead of `unknown task`. Full validation: 204 tests,
  Ruff, mypy, and diff check passed.

### qwen3.6 Primary Local Routing · Status: DONE ✅

- [x] Agree specification: `qwen3.6:35b` primary, bounded `qwen3-coder:30b` fallback.
- [x] Write implementation plan and bounded Task Contracts.
- [x] Add TDD coverage for ordered fallback and attempt telemetry.
- [x] Implement gateway fallback and MCP persistence.
- [x] Configure research-server routing and process-scoped `OLLAMA_HOST`.
- [x] Run deterministic checks and real-server MCP E2E.
- **Plan:** `docs/superpowers/plans/2026-07-13-qwen36-primary-routing.md`
- **Result:** `qwen3.6:35b` completed a fresh stdio MCP task as the selected and
  actual model without fallback (3,358 tokens, 35.85 s). Eligible failures are
  unit-verified to persist the primary failure and `qwen3-coder:30b` success as
  separate attempts. Full validation: 218 tests, Ruff, strict mypy, and diff check.

### Global Local-LLM Delegation Skill - Status: DONE

- [x] Confirm global skill conventions and current `ai_team_local` MCP surface.
- [x] Write a feature-specific implementation plan.
- [x] Create and validate bounded read-only Task Contracts.
- [x] Delegate an independent read-only design review to the local LLM.
- [x] Initialize and implement the global skill.
- [x] Validate skill structure, metadata, safety boundaries, and workflow coverage.
- **Plan:** `docs/superpowers/plans/2026-07-13-global-local-llm-delegation-skill.md`
- **Result:** Installed `delegate-coding-to-local-llms` under the global Codex skills
  directory. The first local review exposed an unsupported `documentation-writer`
  role; `GLOBAL-SKILL-REVIEW-002` then completed with `repository-scout`. A fresh
  Codex forward test confirmed the MCP sequence and led to explicit supported-role
  and generated-contract-path guidance. Skill validation, YAML parsing, content
  checks, and staging/global hash comparison passed.

### Research Server Endpoint Hardening - Status: DONE

- [x] Detect concrete research-server host values in pending Git content.
- [x] Keep the concrete endpoint only in ignored `.env` runtime configuration.
- [x] Remove concrete host values from tracked MCP, model, test, and documentation files.
- [x] Make MCP model gateways honor `OLLAMA_BASE_URL` from runtime settings.
- [x] Run focused and full deterministic validation before commit and push.
- **Plan:** `docs/superpowers/plans/2026-07-13-research-server-env-hardening.md`
- **Result:** Concrete endpoint is present only in ignored `.env`; pending tracked
  content has no numeric host. Focused tests: 34 passed. Full validation: 220 tests,
  Ruff, strict mypy, ignore checks, numeric-host scan, and diff check passed.

### MCP Runtime + Read-only Validation Hardening - Status: DONE

- [x] Reproduce Use-LLLM CWD selecting loopback Ollama despite absolute config paths.
- [x] Confirm five read-only tasks completed with zero validation rows, not failed rows.
- [x] Write a backward-compatible implementation plan.
- [x] Validate a bounded local read-only design-review Task Contract.
- [x] Anchor MCP runtime settings to the repository config directory.
- [x] Persist read-only postconditions and add explicit validation state.
- [x] Expose actual model and fallback metadata in task status.
- [x] Route MCP runtime diagnostics to stderr and preserve JSON-RPC stdout purity.
- [x] Run deterministic checks and foreign-CWD/live-MCP verification.
- **Plan:** `docs/superpowers/plans/2026-07-13-mcp-runtime-validation-hardening.md`
- **Result:** Use-LLLM CWD now resolves the repository-owned non-loopback runtime
  endpoint. Fresh stdio task `MCP-RUNTIME-E2E-002` completed directly with
  `qwen3.6:35b`, no fallback, one attempt, and a passing
  `read_only_postconditions` row. Full validation: 225 tests, Ruff, strict mypy,
  foreign-CWD reproduction, JSON-RPC stdout check, secret scan, and diff check passed.
