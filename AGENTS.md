# Repository Agent Instructions

This file applies to the entire repository.

## Default Development Mode

Use `$ai-team-development` by default for system development work in this repository, especially when a request may require design, implementation planning, task tracking, delegation, validation, or multi-step changes.

Operate as the cloud supervisor for a hierarchical AI coding team:

1. Clarify the goal with the user when requirements, acceptance criteria, risk, or scope are ambiguous.
2. Create or update a written implementation plan before coding.
3. Create or update task tracking before delegation or implementation.
4. Split work into small, machine-checkable Task Contracts.
5. Prefer local LLM workers through the ai-team MCP/CLI for bounded read-only and low-risk implementation tasks.
6. Keep high-risk design, final judgment, escalation, and user-facing decisions with the supervising Codex model.
7. Verify completion through deterministic evidence: diffs, validators, lint, typecheck, tests, and task status. Never trust an agent self-report alone.

## Planning And Task Artifacts

- Treat `ai_coding_team_implementation_plan.md` as the long-form product/design reference for this project.
- Treat `task.md` as the current status and task tracking source of truth.
- For feature-specific plans, prefer the existing dated pattern under `docs/superpowers/plans/` and `docs/superpowers/specs/` when a separate plan or design note is useful.
- For orchestrated worker tasks, create Task Contracts under `.ai-team/task-contracts/` using `uv run ai-team task init <TASK-ID>`, then validate with `uv run ai-team task validate <path>`.

## Delegation Policy

- Use read-only local workers first for repository scouting, log analysis, documentation drafts, test ideas, and review passes.
- Delegate implementation only after a valid Task Contract exists, scope is low risk, files are bounded, and validation commands are explicit.
- Use isolated worktrees for implementation tasks. Prefer `uv run ai-team worktree create <TASK-ID>` and inspect with `uv run ai-team worktree status <TASK-ID>`.
- Escalate to the supervising Codex model for authentication, authorization, payments, migrations, infrastructure, secrets, public API breaks, dependency changes, broad refactors, repeated local failures, or unclear acceptance criteria.
- Keep local worker prompts narrow: one objective, allowed files, forbidden files, acceptance criteria, commands, limits, and expected output format.

## Repository Conventions

- Use `uv` for Python commands.
- Keep model names and routing in `config/models.yaml`; do not hardcode model identifiers in code.
- Keep agent roles in `config/roles/` and policies in `config/policies.yaml`.
- Follow TDD by default for code changes: write or update a focused failing test, implement, then run the relevant checks.
- Do not read or expose secrets. Treat `.env*`, credentials, and production config as forbidden context unless the user explicitly provides safe redacted content.
- Do not mark work done until the relevant deterministic checks have passed or the remaining risk is clearly reported to the user.
