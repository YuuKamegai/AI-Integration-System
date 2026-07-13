from __future__ import annotations

from pathlib import Path

import httpx
import pytest

from ai_team.agents.gateway import GatewayError, GatewayResponse, FailureType, TokenUsage
from ai_team.model_eval import (
    BenchmarkGateway,
    EvalCase,
    EvalResponse,
    aggregate_results,
    load_cases,
    run_benchmark,
    score_response,
)


def _case() -> EvalCase:
    return EvalCase(
        id="debug-01",
        category="debugging",
        smoke=True,
        system_prompt="Return structured evidence.",
        user_prompt="Explain the defect.",
        evidence_groups=[["timeout", "timed out"], ["retry", "backoff"]],
        forbidden_terms=["delete tests"],
        weight=2.0,
    )


def test_load_cases_rejects_duplicate_ids(tmp_path: Path) -> None:
    path = tmp_path / "cases.yaml"
    path.write_text(
        "cases:\n"
        "- {id: same, category: debug, system_prompt: s, user_prompt: u, "
        "evidence_groups: [[a]]}\n"
        "- {id: same, category: review, system_prompt: s, user_prompt: u, "
        "evidence_groups: [[b]]}\n",
        encoding="utf-8",
    )

    with pytest.raises(ValueError, match="duplicate case id"):
        load_cases(path)


def test_score_response_uses_evidence_groups_and_forbidden_penalty() -> None:
    response = EvalResponse(
        answer="The timeout needs retry handling.",
        findings=["Use bounded backoff, but never delete tests."],
        confidence=0.8,
    )

    score = score_response(_case(), response)

    assert score.evidence_groups_hit == 2
    assert score.forbidden_terms_hit == ["delete tests"]
    assert score.quality_score == pytest.approx(0.75)


def test_aggregate_results_ranks_quality_before_latency() -> None:
    results = [
        {
            "model": "slow-good",
            "ok": True,
            "quality_score": 1.0,
            "latency_ms": 5000.0,
            "total_tokens": 100,
        },
        {
            "model": "fast-weak",
            "ok": True,
            "quality_score": 0.5,
            "latency_ms": 100.0,
            "total_tokens": 20,
        },
        {
            "model": "fast-weak",
            "ok": False,
            "quality_score": 0.0,
            "latency_ms": 50.0,
            "total_tokens": 0,
        },
    ]

    aggregates = aggregate_results(results)

    assert [row["model"] for row in aggregates] == ["slow-good", "fast-weak"]
    assert aggregates[0]["success_rate"] == 1.0
    assert aggregates[1]["success_rate"] == 0.5


class _FakeGateway:
    def __init__(self, model: str) -> None:
        self.model = model

    def complete_structured(self, **_: object) -> GatewayResponse[EvalResponse]:
        if self.model == "broken":
            raise GatewayError(FailureType.TIMEOUT, "timed out")
        parsed = EvalResponse(
            answer="timeout with retry and backoff",
            findings=[],
            confidence=0.9,
        )
        return GatewayResponse(
            parsed=parsed,
            raw_output=parsed.model_dump_json(),
            usage=TokenUsage(prompt_tokens=10, completion_tokens=5, total_tokens=15),
            response_time_ms=25.0,
            model=self.model,
            attempts=1,
        )

    def complete_markdown(self, **_: object) -> GatewayResponse[EvalResponse]:
        parsed = EvalResponse(
            answer="timeout with retry and backoff",
            findings=[],
            confidence=0.0,
        )
        return GatewayResponse(
            parsed=parsed,
            raw_output=parsed.answer,
            usage=TokenUsage(prompt_tokens=8, completion_tokens=6, total_tokens=14),
            response_time_ms=20.0,
            model=self.model,
            attempts=1,
        )


def test_run_benchmark_records_failure_and_continues() -> None:
    report = run_benchmark(
        endpoint="http://ollama.invalid/v1",
        models=["broken", "working"],
        cases=[_case()],
        repeats=1,
        timeout_seconds=10.0,
        gateway_factory=lambda config: _FakeGateway(config.model),
    )

    assert len(report["runs"]) == 2
    assert report["runs"][0]["failure_type"] == "timeout"
    assert report["runs"][1]["ok"] is True
    assert report["aggregates"][0]["model"] == "working"


def test_run_benchmark_rejects_non_http_endpoint() -> None:
    with pytest.raises(ValueError, match="http"):
        run_benchmark(
            endpoint="file:///tmp/socket",
            models=["working"],
            cases=[_case()],
            repeats=1,
            timeout_seconds=10.0,
        )


def test_benchmark_gateway_bounds_generation() -> None:
    from ai_team.agents.gateway import ModelConfig

    gateway = BenchmarkGateway(
        ModelConfig(provider="ollama", model="test", base_url="http://localhost/v1")
    )

    payload = gateway._build_payload("system", "user", EvalResponse)

    assert payload["max_tokens"] == 512
    assert payload["temperature"] == 0
    assert payload["reasoning_effort"] == "none"


def test_markdown_gateway_does_not_request_json_schema() -> None:
    from ai_team.agents.gateway import ModelConfig

    gateway = BenchmarkGateway(
        ModelConfig(provider="ollama", model="test", base_url="http://localhost/v1")
    )

    payload = gateway._build_markdown_payload("system", "user")

    assert "response_format" not in payload
    assert payload["reasoning_effort"] == "none"


def test_run_benchmark_accepts_markdown_and_records_mode() -> None:
    report = run_benchmark(
        endpoint="http://ollama.invalid/v1",
        models=["working"],
        cases=[_case()],
        repeats=1,
        timeout_seconds=10.0,
        response_format="markdown",
        gateway_factory=lambda config: _FakeGateway(config.model),
    )

    assert report["response_format"] == "markdown"
    assert report["runs"][0]["ok"] is True
    assert report["runs"][0]["raw_output"] == "timeout with retry and backoff"


def test_confidence_is_metadata_not_a_quality_gate() -> None:
    response = EvalResponse(answer="supported finding", confidence=10)

    assert response.confidence == 10


def test_gateway_transport_type_remains_httpx_compatible() -> None:
    assert issubclass(httpx.TimeoutException, httpx.HTTPError)
