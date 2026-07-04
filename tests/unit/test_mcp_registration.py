"""Guard against MCP-registration drift.

The Codex-connection outage happened because ``mcp serve`` dropped ``--db`` /
``--reports-dir`` but two of the four registration points still passed them, so
the server crashed at startup. These tests pin the self-diagnostic that turns
that silent dead-channel into an actionable error.
"""

from __future__ import annotations

import json
from pathlib import Path

import yaml  # noqa: F401  (kept for parity with other MCP tests; harmless)
from typer.testing import CliRunner

from ai_team.cli import app
from ai_team.mcp.registration import (
    RegistrationCheck,
    check_registration_file,
    default_registration_paths,
    extract_serve_args,
    serve_option_flags,
    unknown_serve_options,
)


def test_serve_option_flags_matches_live_cli() -> None:
    # The checker introspects the live command, so it can never go stale on its own.
    assert serve_option_flags(app) == {"--config-dir", "--roles-dir"}


def test_unknown_serve_options_flags_removed_args() -> None:
    valid = {"--config-dir", "--roles-dir"}
    argv = ["mcp", "serve", "--config-dir", "c", "--db", "x", "--reports-dir=y"]
    assert unknown_serve_options(argv, valid) == ["--db", "--reports-dir"]


def test_unknown_serve_options_clean_argv() -> None:
    valid = {"--config-dir", "--roles-dir"}
    argv = ["mcp", "serve", "--config-dir", "c", "--roles-dir", "r"]
    assert unknown_serve_options(argv, valid) == []


def test_extract_serve_args_from_codex_toml() -> None:
    text = (
        "[mcp_servers.ai_team_local]\n"
        "command = 'x'\n"
        'args = ["mcp", "serve", "--config-dir", "c", "--db", "d"]\n'
    )
    assert extract_serve_args(text, "toml") == ["mcp", "serve", "--config-dir", "c", "--db", "d"]


def test_extract_serve_args_from_claude_json() -> None:
    text = json.dumps(
        {"mcpServers": {"ai-team-local": {"args": ["mcp", "serve", "--config-dir", "c"]}}}
    )
    assert extract_serve_args(text, "json") == ["mcp", "serve", "--config-dir", "c"]


def test_extract_serve_args_missing_server_returns_none() -> None:
    assert extract_serve_args(json.dumps({"mcpServers": {"other": {}}}), "json") is None


def test_check_registration_file_detects_stale_codex_config(tmp_path: Path) -> None:
    cfg = tmp_path / "config.toml"
    cfg.write_text(
        "[mcp_servers.ai_team_local]\n"
        "command = 'x'\n"
        'args = ["mcp", "serve", "--config-dir", "c", "--db", "d", "--reports-dir", "r"]\n',
        encoding="utf-8",
    )
    result = check_registration_file(cfg, {"--config-dir", "--roles-dir"})
    assert isinstance(result, RegistrationCheck)
    assert result.found is True
    assert result.ok is False
    assert result.unknown_options == ["--db", "--reports-dir"]


def test_check_registration_file_accepts_clean_json(tmp_path: Path) -> None:
    cfg = tmp_path / ".mcp.json"
    cfg.write_text(
        json.dumps(
            {"mcpServers": {"ai-team-local": {"args": ["mcp", "serve", "--config-dir", "c"]}}}
        ),
        encoding="utf-8",
    )
    result = check_registration_file(cfg, {"--config-dir", "--roles-dir"})
    assert result.found is True
    assert result.ok is True
    assert result.unknown_options == []


def test_default_registration_paths_covers_all_four_points(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    home = tmp_path / "home"
    paths = default_registration_paths(repo_root=repo, home=home)
    assert repo / ".mcp.json" in paths
    assert repo / ".codex" / "config.toml" in paths
    assert home / ".codex" / "config.toml" in paths
    assert home / ".claude.json" in paths


def test_mcp_doctor_cli_fails_on_stale_config(tmp_path: Path) -> None:
    stale = tmp_path / "config.toml"
    stale.write_text(
        "[mcp_servers.ai_team_local]\n"
        "command = 'x'\n"
        'args = ["mcp", "serve", "--config-dir", "c", "--db", "d"]\n',
        encoding="utf-8",
    )
    result = CliRunner().invoke(app, ["mcp", "doctor", str(stale)])
    assert result.exit_code == 1
    assert "--db" in result.stdout
    assert "FAIL" in result.stdout


def test_mcp_doctor_cli_passes_on_clean_config(tmp_path: Path) -> None:
    clean = tmp_path / ".mcp.json"
    clean.write_text(
        json.dumps(
            {"mcpServers": {"ai-team-local": {"args": ["mcp", "serve", "--roles-dir", "r"]}}}
        ),
        encoding="utf-8",
    )
    result = CliRunner().invoke(app, ["mcp", "doctor", str(clean)])
    assert result.exit_code == 0
    assert "OK" in result.stdout
