"""Slice 1 — ModelConfig loading from models.yaml."""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml

from ai_team.agents.gateway import ModelConfig, model_route_keys

REPO_ROOT = Path(__file__).resolve().parents[2]


def test_loads_local_default_from_real_models_yaml() -> None:
    data = yaml.safe_load((REPO_ROOT / "config" / "models.yaml").read_text(encoding="utf-8"))
    cfg = ModelConfig.from_models_yaml(data, "local_default")
    assert cfg.provider == "ollama"
    assert cfg.model == "qwen3.6:35b"
    assert cfg.base_url == "http://localhost:11434/v1"
    assert cfg.base_url.endswith("/v1")
    assert cfg.timeout_seconds > 0


def test_real_config_orders_local_default_before_local_fallback() -> None:
    data = yaml.safe_load((REPO_ROOT / "config" / "models.yaml").read_text(encoding="utf-8"))

    assert model_route_keys(data, "local_default") == ["local_default", "local_fallback"]
    fallback = ModelConfig.from_models_yaml(data, "local_fallback")
    assert fallback.model == "qwen3-coder:30b"
    assert set(data["routing"].values()) >= {"local_default"}


def test_unknown_model_key_raises() -> None:
    with pytest.raises(KeyError):
        ModelConfig.from_models_yaml({"models": {}}, "does-not-exist")


def test_accepts_flat_mapping_without_models_wrapper() -> None:
    flat = {"local_default": {"provider": "ollama", "model": "m", "base_url": "http://x/v1"}}
    cfg = ModelConfig.from_models_yaml(flat, "local_default")
    assert cfg.model == "m"


def test_model_route_keys_rejects_unknown_fallback() -> None:
    data = {
        "models": {"local_default": {"provider": "ollama", "model": "m", "base_url": "x"}},
        "fallbacks": {"local_default": ["missing"]},
    }

    with pytest.raises(KeyError, match="missing"):
        model_route_keys(data, "local_default")
