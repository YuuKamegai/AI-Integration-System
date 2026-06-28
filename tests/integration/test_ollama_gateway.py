"""Slice 1 — Ollama Gateway integration tests against a mock Ollama server.

These exercise the OpenAI-compatible ``/chat/completions`` flow without a real
model, using ``httpx.MockTransport``. They cover every acceptance criterion:
valid response -> Pydantic object, bounded retries on timeout, schema mismatch is
never a success, raw output is audited, and no secrets leak into logs/audit.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import httpx
import pytest
from pydantic import BaseModel, ConfigDict

from ai_team.agents.gateway import (
    FailureType,
    GatewayError,
    ModelConfig,
    OllamaGateway,
)


class Echo(BaseModel):
    """Minimal structured-output schema used by the tests."""

    model_config = ConfigDict(extra="forbid")

    summary: str
    confidence: float


def make_config(**overrides: Any) -> ModelConfig:
    base: dict[str, Any] = {
        "provider": "ollama",
        "model": "test-model",
        "base_url": "http://ollama.test/v1",
        "timeout_seconds": 5,
        "max_context_tokens": 8000,
        "max_retries": 2,
        "retry_base_delay": 0.0,
    }
    base.update(overrides)
    return ModelConfig(**base)


def chat_body(content: str, usage: dict[str, int] | None = None) -> dict[str, Any]:
    return {
        "choices": [{"message": {"role": "assistant", "content": content}}],
        "usage": usage or {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15},
    }


def build_gateway(
    handler: httpx.MockTransport | Any,
    *,
    audit_log: Path | None = None,
    **cfg: Any,
) -> OllamaGateway:
    transport = httpx.MockTransport(handler)
    config = make_config(**cfg)
    client = httpx.Client(transport=transport, base_url=config.base_url)
    return OllamaGateway(config, client=client, audit_log=audit_log)


# --- happy path ----------------------------------------------------------------


def test_valid_response_returns_parsed_object() -> None:
    def handler(_request: httpx.Request) -> httpx.Response:
        content = json.dumps({"summary": "ok", "confidence": 0.5})
        return httpx.Response(200, json=chat_body(content))

    gw = build_gateway(handler)
    resp = gw.complete_structured(
        system_prompt="be terse", user_prompt="do it", schema_model=Echo
    )

    assert isinstance(resp.parsed, Echo)
    assert resp.parsed.summary == "ok"
    assert resp.parsed.confidence == 0.5
    assert resp.usage.total_tokens == 15
    assert resp.usage.prompt_tokens == 10
    assert resp.attempts == 1
    assert resp.response_time_ms >= 0.0
    assert resp.model == "test-model"


def test_sends_system_and_user_prompts_with_json_schema() -> None:
    captured: dict[str, Any] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured["body"] = json.loads(request.content)
        content = json.dumps({"summary": "ok", "confidence": 0.1})
        return httpx.Response(200, json=chat_body(content))

    gw = build_gateway(handler)
    gw.complete_structured(system_prompt="SYS", user_prompt="USR", schema_model=Echo)

    messages = captured["body"]["messages"]
    assert messages[0] == {"role": "system", "content": "SYS"}
    assert messages[1] == {"role": "user", "content": "USR"}
    rf = captured["body"]["response_format"]
    assert rf["type"] == "json_schema"
    assert rf["json_schema"]["name"] == "Echo"
    assert "properties" in rf["json_schema"]["schema"]
    assert captured["body"]["stream"] is False
    assert captured["body"]["model"] == "test-model"


# --- failure classification ----------------------------------------------------


def test_schema_violation_is_not_success() -> None:
    def handler(_request: httpx.Request) -> httpx.Response:
        # valid JSON, but missing required ``confidence`` field
        return httpx.Response(200, json=chat_body(json.dumps({"summary": "ok"})))

    gw = build_gateway(handler)
    with pytest.raises(GatewayError) as exc:
        gw.complete_structured(system_prompt="s", user_prompt="u", schema_model=Echo)
    assert exc.value.failure_type is FailureType.SCHEMA_VIOLATION


def test_invalid_json_classified() -> None:
    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=chat_body("this is not json at all"))

    gw = build_gateway(handler)
    with pytest.raises(GatewayError) as exc:
        gw.complete_structured(system_prompt="s", user_prompt="u", schema_model=Echo)
    assert exc.value.failure_type is FailureType.INVALID_JSON


def test_json_repair_extracts_from_code_fence() -> None:
    def handler(_request: httpx.Request) -> httpx.Response:
        fenced = "```json\n{\"summary\": \"ok\", \"confidence\": 0.2}\n```"
        return httpx.Response(200, json=chat_body(fenced))

    gw = build_gateway(handler)
    resp = gw.complete_structured(system_prompt="s", user_prompt="u", schema_model=Echo)
    assert resp.parsed.confidence == 0.2


def test_empty_response_classified() -> None:
    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=chat_body("   "))

    gw = build_gateway(handler)
    with pytest.raises(GatewayError) as exc:
        gw.complete_structured(system_prompt="s", user_prompt="u", schema_model=Echo)
    assert exc.value.failure_type is FailureType.EMPTY_RESPONSE


def test_timeout_triggers_bounded_retries() -> None:
    calls = {"n": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        calls["n"] += 1
        raise httpx.TimeoutException("timed out", request=request)

    gw = build_gateway(handler, max_retries=2)
    with pytest.raises(GatewayError) as exc:
        gw.complete_structured(system_prompt="s", user_prompt="u", schema_model=Echo)
    assert exc.value.failure_type is FailureType.TIMEOUT
    assert calls["n"] == 3  # 1 initial + 2 retries


def test_connection_error_classified_and_retried() -> None:
    calls = {"n": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        calls["n"] += 1
        raise httpx.ConnectError("refused", request=request)

    gw = build_gateway(handler, max_retries=1)
    with pytest.raises(GatewayError) as exc:
        gw.complete_structured(system_prompt="s", user_prompt="u", schema_model=Echo)
    assert exc.value.failure_type is FailureType.CONNECTION_ERROR
    assert calls["n"] == 2


def test_model_not_found_not_retried() -> None:
    calls = {"n": 0}

    def handler(_request: httpx.Request) -> httpx.Response:
        calls["n"] += 1
        return httpx.Response(404, json={"error": {"message": "model 'x' not found"}})

    gw = build_gateway(handler, max_retries=2)
    with pytest.raises(GatewayError) as exc:
        gw.complete_structured(system_prompt="s", user_prompt="u", schema_model=Echo)
    assert exc.value.failure_type is FailureType.MODEL_NOT_FOUND
    assert calls["n"] == 1


def test_context_overflow_classified() -> None:
    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            400, json={"error": {"message": "this model's maximum context length is 8000"}}
        )

    gw = build_gateway(handler)
    with pytest.raises(GatewayError) as exc:
        gw.complete_structured(system_prompt="s", user_prompt="u", schema_model=Echo)
    assert exc.value.failure_type is FailureType.CONTEXT_OVERFLOW


def test_server_error_classified_as_internal() -> None:
    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(500, text="boom")

    gw = build_gateway(handler)
    with pytest.raises(GatewayError) as exc:
        gw.complete_structured(system_prompt="s", user_prompt="u", schema_model=Echo)
    assert exc.value.failure_type is FailureType.INTERNAL_ERROR


# --- auditing & secrets --------------------------------------------------------


def test_raw_output_written_to_audit_log_on_success(tmp_path: Path) -> None:
    audit = tmp_path / "audit.jsonl"

    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200, json=chat_body(json.dumps({"summary": "audit me", "confidence": 0.9}))
        )

    gw = build_gateway(handler, audit_log=audit)
    gw.complete_structured(system_prompt="s", user_prompt="u", schema_model=Echo)

    assert audit.exists()
    records = [json.loads(line) for line in audit.read_text(encoding="utf-8").splitlines()]
    assert any("audit me" in rec.get("raw_output", "") for rec in records)


def test_raw_output_audited_even_on_schema_violation(tmp_path: Path) -> None:
    audit = tmp_path / "audit.jsonl"

    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=chat_body(json.dumps({"summary": "no conf"})))

    gw = build_gateway(handler, audit_log=audit)
    with pytest.raises(GatewayError):
        gw.complete_structured(system_prompt="s", user_prompt="u", schema_model=Echo)

    assert audit.exists()
    text = audit.read_text(encoding="utf-8")
    assert "no conf" in text


def test_api_key_never_appears_in_audit_log(tmp_path: Path) -> None:
    audit = tmp_path / "audit.jsonl"
    secret = "sk-super-secret-key-123"
    captured: dict[str, Any] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured["auth"] = request.headers.get("authorization")
        return httpx.Response(
            200, json=chat_body(json.dumps({"summary": "ok", "confidence": 0.3}))
        )

    gw = build_gateway(handler, audit_log=audit, api_key=secret)
    gw.complete_structured(system_prompt="s", user_prompt="u", schema_model=Echo)

    # the key is used for the request...
    assert captured["auth"] == f"Bearer {secret}"
    # ...but must never be persisted to the audit log
    assert secret not in audit.read_text(encoding="utf-8")
