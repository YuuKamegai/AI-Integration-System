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
```

## Codex CLI / Codex Desktop

Codex reads project-scoped MCP config from `.codex/config.toml` when the project
is trusted. This checkout is already marked trusted in the current user's global
Codex config.

The configured MCP server is:

```toml
[mcp_servers.ai_team_local]
command = "uv"
args = ["--directory", "C:\\Users\\yuu18\\ai-agent-integration", "run", "ai-team", "mcp", "serve"]
```

Restart Codex or open a new Codex thread after changing MCP config. In the Codex
CLI TUI, `/mcp` should show `ai_team_local`.

## Claude

`.mcp.json` contains the same local server command for Claude-compatible MCP
clients that support project MCP files. If your Claude client requires a global
desktop config instead, copy the `mcpServers.ai-team-local` entry from
`.mcp.json` into that client config and restart Claude.

## Available Tools

- `delegate_local_readonly`: run a read-only local agent from a Task Contract.
- `delegate_local_implementation`: request a low-risk local implementation.
- `get_task_status`: read persisted task state from SQLite.
- `get_validation_report`: read persisted validation results.

Implementation delegation rejects high-risk tasks and still depends on measured
validation. The model's self-report is not treated as completion.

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
