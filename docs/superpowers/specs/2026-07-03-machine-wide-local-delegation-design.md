# Machine-Wide Local Delegation — Design

**Date:** 2026-07-03
**Status:** Approved (brainstorming) — ready for implementation plan
**Topic:** Make the `ai-team-local` MCP usable from any Claude session on this
machine, against any target repository, with per-repo self-contained state.

---

## 1. Problem

The `ai-team-local` MCP exists to offload grunt work to local Ollama/Lemonade
models and cut cloud token spend. Today it is effectively usable only from
inside `ai-agent-integration`, so the offload never happens in the user's other
projects.

Two layers are involved:

- **Tool availability** — already solved. The server is registered at *user
  scope* in `~/.claude.json` (top-level `mcpServers`, not under a project), so
  the `mcp__ai-team-local__*` tools appear in every session on the machine.
- **Target repository** — already solved. `McpToolService` is **not** hardcoded
  to `ai-agent-integration`'s source. The target repo is contract-driven:
  `contract.repository.path` plus the per-call `worktree_path`. Worktree
  validation runs `git worktree list` against the contract's repo, not against
  ai-agent-integration.

What is *not* solved is **orchestrator state location**. The `mcp serve` command
is launched with fixed `--db` and `--reports-dir` pointing inside
`ai-agent-integration/.ai-team/`, so every delegation — regardless of target
repo — writes its task DB, audit log, and command outputs there. Other repos get
no local record, and cross-repo history is co-mingled in one project's scratch
dir.

## 2. Goal

Any Claude session on this machine can delegate to local models for any repo,
with each repo's orchestrator state (task DB, reports, audit) living inside that
repo. The orchestrator's own definitions (models, policies, validators, role
prompts) stay central as a single source of truth.

Non-goals (YAGNI): multi-machine sync, a shared cross-repo dashboard, changing
the non-MCP CLI subcommands' `--db` handling, or a central task index.

## 3. Design

### 3.1 Per-repo state resolution (core change — `McpToolService`)

Today the service is constructed with a single `store` instance and a single
fixed `reports_dir`. Change it to resolve state **per target repo**, derived
from the contract:

- Replace the injected `store` with a **store factory** cached by resolved repo
  root: `store_for(repo_root) -> PersistentOrchestratorStore`, opening/creating
  `<repo_root>/.ai-team/ai_team.db`. `PersistentOrchestratorStore.init_db()` is
  idempotent (`Base.metadata.create_all` + forward migration), so a brand-new
  target repo gets its schema created on first access.
- Replace the fixed `reports_dir` with a resolver:
  `reports_for(repo_root) = <repo_root>/.ai-team/reports`. Used for the Ollama
  audit log, command outputs, and validation reports.
- Every tool that loads a contract derives `repo_root = contract.repository.path`
  and uses `store_for` / `reports_for` for that repo:
  - `delegate_local_readonly`
  - `delegate_local_implementation`
- `config_dir` and `roles_dir` remain central constructor args (from the CLI),
  pointing at `ai-agent-integration/config` and `.../config/roles`. Policies,
  validators.yaml, models.yaml, and role prompts are a single shared definition
  of *how* delegation works — never redefined per target repo (this is a safety
  property: a target repo cannot weaken its own risk policy).

Store lifecycle: cache `store_for` results in a `dict[Path, PersistentOrchestratorStore]`
keyed by the resolved (absolute) repo root, created lazily on first use.

### 3.2 Status tools gain a `repo_path` argument

With per-repo DBs, a bare `task_id` no longer identifies which DB holds the task.
Add a required `repo_path` argument:

- `get_task_status(task_id, repo_path)` → `store_for(repo_path).get_task(task_id)`
- `get_validation_report(task_id, repo_path)` → `store_for(repo_path)` lookups

Update each tool's `input_schema` in `create_tool_manifest()` to include the new
required `repo_path` string property. Callers already hold the contract (hence
the repo path) from when they delegated. No central index DB — self-contained
per repo is preserved.

### 3.3 `mcp serve` CLI and MCP registration

- Remove `--db` and `--reports-dir` from `mcp serve` (fixed global values are
  meaningless once state is per-repo derived). Keep `--config-dir` and
  `--roles-dir`.
- `McpToolService` construction in `build_service()` drops the single `store`
  and passes `config_dir` / `roles_dir` only; the service builds stores lazily.
- Update **both** MCP registrations to drop the two removed args (otherwise
  Typer errors on unknown options):
  - project `.mcp.json`
  - user-scope `~/.claude.json` (top-level `mcpServers.ai-team-local.args`)
