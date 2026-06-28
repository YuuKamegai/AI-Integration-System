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
