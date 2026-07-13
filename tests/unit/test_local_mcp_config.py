from __future__ import annotations

import json
import tomllib
from pathlib import Path


REPO_ROOT = Path(__file__).resolve().parents[2]
PYTHON = str(REPO_ROOT / ".venv" / "Scripts" / "python.exe")


def test_codex_mcp_config_uses_venv_python_module_launcher() -> None:
    config = tomllib.loads((REPO_ROOT / ".codex" / "config.toml").read_text(encoding="utf-8"))

    server = config["mcp_servers"]["ai_team_local"]

    assert server["command"] == PYTHON
    assert server["cwd"] == str(REPO_ROOT)
    assert server["args"][0:3] == ["-m", "ai_team.cli", "mcp"]
    assert "env" not in server


def test_claude_mcp_config_uses_venv_python_module_launcher() -> None:
    config = json.loads((REPO_ROOT / ".mcp.json").read_text(encoding="utf-8"))

    server = config["mcpServers"]["ai-team-local"]

    assert server["command"] == PYTHON
    assert server["cwd"] == str(REPO_ROOT)
    assert server["args"][0:3] == ["-m", "ai_team.cli", "mcp"]
    assert "env" not in server
