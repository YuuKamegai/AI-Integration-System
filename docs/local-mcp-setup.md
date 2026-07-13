# Local MCP Setup

This repository is configured for personal/local use: Codex or Claude starts a
stdio MCP server on this PC, and that server delegates selected work to local
Ollama-backed agents through `ai-team`.

## Prerequisites

```powershell
uv sync
Copy-Item .env.example .env
# Edit .env and set OLLAMA_BASE_URL to the research server's /v1 endpoint.
uv run ai-team doctor
```

The ignored `.env` file is the only repository-local place for the concrete research
server address. The tracked YAML keeps a loopback-safe default, and the MCP process
overrides it from `OLLAMA_BASE_URL` at runtime. MCP resolves this file from the parent
of its configured `config` directory, so delegation keeps the same endpoint even when
Codex or Claude launches the server from another repository such as `Use-LLLM`.

For direct `ollama` CLI commands, set `OLLAMA_HOST` in the current PowerShell session
without `/v1`, then run `ollama list`. Do not add the concrete host to tracked config or
documentation.

After the research Ollama service is available, verify:

```powershell
uv run ai-team doctor
```

The two configured models use the runtime OpenAI-compatible endpoint:
`qwen3.6:35b` is tried first and `qwen3-coder:30b` is used only after a
model/transport/structured-output failure. No user-global environment variable is
required.

## Codex CLI / Codex Desktop

Codex reads project-scoped MCP config from `.codex/config.toml` when the project
is trusted. This checkout is already marked trusted in the current user's global
Codex config.

The configured MCP server is:

```toml
[mcp_servers.ai_team_local]
command = "C:\\Users\\yuu18\\AI-Integration-System\\.venv\\Scripts\\python.exe"
args = ["-m", "ai_team.cli", "mcp", "serve"]
cwd = "C:\\Users\\yuu18\\AI-Integration-System"
```

Restart Codex or open a new Codex thread after changing MCP config. In the Codex
CLI TUI, `/mcp` should show `ai_team_local`.

## Claude

`.mcp.json` contains the same local server command for Claude-compatible MCP
clients that support project MCP files. If your Claude client requires a global
desktop config instead, copy the `mcpServers.ai-team-local` entry from
`.mcp.json` into that client config and restart Claude.

The venv Python module launcher avoids both an unreadable default uv cache under
`%LOCALAPPDATA%` and Windows application-control blocks on the generated
`ai-team.exe` console-script launcher.

## Available Tools

- `delegate_local_readonly`: run a read-only local agent from a Task Contract.
- `delegate_local_implementation`: request a low-risk local implementation.
- `get_task_status`: read persisted task state plus selected/actual model, fallback
  reason, and attempt count from SQLite.
- `get_validation_report`: read persisted validation results and an explicit
  `validation_state` (`not_run`, `passed`, or `failed`).

Implementation delegation rejects high-risk tasks and still depends on measured
validation. The model's self-report is not treated as completion.

Read-only delegation stores a deterministic `read_only_postconditions` validation row.
It passes only when the structured result is trustworthy and all referenced files were
verified. Older tasks without validation rows remain readable and report
`validation_state: not_run` rather than being described as a failed validator run.
Restart the MCP client after upgrading `ai-team`; an already-running stdio process
keeps its previously imported code until that process exits.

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
