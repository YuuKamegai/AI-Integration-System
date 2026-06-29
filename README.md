# AI Coding Team Orchestrator

Cloud supervisor (Claude / Codex) + local LLM workers (Ollama), coordinated by a
deterministic Python orchestrator that owns state, validation, retry and escalation.

See [`CLAUDE.md`](./CLAUDE.md) for the operational overview, [`task.md`](./task.md)
for progress, and [`ai_coding_team_implementation_plan.md`](./ai_coding_team_implementation_plan.md)
for the full specification.

## Quickstart (dev)

```powershell
uv sync                 # create venv + install deps
uv run ai-team doctor   # check Python / Git / Ollama
uv run pytest -q        # run tests
```

## Local Codex / Claude MCP

This checkout includes local MCP configuration for personal use from Codex CLI,
Codex Desktop, or Claude-compatible MCP clients:

- Codex project config: [`.codex/config.toml`](./.codex/config.toml)
- Claude-compatible project config: [`.mcp.json`](./.mcp.json)
- Setup notes: [`docs/local-mcp-setup.md`](./docs/local-mcp-setup.md)

The server entry point is:

```powershell
uv run ai-team mcp serve
```
