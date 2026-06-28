# task.md — Implementation Progress Tracker

Single source of truth for project status. Update the checkboxes and "Status" as
work progresses. Each slice maps to a section of
[`ai_coding_team_implementation_plan.md`](./ai_coding_team_implementation_plan.md).

**Legend:** `[ ]` not started · `[~]` in progress · `[x]` done (acceptance criteria
verified by machine checks, not self-report).

**Current focus:** Slice 1 — Ollama Gateway. (Slice 0 complete.)

> **Env note:** `uv` (`C:\Users\yuu18\.local\bin`) and **Ollama 0.30.11**
> (`C:\Users\yuu18\AppData\Local\Programs\Ollama`) are installed; both are on the
> persistent User PATH. Python is provided by uv (CPython 3.14). `ai-team doctor`
> reports all-green (python/git/ollama). **No model pulled yet** — pull a coding
> model (e.g. `ollama pull qwen2.5-coder:7b`) before exercising Slice 1 end-to-end.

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

### Slice 1 — Ollama Gateway  · Status: not started
- [ ] Connect to Ollama OpenAI-compatible endpoint (model + base_url from config)
- [ ] Separate system/user prompts; JSON Schema from Pydantic model
- [ ] Validate response JSON with Pydantic; JSON-repair fallback
- [ ] Timeout + exponential backoff; store response time & token usage
- [ ] Failure classification (connection/timeout/model_not_found/invalid_json/
      schema_violation/empty_response/context_overflow/internal_error)
- [ ] Integration test with mock Ollama
- **Accept:** valid response → Pydantic object · bounded retries on timeout · schema
  mismatch ≠ success · raw output to audit log · no keys/env in logs

### Slice 2 — Task Contract  · Status: not started
- [ ] Finalize Task Contract schema; YAML loader
- [ ] Path policy: relative-only, reject `..` traversal
- [ ] Detect allowed/forbidden file conflicts
- [ ] Shell command allowlist check
- [ ] Risk classifier → escalation rules
- [ ] `ai-team task init` / `task validate` CLI; contract hash; change history
- [ ] Invalid-contract test cases
- **Accept:** rejects bad paths/commands · auto-detects high-risk · stable hash ·
  tracks contract changes

### Slice 3 — Read-only Agents  · Status: not started
- [ ] Common agent interface; role prompts as Markdown in `config/roles/`
- [ ] `repository-scout` (file list from git/fs, NOT LLM); chunk large files
- [ ] `log-analyst` (test-log summary, error classification)
- [ ] `reviewer` (first-pass diff review)
- [ ] Structured JSON results; per-agent max input size; eval data saved
- **MVP scope:** `repository_scout`, `summarize_test_failure`, `review_diff`
- **Accept:** agents don't write files · candidate files exist · detect nonexistent
  files in output · return summaries not full logs · record result variance

> **Checkpoint:** After Slice 3, deploy on a real project and evaluate local-model
> accuracy, speed, context limits, summary quality. Improve role prompts / input
> selection / chunking / schema / model / timeout / retry before proceeding.

---

## Phase B — Limited Implementation

### Slice 4 — Git Worktree Manager  · Status: not started
- [ ] Git CLI wrapper; verify target is a git repo; verify base branch clean
- [ ] `ai/TASK-ID` branch naming; create `.worktrees/TASK-ID`; record base commit
- [ ] Post-run diff (incl. untracked); split success/failure cleanup; orphan cleanup
- **Accept:** main dir untouched · reject duplicate Task ID · base commit recorded ·
  detect out-of-worktree writes · manual recovery after crash

### Slice 5 — Command Runner  · Status: not started
- [ ] `shell=False` runner; command allowlist; cwd restricted to worktree
- [ ] Filtered env; timeout + process-tree kill; max output size
- [ ] Output to file, summary to LLM; record exit code & duration
- **Accept:** no non-allowlisted commands · no cwd outside worktree · reliable
  timeout stop · stdout/stderr separated · `.env` never passed to LLM

### Slice 6 — Validation Pipeline  · Status: not started
- [ ] Validator interface; ordered: boundary → changed-files → diff-size →
      forbidden-pattern → format → lint → typecheck → unit → integration → security
      → local reviewer → cloud review (if required)
- [ ] Result aggregation + severity; retryable classification
- **Accept:** any required validator fail ≠ success · results persisted · "tests not
  run" ≠ "tests passed" · measured result beats agent claim

### Slice 7 — Local Implementer  · Status: not started
- [ ] Implementer role prompt; context limited to contract + related files
- [ ] Output = unified diff; diff parser; allowed-files & size checks
- [ ] `git apply --check` → apply to worktree → run validation pipeline → AgentResult
- **Accept:** can't change forbidden files · unappliable diff → fail · no validation
  pass → not done · detect deleted tests · max 2 retries

---

## Phase C — Auto-escalation

### Slice 8 — Retry and Escalation  · Status: not started
- [ ] Failure taxonomy; retryable errors; prevent identical retries
- [ ] Add prior-failure summary on retry; enforce max attempts
- [ ] Cloud escalation payload (compressed); pre-implementation escalation for
      high-risk; human-approval-pending state; persist escalation reason
- **Accept:** no infinite retry · escalate on repeated failure · no full logs to
  cloud · high-risk not auto-merged · restore approval-pending state

### Slice 10 — Claude / Codex / MCP Integration  · Status: not started
- [ ] Minimal MCP server (read-only tools first): `delegate_local_readonly`,
      `get_task_status`, `get_validation_report`
- [ ] Add implementation tools; auto-reject high-risk; connect from Claude Code/Codex
- [ ] Supervisor prompt
- **Accept:** call read-only agent from Claude Code · no implementation without
  contract · status retrievable · validation fail ≠ success · E2E from Claude or Codex

---

## Phase D — Long-running Operation

### Slice 9 — Persistent Orchestrator  · Status: not started
- [ ] SQLite schema + SQLAlchemy models (Task, Attempt, ValidationRun)
- [ ] Repository pattern; state-transition rules (reject invalid); dependency
      resolution; task queue; restart recovery; locks; checkpoints
- **Accept:** recover running tasks after restart · no double-exec · respect deps ·
  keep failure history · DB backup

### Slice 11 — Long-running Operation  · Status: not started
- [ ] Worker process; heartbeat; stale-task detection
- [ ] Global + task budgets; disk quota; log rotation; graceful shutdown; crash
      recovery; `ai-team stop --force`
- **Accept:** stop new runs on budget exceed · restore git after force-stop · detect
  stale process · logs don't fill disk · human can always stop

### Slice 12 — Optimization  · Status: not started
- [ ] Metrics schema; task tagging; per-model success rates; escalation-reason rollup
- [ ] Token-savings estimate; human-fix volume; dashboard; routing rules in YAML;
      A/B test; auto-disable low-quality models
- **Accept:** view per-model success · track cloud tokens · evaluate net local
  savings · auto-stop on failure-rate spike · routing changes need no code edits

---

## Cross-cutting (apply throughout)

- [ ] Secret handling: no `.env`/credentials in LLM context or logs; mask logs; no
      plaintext keys in DB
- [ ] File access: no read/write outside repo root; reject path traversal; detect
      symlink escape; exclude hidden/binary files
- [ ] Adversarial tests: prompt injection in repo docs, `.env`-read instructions in
      README, embedded shell commands, symlink escape, context-overflow logs,
      test-deletion masquerading as success, false completion reports
