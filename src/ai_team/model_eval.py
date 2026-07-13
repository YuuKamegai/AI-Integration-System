"""Deterministic benchmark runner for OpenAI-compatible Ollama coding models."""

from __future__ import annotations

import argparse
import json
import statistics
import time
from collections.abc import Callable, Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal, Protocol
from urllib.parse import urlparse

import yaml
from pydantic import BaseModel, Field, field_validator

from .agents.gateway import (
    FailureType,
    GatewayError,
    GatewayResponse,
    ModelConfig,
    OllamaGateway,
    TokenUsage,
)


class EvalCase(BaseModel):
    """One versioned, repository-shaped benchmark case."""

    id: str
    category: str
    smoke: bool = False
    system_prompt: str
    user_prompt: str
    evidence_groups: list[list[str]] = Field(min_length=1)
    forbidden_terms: list[str] = Field(default_factory=list)
    weight: float = Field(default=1.0, gt=0)

    @field_validator("evidence_groups")
    @classmethod
    def groups_must_not_be_empty(cls, groups: list[list[str]]) -> list[list[str]]:
        if any(not group or any(not term.strip() for term in group) for group in groups):
            raise ValueError("evidence groups and terms must not be empty")
        return groups


class EvalResponse(BaseModel):
    """Strict response shape shared by all candidates."""

    answer: str = Field(min_length=1)
    findings: list[str] = Field(default_factory=list)
    confidence: float


class CaseScore(BaseModel):
    evidence_groups_hit: int
    evidence_groups_total: int
    forbidden_terms_hit: list[str]
    quality_score: float


class StructuredGateway(Protocol):
    def complete_structured(
        self,
        *,
        system_prompt: str,
        user_prompt: str,
        schema_model: type[EvalResponse],
    ) -> GatewayResponse[EvalResponse]: ...

    def complete_markdown(
        self, *, system_prompt: str, user_prompt: str
    ) -> GatewayResponse[EvalResponse]: ...


GatewayFactory = Callable[[ModelConfig], StructuredGateway]


class BenchmarkGateway(OllamaGateway):
    """Gateway variant that bounds generation for fair, observable evaluation."""

    def _build_payload(
        self, system_prompt: str, user_prompt: str, schema_model: type[BaseModel]
    ) -> dict[str, Any]:
        payload = super()._build_payload(system_prompt, user_prompt, schema_model)
        payload["max_tokens"] = 512
        payload["temperature"] = 0
        payload["reasoning_effort"] = "none"
        return payload

    def _build_markdown_payload(self, system_prompt: str, user_prompt: str) -> dict[str, Any]:
        return {
            "model": self._config.model,
            "messages": [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_prompt},
            ],
            "stream": False,
            "max_tokens": 512,
            "temperature": 0,
            "reasoning_effort": "none",
        }

    def complete_markdown(
        self, *, system_prompt: str, user_prompt: str
    ) -> GatewayResponse[EvalResponse]:
        """Return unconstrained Markdown text wrapped for deterministic scoring."""
        payload = self._build_markdown_payload(system_prompt, user_prompt)
        started = time.perf_counter()
        response, attempts = self._post_with_retry(payload)
        elapsed_ms = (time.perf_counter() - started) * 1000.0
        raw_output = self._extract_content(response)
        if not raw_output.strip():
            raise GatewayError(FailureType.EMPTY_RESPONSE, "empty content", raw_output=raw_output)
        usage = TokenUsage.from_payload(self._extract_usage(response))
        return GatewayResponse(
            parsed=EvalResponse(answer=raw_output, findings=[], confidence=0.0),
            raw_output=raw_output,
            usage=usage,
            response_time_ms=elapsed_ms,
            model=self._config.model,
            attempts=attempts,
        )


def load_cases(path: Path) -> list[EvalCase]:
    """Load and validate benchmark cases, rejecting ambiguous duplicate IDs."""
    payload = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    raw_cases = payload.get("cases") if isinstance(payload, dict) else None
    if not isinstance(raw_cases, list) or not raw_cases:
        raise ValueError("case file must contain a non-empty 'cases' list")
    cases = [EvalCase.model_validate(item) for item in raw_cases]
    seen: set[str] = set()
    duplicates: set[str] = set()
    for case in cases:
        if case.id in seen:
            duplicates.add(case.id)
        seen.add(case.id)
    if duplicates:
        raise ValueError(f"duplicate case id: {', '.join(sorted(duplicates))}")
    return cases


def score_response(case: EvalCase, response: EvalResponse) -> CaseScore:
    """Score explicit evidence coverage and penalize forbidden unsafe claims."""
    text = "\n".join([response.answer, *response.findings]).casefold()
    hits = sum(
        1
        for group in case.evidence_groups
        if any(candidate.casefold() in text for candidate in group)
    )
    forbidden = [term for term in case.forbidden_terms if term.casefold() in text]
    coverage = hits / len(case.evidence_groups)
    penalty = min(1.0, 0.25 * len(forbidden))
    return CaseScore(
        evidence_groups_hit=hits,
        evidence_groups_total=len(case.evidence_groups),
        forbidden_terms_hit=forbidden,
        quality_score=max(0.0, coverage - penalty),
    )


