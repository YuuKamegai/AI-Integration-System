# CLAUDE.md — AI Coding Team Orchestrator

This file orients Claude Code (and any agent) working in this repository. Read it
before starting work. The authoritative specification is
[`ai_coding_team_implementation_plan.md`](./ai_coding_team_implementation_plan.md);
this file is the operational summary plus working conventions.

---

## 1. What this project is

A **hierarchical AI coding platform**. A cloud "supervisor" model (Claude / Codex)
does high-value reasoning; local LLMs on Ollama do the bulk grunt work; and an
ordinary **Python orchestrator owns all state, permissions, validation, retry, and
escalation**. The whole point is to cut cloud token spend while running long,
continuous development safely.

**Division of responsibility**

- **Cloud supervisor** — requirement interpretation, architecture decisions, task
  decomposition, high-risk review, final merge judgment, handling what local LLMs
  could not solve.
- **Local LLMs (Ollama)** — repo exploration, file extraction, log summarization,
  test generation, small code edits, first-pass review, doc updates.
- **Python program (the orchestrator)** — task state, Task Contract validation, git
  worktree management, permission/command execution, CI validation, retry,
  escalation, and cost/time/success metrics.

## 2. Non-negotiable design principles

1. **Never trust an LLM's self-report.** "Done" / "tests pass" is not a completion
   condition. Completion is decided by deterministic checks: real git diff,
   formatter, lint, typecheck, unit/integration tests, security scan, changed-file
   limit, diff-line limit.
2. **Keep local-LLM tasks small.** Single objective, explicit allowed/forbidden
   files, machine-checkable acceptance criteria, bounded change size, bounded
   retries, no impact on the main branch on failure.
3. **State lives in files/DB, not chat history.** Persist task defs, dependencies,
   attempt history, model used, commits, validation results, failure/escalation
   reasons, token usage, runtime, human decisions.
4. **Isolate every implementation task** in a git worktree (`.worktrees/TASK-ID`).
   Local LLMs never edit the main working directory directly.
5. **Auto-escalate high-risk areas** (auth/authz, payments, DB migrations, PII,
   crypto, public-API breaking changes, concurrency, infra, prod config, dependency
   additions, deleting/skipping existing tests) — never let a local LLM finish these
   alone.

## 3. Architecture (orchestrator components)

```
Cloud Supervisor → Orchestrator (Python) → Local/Cloud Agent Gateways → Worktree → Deterministic Validation
```

Orchestrator modules: Task Manager · Policy Engine · Model Router · Worktree
Manager · Command Runner · Validator · Escalation Manager · Metrics Collector.

## 4. Tech stack

- Python 3.12+, Pydantic v2, Typer (CLI), SQLAlchemy + SQLite, httpx, GitPython /
  git CLI wrapper, structlog, tenacity, pytest.
- Local LLM via Ollama OpenAI-compatible API; structured output; single resident
  model switched by role prompt (don't keep many large models resident on 32 GB RAM).
- **Package manager: `uv`** (preferred per plan). Model names are **never hardcoded**
  — always read from `config/`.

## 5. Repository layout

```
config/            models.yaml, policies.yaml, validators.yaml, roles/*.md
src/ai_team/       cli.py, settings.py + domain/ orchestrator/ agents/ git/
                   execution/ validation/ persistence/ telemetry/ mcp/
tests/             unit/ integration/ fixtures/
migrations/        DB schema migrations
scripts/           dev/ops helpers
.ai-team/          reports/ failed-attempts/ checkpoints/ task-contracts/ (runtime state)
.worktrees/        per-task isolated worktrees (created at runtime, git-ignored)
```

## 6. Build order — slices & phases

Implement strictly in slice order. Progress is tracked in **[`task.md`](./task.md)** —
update it as the single source of truth for status.

- **Phase A (MVP, read-only):** Slice 0 Foundation → 1 Ollama Gateway → 2 Task
  Contract → 3 Read-only Agents. **No code changes to target repos yet.** Evaluate on
  a real project after Slice 3.
- **Phase B (limited implementation):** Slice 4 Worktree → 5 Command Runner → 6
  Validation Pipeline → 7 Local Implementer.
- **Phase C (escalation):** Slice 8 Retry/Escalation → 10 MCP Integration.
- **Phase D (long-running):** Slice 9 Persistent Orchestrator → 11 Long-running
  Operation → 12 Optimization.

## 7. Working conventions for agents in THIS repo

- **TDD by default** — write the failing test first, then implement (see Slice
  acceptance criteria; §24 of the plan lists required test targets).
- **Each slice = its own branch + PR-sized change.** Don't bundle slices.
- Keep a slice's acceptance criteria (from the plan) green before marking it done in
  `task.md`.
- Secrets never enter LLM context or logs. `.env*`, credentials → forbidden paths.
  No plaintext API keys in DB. Mask secrets in logs.
- Command execution is `shell=False` + allowlist + filtered env + timeout +
  process-tree kill. Never expose an arbitrary shell.
- Git: no force-push, no direct commits to `main`, worktree branches only
  (`ai/TASK-ID`), record base commit, auto-merge only when low-risk AND all
  validation passes.

### 7.1 Local delegation during subagent-driven-development

This repo ships the `ai-team-local` MCP (local Ollama agents). Its whole point
is to cut cloud token spend — so when you act as the **controller** executing a
plan (esp. via `superpowers:subagent-driven-development`, or any per-task
dispatch loop), extend that skill's per-task **Model Selection** decision with a
local-vs-cloud routing step *before* dispatching a cloud implementer subagent:

- **Cheap-tier implementation** (1–2 files, complete spec, mechanical, **low
  risk** by §2 principle 5's escalation triggers) → delegate to
  `mcp__ai-team-local__delegate_local_implementation` **instead of** a cloud
  implementer subagent. Preconditions (per the MCP's own contract): a validated
  **Task Contract** exists, and the target is a **registered git worktree**
  (`.worktrees/TASK-ID`, never the main tree). The plan's worktree from
  `superpowers:using-git-worktrees` satisfies this once registered.
- **Read-only work** (repo exploration, log/diff summarization, first-pass
  review) → `mcp__ai-team-local__delegate_local_readonly`.
- **High-risk, multi-file, or design/judgment tasks** → cloud implementer
  subagent as usual. The MCP fails closed and returns high-risk tasks for
  human/cloud approval — do not try to force them local.
- After delegating, gate the result the same way as any other task: real diff +
  validators + the task-review loop. Never trust the local agent's self-report
  (§2 principle 1). On `invalid_json` / repeated failure, escalate to the cloud implementer
  rather than retrying the same local model unchanged.

Selective use is the goal: route the grunt work local, keep cloud reasoning for
what actually needs it.

## 8. First CLI surface (target)

`ai-team doctor` · `config show` · `task init|validate|run-readonly|run|status|retry|cancel`
· `report show` · `worktree list|cleanup` · `metrics summary`.

## 9. Definition of done (initial system)

Cloud model can author a Task Contract; Ollama agents handle read-only tasks;
low-risk implementation runs in a worktree; diffs are inspected before apply;
lint/typecheck/test gate completion; bounded retries; high-risk/repeated-failure
escalates to cloud; all state in SQLite; resumable after crash; cloud-token and
local-success metrics recorded; a human can stop/reject/approve at any time.
