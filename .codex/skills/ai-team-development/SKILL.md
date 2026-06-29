---
name: ai-team-development
description: Default supervised AI coding-team workflow for Codex system development. Use when a development request needs requirements discussion with the user, an implementation plan, task tracking, Task Contracts, local LLM or Codex subagent delegation, validation, escalation, or cloud-supervisor oversight.
---

# AI Team Development

## Overview

Run development as a supervised AI team: Codex is the cloud supervisor, local LLM workers handle bounded small tasks, and deterministic artifacts decide completion. Keep the user in the loop before broad design choices, then drive execution through plans, task tracking, Task Contracts, delegation, and validation.

## Default Workflow

1. Align with the user.
   - Restate the goal, constraints, non-goals, risk level, and acceptance criteria.
   - Ask only for information that cannot be safely inferred from the repo.
   - If the user is brainstorming, stay in planning mode until they ask to implement.

2. Create or update planning artifacts.
   - Use the repo's existing planning style before introducing a new one.
   - In this repo, keep the long-form product plan in `ai_coding_team_implementation_plan.md`, current status in `task.md`, and feature plans/specs under `docs/superpowers/plans/` or `docs/superpowers/specs/` when separate dated docs are useful.
   - A plan must include scope, approach, task list, dependencies, acceptance criteria, validation commands, risk/escalation triggers, and rollback or stop conditions when relevant.

3. Split work into small Task Contracts.
   - One contract must have one objective and a bounded file set.
   - Include explicit `allowed_files`, `forbidden_files`, acceptance criteria, validation commands, limits, and risk categories.
   - Prefer `uv run ai-team task init <TASK-ID>` followed by editing the generated YAML and `uv run ai-team task validate <path>`.
   - Use local workers only after the contract validates.

4. Delegate local-first.
   - Prefer local read-only workers for repository scouting, log analysis, documentation drafts, review passes, and test ideas.
   - Prefer local implementation only for low-risk, narrow diffs that fit the contract's limits.
   - Use Codex/cloud subagents or the supervising model for high-risk, cross-cutting, ambiguous, or repeatedly failing work.

5. Supervise and validate.
   - Inspect worker outputs as proposals, not facts.
   - Verify with real diffs, policy checks, lint, typecheck, tests, and validation reports.
   - Update the plan/task tracker as each task moves through queued, delegated, blocked, validating, complete, or escalated.
   - Summarize evidence and residual risk for the user before claiming completion.

## Task Sizing Rules

- Keep local LLM implementation tasks to the smallest meaningful change.
- Default limits: no more than 3 changed files, no more than 300 diff lines, no more than 2 attempts, and no more than 900 seconds per task unless the user or repo policy says otherwise.
- Require a separate contract for each independent slice, especially when files, risk, or validation commands differ.
- Prefer read-only reconnaissance before implementation when the relevant files, tests, or architecture are unclear.

## Delegation

When ai-team MCP tools are available, use them in this order:

1. `delegate_local_readonly` for repository-scout, log-analyst, documentation-writer, test-engineer, or reviewer tasks that do not modify files.
2. `delegate_local_implementation` only after a valid Task Contract exists and risk policy does not require escalation.
3. `get_task_status` and `get_validation_report` before accepting any worker result.

When MCP tools are unavailable, use the local CLI where possible:

```powershell
uv run ai-team doctor
uv run ai-team task init TASK-001
uv run ai-team task validate .ai-team/task-contracts/TASK-001.yaml
uv run ai-team worktree create TASK-001
uv run ai-team worktree status TASK-001
```

If neither MCP nor CLI delegation is practical, emulate the same workflow manually: create the plan, define bounded tasks, perform or spawn subagent work, validate outputs deterministically, and update status artifacts.

## Escalation Rules

Keep these tasks with the supervising Codex model unless the user explicitly approves a different route:

- Authentication or authorization.
- Payments, billing, or financial logic.
- Database migrations or destructive data changes.
- Infrastructure, deployment, networking, or production config.
- Secrets, credentials, PII, or security-sensitive logging.
- Public API breaking changes.
- Dependency additions or lockfile churn.
- Large refactors, broad file moves, or ambiguous architecture decisions.
- Any task that fails local validation twice.

## Completion Standard

Do not treat "done", "tests pass", or a confident worker summary as completion. Completion requires:

- The task plan or tracker reflects the current state.
- The actual diff matches the allowed scope.
- Required validators have run or the reason they could not run is recorded.
- The supervising model has reviewed the diff, validation evidence, and risk.
- The user gets a concise final report with changed artifacts, checks run, and any residual risk.

## Prompt Shape For Workers

Give workers only what they need:

```text
You are <role>. Complete exactly one task.
Objective: <single objective>
Allowed files: <relative paths/globs>
Forbidden files: <relative paths/globs>
Acceptance criteria: <machine-checkable criteria>
Validation commands: <commands>
Limits: <files, diff lines, attempts, timeout>
Return: <summary plus structured result or unified diff>
Do not read secrets, broaden scope, or claim completion. Validation decides completion.
```
