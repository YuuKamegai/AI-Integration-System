from __future__ import annotations

from typing import Any

import pytest
from pydantic import BaseModel

from ai_team.agents.gateway import (
    FallbackGateway,
    FailureType,
    GatewayError,
    GatewayResponse,
    TokenUsage,
)


class Result(BaseModel):
    value: str


class StubGateway:
    def __init__(
        self,
        model: str,
        *,
        failure: FailureType | None = None,
        usage: TokenUsage | None = None,
    ) -> None:
        self.model = model
        self.failure = failure
        self.usage = usage or TokenUsage()
        self.calls = 0

    def complete_structured(self, **_: Any) -> GatewayResponse[Result]:
        self.calls += 1
        if self.failure is not None:
            raise GatewayError(
                self.failure,
                "failed",
                model=self.model,
                usage=self.usage,
                duration_ms=12.5,
                attempts=2,
            )
        return GatewayResponse(
            parsed=Result(value="ok"),
            raw_output='{"value":"ok"}',
            usage=self.usage,
            response_time_ms=8.0,
            model=self.model,
            attempts=1,
        )


def test_primary_success_does_not_call_fallback() -> None:
    primary = StubGateway("primary", usage=TokenUsage(total_tokens=10))
    fallback = StubGateway("fallback")
    gateway = FallbackGateway([primary, fallback])

    response = gateway.complete_structured(
        system_prompt="system", user_prompt="user", schema_model=Result
    )

    assert response.model == "primary"
    assert response.attempts == 1
    assert primary.calls == 1
    assert fallback.calls == 0
    assert [row.model for row in gateway.attempt_telemetry] == ["primary"]
    assert gateway.attempt_telemetry[0].success is True


@pytest.mark.parametrize(
    "failure",
    [
        FailureType.CONNECTION_ERROR,
        FailureType.TIMEOUT,
        FailureType.MODEL_NOT_FOUND,
        FailureType.INVALID_JSON,
        FailureType.SCHEMA_VIOLATION,
        FailureType.EMPTY_RESPONSE,
        FailureType.CONTEXT_OVERFLOW,
        FailureType.INTERNAL_ERROR,
    ],
)
def test_eligible_failure_calls_fallback_and_preserves_attempt_telemetry(
    failure: FailureType,
) -> None:
    primary = StubGateway("primary", failure=failure, usage=TokenUsage(total_tokens=7))
    fallback = StubGateway("fallback", usage=TokenUsage(total_tokens=11))
    gateway = FallbackGateway([primary, fallback])

    response = gateway.complete_structured(
        system_prompt="system", user_prompt="user", schema_model=Result
    )

    assert response.model == "fallback"
    assert response.attempts == 1
    assert response.response_time_ms == 8.0
    assert response.usage.total_tokens == 11
    assert [row.model for row in gateway.attempt_telemetry] == ["primary", "fallback"]
    assert gateway.attempt_telemetry[0].failure_type is failure
    assert gateway.attempt_telemetry[0].request_attempts == 2
    assert gateway.attempt_telemetry[1].success is True


def test_last_failure_is_raised_with_all_attempts_available() -> None:
    primary = StubGateway("primary", failure=FailureType.INVALID_JSON)
    fallback = StubGateway("fallback", failure=FailureType.SCHEMA_VIOLATION)
    gateway = FallbackGateway([primary, fallback])

    with pytest.raises(GatewayError) as exc:
        gateway.complete_structured(
            system_prompt="system", user_prompt="user", schema_model=Result
        )

    assert exc.value.failure_type is FailureType.SCHEMA_VIOLATION
    assert [row.model for row in gateway.attempt_telemetry] == ["primary", "fallback"]


def test_requires_at_least_one_gateway() -> None:
    with pytest.raises(ValueError, match="at least one"):
        FallbackGateway([])