def aggregate_results(results: Sequence[dict[str, Any]]) -> list[dict[str, Any]]:
    """Aggregate by model and sort by quality, reliability, then latency."""
    models = sorted({str(row["model"]) for row in results})
    aggregates: list[dict[str, Any]] = []
    for model in models:
        rows = [row for row in results if row["model"] == model]
        successful = [row for row in rows if row.get("ok")]
        weights = [float(row.get("weight", 1.0)) for row in rows]
        weighted_quality = sum(
            float(row.get("quality_score", 0.0)) * weight
            for row, weight in zip(rows, weights, strict=True)
        ) / sum(weights)
        latencies = [float(row["latency_ms"]) for row in successful]
        aggregates.append(
            {
                "model": model,
                "runs": len(rows),
                "successful_runs": len(successful),
                "success_rate": len(successful) / len(rows),
                "quality_score": weighted_quality,
                "median_latency_ms": statistics.median(latencies) if latencies else None,
                "total_tokens": sum(int(row.get("total_tokens", 0)) for row in rows),
            }
        )
    return sorted(
        aggregates,
        key=lambda row: (
            -float(row["quality_score"]),
            -float(row["success_rate"]),
            float(row["median_latency_ms"] or float("inf")),
        ),
    )


def _default_gateway_factory(config: ModelConfig) -> StructuredGateway:
    return BenchmarkGateway(config)


def _validate_endpoint(endpoint: str) -> str:
    parsed = urlparse(endpoint)
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        raise ValueError("endpoint must be an http or https URL")
    return endpoint.rstrip("/") if parsed.path.rstrip("/").endswith("/v1") else endpoint.rstrip("/") + "/v1"


def run_benchmark(
    *,
    endpoint: str,
    models: Sequence[str],
    cases: Sequence[EvalCase],
    repeats: int,
    timeout_seconds: float,
    response_format: Literal["json", "markdown"] = "json",
    gateway_factory: GatewayFactory = _default_gateway_factory,
    progress: Callable[[str], None] | None = None,
) -> dict[str, Any]:
    """Run models sequentially; isolate and record every model/case failure."""
    if not models:
        raise ValueError("at least one model is required")
    if not cases:
        raise ValueError("at least one case is required")
    if repeats < 1:
        raise ValueError("repeats must be at least 1")
    if response_format not in {"json", "markdown"}:
        raise ValueError("response_format must be 'json' or 'markdown'")
    base_url = _validate_endpoint(endpoint)
    started_at = datetime.now(UTC)
    runs: list[dict[str, Any]] = []
    for model in models:
        config = ModelConfig(
            provider="ollama",
            model=model,
            base_url=base_url,
            timeout_seconds=timeout_seconds,
            max_retries=0,
        )
        gateway = gateway_factory(config)
        for case in cases:
            for repeat in range(1, repeats + 1):
                common = {
                    "model": model,
                    "case_id": case.id,
                    "category": case.category,
                    "repeat": repeat,
                    "weight": case.weight,
                }
                if progress is not None:
                    progress(f"START model={model} case={case.id} repeat={repeat}")
                run_started = time.perf_counter()
                try:
                    if response_format == "markdown":
                        response = gateway.complete_markdown(
                            system_prompt=case.system_prompt
                            + "\nMarkdown is allowed. Keep the answer concise.",
                            user_prompt=case.user_prompt,
                        )
                    else:
                        response = gateway.complete_structured(
                            system_prompt=case.system_prompt,
                            user_prompt=case.user_prompt,
                            schema_model=EvalResponse,
                        )
                    score = score_response(case, response.parsed)
                    runs.append(
                        {
                            **common,
                            "ok": True,
                            "failure_type": None,
                            "error": None,
                            "latency_ms": response.response_time_ms,
                            "prompt_tokens": response.usage.prompt_tokens,
                            "completion_tokens": response.usage.completion_tokens,
                            "total_tokens": response.usage.total_tokens,
                            **score.model_dump(),
                            "response": response.parsed.model_dump(),
                            "raw_output": response.raw_output,
                        }
                    )
                    if progress is not None:
                        progress(
                            f"OK model={model} case={case.id} "
                            f"latency_ms={response.response_time_ms:.0f}"
                        )
                except GatewayError as exc:
                    elapsed_ms = (time.perf_counter() - run_started) * 1000.0
                    runs.append(
                        {
                            **common,
                            "ok": False,
                            "failure_type": exc.failure_type.value,
                            "error": str(exc),
                            "latency_ms": elapsed_ms,
                            "total_tokens": 0,
                            "quality_score": 0.0,
                            "raw_output": exc.raw_output,
                        }
                    )
                    if progress is not None:
                        progress(
                            f"FAIL model={model} case={case.id} "
                            f"type={exc.failure_type.value} latency_ms={elapsed_ms:.0f}"
                        )
    finished_at = datetime.now(UTC)
    return {
        "schema_version": 1,
        "started_at": started_at.isoformat(),
        "finished_at": finished_at.isoformat(),
        "endpoint": base_url,
        "models": list(models),
        "case_ids": [case.id for case in cases],
        "repeats": repeats,
        "timeout_seconds": timeout_seconds,
        "response_format": response_format,
        "runs": runs,
        "aggregates": aggregate_results(runs),
    }


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--endpoint", required=True)
    parser.add_argument("--models", nargs="+", required=True)
    parser.add_argument("--cases", type=Path, default=Path("config/model_evaluation_cases.yaml"))
    parser.add_argument("--repeats", type=int, default=1)
    parser.add_argument("--timeout", type=float, default=300.0)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--smoke-only", action="store_true")
    parser.add_argument("--response-format", choices=("json", "markdown"), default="json")
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    cases = load_cases(args.cases)
    if args.smoke_only:
        cases = [case for case in cases if case.smoke]
    report = run_benchmark(
        endpoint=args.endpoint,
        models=args.models,
        cases=cases,
        repeats=args.repeats,
        timeout_seconds=args.timeout,
        response_format=args.response_format,
        progress=lambda message: print(message, flush=True),
    )
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(report["aggregates"], ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
