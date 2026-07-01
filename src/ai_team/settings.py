"""Environment settings and YAML config loading (Slice 0)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import yaml
from pydantic import BaseModel, Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Runtime settings from environment / .env. Secrets use SecretStr so they
    never appear in logs or reprs."""

    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    ollama_base_url: str = Field(
        default="http://localhost:11434/v1", validation_alias="OLLAMA_BASE_URL"
    )
    lemonade_base_url: str = Field(
        default="http://localhost:13305/v1", validation_alias="LEMONADE_BASE_URL"
    )
    db_url: str = Field(
        default="sqlite:///.ai-team/ai_team.db", validation_alias="AI_TEAM_DB_URL"
    )
    log_level: str = Field(default="INFO", validation_alias="AI_TEAM_LOG_LEVEL")
    anthropic_api_key: SecretStr | None = Field(
        default=None, validation_alias="ANTHROPIC_API_KEY"
    )
    openai_api_key: SecretStr | None = Field(default=None, validation_alias="OPENAI_API_KEY")


class AppConfig(BaseModel):
    """Loaded YAML configuration bundle."""

    models: dict[str, Any]
    policies: dict[str, Any]
    validators: dict[str, Any]


def _read_yaml(path: Path) -> dict[str, Any]:
    if not path.exists():
        raise FileNotFoundError(f"config file not found: {path}")
    with path.open("r", encoding="utf-8") as fh:
        data = yaml.safe_load(fh) or {}
    if not isinstance(data, dict):
        raise ValueError(f"expected a mapping at top level of {path}")
    return data


def load_config(config_dir: Path) -> AppConfig:
    """Load models.yaml, policies.yaml and validators.yaml from ``config_dir``."""
    return AppConfig(
        models=_read_yaml(config_dir / "models.yaml"),
        policies=_read_yaml(config_dir / "policies.yaml"),
        validators=_read_yaml(config_dir / "validators.yaml"),
    )
