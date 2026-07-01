"""Slice 1 — ModelConfig loading from models.yaml."""

from __future__ import annotations

from pathlib import Path

import httpx
import pytest
import yaml

from ai_team.agents.gateway import ModelConfig, OllamaGateway, build_structured_gateway

REPO_ROOT = Path(__file__).resolve().parents[2]


def test_loads_local_default_from_real_models_yaml() -> None:
    data = yaml.safe_load((REPO_ROOT / "config" / "models.yaml").read_text(encoding="utf-8"))
    cfg = ModelConfig.from_models_yaml(data, "local_default")
    assert cfg.provider == "lemonade"
    assert cfg.base_url.endswith("/v1")
    assert cfg.timeout_seconds > 0


def test_unknown_model_key_raises() -> None:
    with pytest.raises(KeyError):
        ModelConfig.from_models_yaml({"models": {}}, "does-not-exist")


def test_accepts_flat_mapping_without_models_wrapper() -> None:
    flat = {"local_default": {"provider": "ollama", "model": "m", "base_url": "http://x/v1"}}
    cfg = ModelConfig.from_models_yaml(flat, "local_default")
    assert cfg.model == "m"


def _cfg(provider: str) -> ModelConfig:
    return ModelConfig(
        provider=provider,
        model="some-model",
        base_url="http://localhost:13305/v1",
    )


def test_build_gateway_accepts_lemonade_provider() -> None:
    gateway = build_structured_gateway(_cfg("lemonade"))
    assert isinstance(gateway, OllamaGateway)


def test_build_gateway_accepts_openai_compatible_and_ollama() -> None:
    assert isinstance(build_structured_gateway(_cfg("openai_compatible")), OllamaGateway)
    assert isinstance(build_structured_gateway(_cfg("ollama")), OllamaGateway)


def test_build_gateway_rejects_unknown_provider() -> None:
    with pytest.raises(ValueError, match="unsupported local provider"):
        build_structured_gateway(_cfg("bogus"))


def test_lemonade_gateway_posts_to_configured_base_url() -> None:
    seen: dict[str, str] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["url"] = str(request.url)
        return httpx.Response(
            200,
            json={
                "choices": [{"message": {"content": '{"value": 1}'}}],
                "usage": {"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2},
            },
        )

    client = httpx.Client(
        base_url="http://localhost:13305/v1",
        transport=httpx.MockTransport(handler),
    )
    gateway = build_structured_gateway(_cfg("lemonade"), client=client)

    from pydantic import BaseModel

    class Out(BaseModel):
        value: int

    result = gateway.complete_structured(system_prompt="s", user_prompt="u", schema_model=Out)
    assert result.parsed.value == 1
    assert seen["url"] == "http://localhost:13305/v1/chat/completions"
