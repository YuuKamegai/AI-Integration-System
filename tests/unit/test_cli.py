"""Slice 0 — CLI smoke tests."""

from typer.testing import CliRunner

from ai_team.cli import app

runner = CliRunner()


def test_doctor_runs_and_lists_checks() -> None:
    result = runner.invoke(app, ["doctor"])
    assert result.exit_code == 0
    out = result.stdout.lower()
    assert "python" in out
    assert "git" in out
    assert "ollama" in out


def test_config_show_masks_secrets(monkeypatch) -> None:
    monkeypatch.setenv("ANTHROPIC_API_KEY", "super-secret-value")
    result = runner.invoke(app, ["config", "show"])
    assert result.exit_code == 0
    assert "super-secret-value" not in result.stdout
    assert "ollama_base_url" in result.stdout
