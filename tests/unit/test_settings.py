"""Slice 0 — settings & config loading tests."""

from pathlib import Path

from ai_team.settings import Settings, load_config


def test_settings_defaults_when_env_absent() -> None:
    s = Settings(_env_file=None)
    assert s.ollama_base_url == "http://localhost:11434/v1"
    assert s.log_level == "INFO"


def test_settings_reads_env(monkeypatch) -> None:
    monkeypatch.setenv("OLLAMA_BASE_URL", "http://example:1/v1")
    monkeypatch.setenv("AI_TEAM_LOG_LEVEL", "DEBUG")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "secret-xyz")
    s = Settings(_env_file=None)
    assert s.ollama_base_url == "http://example:1/v1"
    assert s.log_level == "DEBUG"
    # secrets must be masked in repr (acceptance: no secrets in logs)
    assert "secret-xyz" not in repr(s)
    assert s.anthropic_api_key is not None
    assert s.anthropic_api_key.get_secret_value() == "secret-xyz"


def test_load_config_reads_yaml_files() -> None:
    config_dir = Path(__file__).resolve().parents[2] / "config"
    cfg = load_config(config_dir)
    assert "models" in cfg.models
    assert "routing" in cfg.models
    assert cfg.policies["execution"]["max_attempts"] == 2
    assert "git" in cfg.validators["command_allowlist"]
