"""Slice 1 — ModelConfig loading from models.yaml."""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml

from ai_team.agents.gateway import ModelConfig

REPO_ROOT = Path(__file__).resolve().parents[2]


def test_loads_local_default_from_real_models_yaml() -> None:
    data = yaml.safe_load((REPO_ROOT / "config" / "models.yaml").read_text(encoding="utf-8"))
    cfg = ModelConfig.from_models_yaml(data, "local_default")
    assert cfg.provider == "ollama"
    assert cfg.base_url.endswith("/v1")
    assert cfg.timeout_seconds > 0


def test_unknown_model_key_raises() -> None:
    with pytest.raises(KeyError):
        ModelConfig.from_models_yaml({"models": {}}, "does-not-exist")


def test_accepts_flat_mapping_without_models_wrapper() -> None:
    flat = {"local_default": {"provider": "ollama", "model": "m", "base_url": "http://x/v1"}}
    cfg = ModelConfig.from_models_yaml(flat, "local_default")
    assert cfg.model == "m"
