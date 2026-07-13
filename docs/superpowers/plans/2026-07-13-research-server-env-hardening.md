# Research Server Endpoint Hardening Plan

## Scope

Remove the concrete research-server address from all Git-managed and pending files,
preserve it only in ignored local runtime configuration, and keep local MCP delegation
working through the existing settings layer.

## Approach and Tasks

1. Add regression tests that reject launcher-embedded endpoint configuration and prove
   the MCP gateway uses `OLLAMA_BASE_URL`.
2. Keep `config/models.yaml` on a loopback-safe default and remove launcher `env` blocks.
3. Store the concrete endpoint only in ignored `.env`; document placeholders only.
4. Ignore Claude's machine-local settings file and scan pending content for numeric hosts.
5. Run focused tests, full tests, Ruff, mypy, and Git diff checks before committing.

## Acceptance Criteria

- No pending Git-managed file contains the concrete numeric research-server host.
- `.env` is ignored and supplies `OLLAMA_BASE_URL` to the MCP gateway at runtime.
- Codex and Claude project MCP configuration remains parseable and launcher tests pass.
- All deterministic checks pass before commit and push.

## Risks and Stop Conditions

- Do not print or commit the concrete endpoint after migration.
- Stop before commit if any numeric host remains in pending Git content or `.env` is not
  ignored.
- Do not broaden this change into user-global environment or network configuration.

## Validation

```powershell
uv run pytest -q -p no:cacheprovider
uv run ruff check src tests
uv run mypy src
git diff --check
git check-ignore -v .env .claude/settings.local.json
```