- The non-MCP CLI subcommands (`metrics`, long-running controller) keep their own
  `--db` option unchanged — out of scope.

This is a deliberate breaking change to the `mcp serve` interface; both configs
are ours to edit, so it is safe.

### 3.4 Decision layer — user-level `~/.claude/CLAUDE.md` (new file)

Repo-agnostic tooling makes local delegation *possible* everywhere; a
machine-wide instruction makes sessions *consider* it. Create
`~/.claude/CLAUDE.md` (does not currently exist) with a routing rule mirroring
`ai-agent-integration/CLAUDE.md` §7.1, adapted for cross-repo scope:

- read-only delegation (`delegate_local_readonly`) is usable in any repo;
- implementation delegation (`delegate_local_implementation`) requires a
  validated Task Contract whose `repository.path` is the target repo and a
  **registered linked git worktree** in that repo;
- high-risk / multi-file / design tasks stay with the cloud implementer;
- never trust the local agent's self-report — gate on the real diff + validators.

## 4. Data flow (implementation delegation)

```
session (any repo) → delegate_local_implementation(contract_path, worktree_path)
  → load contract → repo_root = contract.repository.path
  → PolicyEngine(config central).validate → high-risk ⇒ awaiting_approval
  → store = store_for(repo_root)         [<repo>/.ai-team/ai_team.db auto-created]
  → reports = reports_for(repo_root)     [<repo>/.ai-team/reports]
  → CommandRunner + ValidationPipeline run in worktree_path, reports → <repo>
  → LocalImplementer runs; all validators green ⇒ completed
  → validation reports + audit written under <repo>/.ai-team/reports
```

**Note on persistence:** `delegate_local_implementation` does **not** write the
task DB today — it runs the pipeline and returns the result. The store is read
only by `get_task_status` / `get_validation_report` (serving tasks created by
the CLI / persistent orchestrator). This work does **not** add DB persistence to
the implementation path (out of scope); it only relocates *where* reports are
written (per-repo) and *which* DB the status tools read (per-repo).

## 5. Impact on the target repo

- State is written under the **main repo root's** `.ai-team/`, not the linked
  worktree — so it never appears in the worktree diff and cannot interfere with
  the `worktree_boundary` / `changed_files_policy` / `diff_size_policy`
  validators.
- The target repo's main working tree gains an untracked `.ai-team/` directory.
  **Recommend the target repo gitignore `.ai-team/`.** Document this; the server
  does not modify the target's `.gitignore` itself.

## 6. Non-Python target stacks

- Validation commands (lint/typecheck/test) come from the **contract**
  (`_command_validators` already maps `ruff`/`mypy`/`pytest` and
  `npm`/`pnpm`/`npx`/`node`); structural validators (`worktree_boundary`,
  `diff_size_policy`, `forbidden_pattern`, `changed_files_policy`) are
  language-agnostic. So a JS/TS target should validate correctly.
- This path is untested end-to-end. **Verification item:** run one delegation
  against a non-Python target repo during first real use and confirm the
  contract-supplied commands map to the right validator names.

## 7. Test targets (TDD)

Unit:
- `store_for(repo_root)` creates a distinct DB at `<repo>/.ai-team/ai_team.db`
  per repo and caches by root; a second repo gets its own DB.
- `delegate_local_implementation` with a contract pointing at repo B writes its
  reports (Ollama audit `ollama-audit.jsonl`, command outputs, validation
  reports) under repo B's `.ai-team/reports`, and **nothing** under the central
  ai-agent-integration dir.
- `delegate_local_readonly` writes its audit under the contract repo's
  `.ai-team/reports`.
- `get_task_status(task_id, repo_path)` returns the task from the correct repo's
  DB (seeded via `store_for(repo_path)`); a wrong `repo_path` returns
  `ok:false / unknown task`.
- `get_validation_report(task_id, repo_path)` reads the correct repo's runs.
- `create_tool_manifest()` advertises `repo_path` as required for both status
  tools.

Integration:
- Two distinct temp target repos each get an isolated linked worktree; delegating
  a trivial task to each keeps their DBs and reports fully separated.

Regression:
- Update existing MCP-service tests that assumed a single injected `store` / a
  fixed central `reports_dir`.

## 8. Verification (beyond unit/integration)

- Manually delegate a trivial implementation task from a **second** repo (git
  init + linked worktree + contract) through the live MCP, and confirm the
  state landed under that repo and validators went green.
- Confirm `~/.claude.json` and project `.mcp.json` still launch the server after
  the arg removal.
