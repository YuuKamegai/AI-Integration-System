# Local MCP Setup

This repository is configured for personal/local use: Codex or Claude starts a
stdio MCP server on this PC, and that server delegates selected work to local
Ollama-backed agents through `ai-team`.

## Prerequisites

```powershell
uv sync
ollama pull qwen2.5-coder:7b
```

Start Ollama before using the local agent tools. Then verify:

```powershell
uv run ai-team doctor
uv run ai-team mcp doctor   # verify every MCP launcher's args match this CLI
```

## Launch command

Both clients launch the same stdio server: the venv entry point invoked by
**absolute path**. This avoids a PATH lookup for `uv`, skips the startup
dependency-sync / network check, and works from any cwd — which is what makes the
server connect reliably in every session, including globally.

```
C:\Users\yuu18\ai-agent-integration\.venv\Scripts\ai-team.exe mcp serve \
  --config-dir  C:\Users\yuu18\ai-agent-integration\config \
  --roles-dir   C:\Users\yuu18\ai-agent-integration\config\roles
```

`mcp serve` takes **only** `--config-dir` and `--roles-dir`. It no longer accepts
`--db` / `--reports-dir` (state is derived per repo — see "Per-repo state"). A
leftover removed option in any launcher crashes the server at startup and the MCP
connection dies silently.

### Registration points that must stay in sync

Four launchers invoke this command; changing `mcp serve`'s options means updating
**all four**:

| File | Client / scope |
| --- | --- |
| `.mcp.json` | Claude, project |
| `~/.claude.json` | Claude, user |
| `.codex/config.toml` | Codex, project |
| `~/.codex/config.toml` | Codex, user (what Codex actually runs) |

Guard against drift with the self-diagnostic — it checks every launcher's args
against the live CLI and fails on any unknown/removed option:

```powershell
uv run ai-team mcp doctor
```

## Codex CLI / Codex Desktop

Codex is configured **both** ways so `ai_team_local` is available by default:

- **Project scope** — `.codex/config.toml` in this checkout (used when the project
  is trusted; this checkout is already marked trusted in the user's global config).
- **Global scope** — the matching `[mcp_servers.ai_team_local]` block in
  `~/.codex/config.toml`, so the tools are available from any directory/session.

Both blocks set per-tool approval modes (read-only tools auto-approved,
`delegate_local_implementation` prompts). Restart Codex or open a new thread after
changing MCP config. In the Codex CLI TUI, `/mcp` should show `ai_team_local`.

## Claude Code

Claude is configured **both** ways to match Codex:

- **Project scope** — `.mcp.json` declares the server, and
  `.claude/settings.local.json` lists it under `enabledMcpjsonServers` so it is
  auto-approved when Claude is opened in this repo.
- **Global scope** — a user-scoped server (added via
  `claude mcp add --scope user ai-team-local …`) so the tools are available from
  any directory/session, like Codex.

Restart Claude or start a new session after changing MCP config. Verify with
`claude mcp list` (CLI) or `/mcp` (interactive), which should show `ai-team-local`
as connected.

## Available Tools

- `delegate_local_readonly`: run a read-only local agent from a Task Contract.
- `delegate_local_implementation`: request a low-risk local implementation.
- `get_task_status`: read persisted task state from SQLite (requires `repo_path`).
- `get_validation_report`: read persisted validation results (requires `repo_path`).

Implementation delegation rejects high-risk tasks and still depends on measured
validation. The model's self-report is not treated as completion.

## Per-repo state

Orchestrator state for a delegated repo lives under that repo's own tree at
`<repo>/.ai-team/` — the task DB (`ai_team.db`) and reports (`reports/`) — derived
from the Task Contract's `repository.path` (the main repo root, never the linked
worktree). This makes the server usable from any session against any target repo;
nothing is written under `ai-agent-integration/.ai-team/` for other repos.

Because of this, `mcp serve` no longer takes `--config-dir`'s siblings `--db` /
`--reports-dir` — those paths are derived per repo. Only `--config-dir` and
`--roles-dir` (central) remain.

Recommend each target repo add `.ai-team/` to its `.gitignore`; the server does
not modify the target repo's `.gitignore`.

The two status tools therefore require a `repo_path` argument identifying which
repo's store to read.

## Quick Smoke Test

Create a contract:

```powershell
uv run ai-team task init LOCAL-001
```

Edit `.ai-team/task-contracts/LOCAL-001.yaml`, then validate it:

```powershell
uv run ai-team task validate .ai-team/task-contracts/LOCAL-001.yaml
```

From Codex or Claude, ask it to use the `ai-team-local` MCP server to call
`delegate_local_readonly` with that contract path.
