"""Slice 0 — settings & config loading tests."""

from pathlib import Path

from ai_team.settings import Settings, load_config, load_runtime_settings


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


def test_runtime_settings_load_env_relative_to_config_dir(
    monkeypatch, tmp_path: Path
) -> None:
    repo = tmp_path / "runtime-repo"
    config_dir = repo / "config"
    config_dir.mkdir(parents=True)
    (repo / ".env").write_text(
        "OLLAMA_BASE_URL=http://research-server.example:11434/v1\n",
        encoding="utf-8",
    )
    foreign_cwd = tmp_path / "foreign-cwd"
    foreign_cwd.mkdir()
    monkeypatch.chdir(foreign_cwd)
    monkeypatch.delenv("OLLAMA_BASE_URL", raising=False)

    settings = load_runtime_settings(config_dir)

    assert settings.ollama_base_url == "http://research-server.example:11434/v1"


def test_runtime_environment_overrides_repository_env_file(
    monkeypatch, tmp_path: Path
) -> None:
    repo = tmp_path / "runtime-repo"
    config_dir = repo / "config"
    config_dir.mkdir(parents=True)
    (repo / ".env").write_text(
        "OLLAMA_BASE_URL=http://env-file.example:11434/v1\n",
        encoding="utf-8",
    )
    monkeypatch.setenv("OLLAMA_BASE_URL", "http://process-env.example:11434/v1")

    settings = load_runtime_settings(config_dir)

    assert settings.ollama_base_url == "http://process-env.example:11434/v1"
