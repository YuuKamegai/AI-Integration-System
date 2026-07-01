"""Slice 1 — Ollama Gateway.

Sends structured requests to an Ollama OpenAI-compatible endpoint and returns a
validated Pydantic object. Owns: prompt separation, JSON-Schema structured output,
timeout + bounded exponential-backoff retry, response validation with a JSON-repair
fallback, token/latency accounting, deterministic failure classification, and an
audit log of raw model output.

Design notes (per CLAUDE.md):
- An LLM "success" is never trusted: a schema mismatch raises, it is not a result.
- Model name / base_url / timeouts come from config, never hardcoded.
- Secrets (API keys) are used for the request but never written to the audit log.
"""

from __future__ import annotations

import json
import re
import time
from dataclasses import dataclass
from enum import Enum
from pathlib import Path
from typing import Any, Generic, TypeVar

import httpx
import structlog
from pydantic import BaseModel, SecretStr, ValidationError

_log = structlog.get_logger("ai_team.agents.gateway")

T = TypeVar("T", bound=BaseModel)

_CHAT_COMPLETIONS_PATH = "/chat/completions"
_CONTEXT_OVERFLOW_HINTS = (
    "context length",
    "context window",
    "maximum context",
    "too long",
    "too many tokens",
    "reduce the length",
)


class FailureType(str, Enum):
    """Deterministic classification of a gateway failure (plan §9)."""

    CONNECTION_ERROR = "connection_error"
    TIMEOUT = "timeout"
    MODEL_NOT_FOUND = "model_not_found"
    INVALID_JSON = "invalid_json"
    SCHEMA_VIOLATION = "schema_violation"
    EMPTY_RESPONSE = "empty_response"
    CONTEXT_OVERFLOW = "context_overflow"
    INTERNAL_ERROR = "internal_error"


class GatewayError(Exception):
    """Raised for any non-success gateway outcome, carrying a classification.

    ``raw_output`` holds the model's raw text when one was received, so callers
    (and the audit log) can inspect what the model actually produced.
    """

    def __init__(
        self,
        failure_type: FailureType,
        message: str,
        *,
        raw_output: str | None = None,
    ) -> None:
        super().__init__(f"{failure_type.value}: {message}")
        self.failure_type = failure_type
        self.raw_output = raw_output


class ModelConfig(BaseModel):
    """Connection + retry settings for one model. Sourced from ``config/models.yaml``."""

    provider: str
    model: str
    base_url: str
    timeout_seconds: float = 180.0
    max_context_tokens: int = 16000
    max_retries: int = 2
    retry_base_delay: float = 0.5
    api_key: SecretStr | None = None

    @classmethod
    def from_models_yaml(cls, models_section: dict[str, Any], key: str = "local_default") -> ModelConfig:
        """Build from the parsed ``models.yaml`` mapping (the ``models:`` sub-tree)."""
        models = models_section.get("models", models_section)
        if key not in models:
            raise KeyError(f"model '{key}' not found in models config")
        return cls.model_validate(models[key])


class TokenUsage(BaseModel):
    """Token accounting reported by the model server."""

    prompt_tokens: int = 0
    completion_tokens: int = 0
    total_tokens: int = 0

    @classmethod
    def from_payload(cls, usage: dict[str, Any] | None) -> TokenUsage:
        if not usage:
            return cls()
        return cls(
            prompt_tokens=int(usage.get("prompt_tokens", 0)),
            completion_tokens=int(usage.get("completion_tokens", 0)),
            total_tokens=int(usage.get("total_tokens", 0)),
        )


@dataclass(frozen=True)
class GatewayResponse(Generic[T]):
    """A validated structured response plus telemetry."""

    parsed: T
    raw_output: str
    usage: TokenUsage
    response_time_ms: float
    model: str
    attempts: int


def _json_schema_for(model: type[BaseModel]) -> dict[str, Any]:
    return model.model_json_schema()


def _repair_json(text: str) -> str | None:
    """Best-effort recovery of a JSON object embedded in model output.

    Strips Markdown code fences and extracts the outermost ``{...}`` span. Returns
    ``None`` when nothing object-shaped is present.
    """
    stripped = text.strip()
    fence = re.search(r"```(?:json)?\s*(.*?)```", stripped, re.DOTALL)
    if fence:
        stripped = fence.group(1).strip()
    start = stripped.find("{")
    end = stripped.rfind("}")
    if start == -1 or end == -1 or end <= start:
        return None
    return stripped[start : end + 1]


class OllamaGateway:
    """Structured-output client for an Ollama OpenAI-compatible server."""

    def __init__(
        self,
        config: ModelConfig,
        *,
        client: httpx.Client | None = None,
        audit_log: Path | None = None,
        sleep: Any = time.sleep,
    ) -> None:
        self._config = config
        self._client = client or httpx.Client(
            base_url=config.base_url, timeout=config.timeout_seconds
        )
        self._audit_log = audit_log
        self._sleep = sleep

    # -- public API ------------------------------------------------------------

    def complete_structured(
        self,
        *,
        system_prompt: str,
        user_prompt: str,
        schema_model: type[T],
    ) -> GatewayResponse[T]:
        """Request a JSON object matching ``schema_model`` and validate it.

        Raises ``GatewayError`` (never returns) on any failure, including a schema
        mismatch — a malformed result is never reported as success.
        """
        payload = self._build_payload(system_prompt, user_prompt, schema_model)
        started = time.perf_counter()
        response, attempts = self._post_with_retry(payload)
        elapsed_ms = (time.perf_counter() - started) * 1000.0

        raw_output = self._extract_content(response)
        usage = TokenUsage.from_payload(self._extract_usage(response))

        try:
            parsed = self._parse_and_validate(raw_output, schema_model)
        except GatewayError as exc:
            self._audit(payload, raw_output=exc.raw_output or raw_output, attempts=attempts,
                        usage=usage, failure=exc.failure_type)
            raise

        self._audit(payload, raw_output=raw_output, attempts=attempts, usage=usage, failure=None)
        return GatewayResponse(
            parsed=parsed,
            raw_output=raw_output,
            usage=usage,
            response_time_ms=elapsed_ms,
            model=self._config.model,
            attempts=attempts,
        )

    # -- request construction --------------------------------------------------

    def _build_payload(
        self, system_prompt: str, user_prompt: str, schema_model: type[BaseModel]
    ) -> dict[str, Any]:
        return {
            "model": self._config.model,
            "messages": [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_prompt},
            ],
            "response_format": {
                "type": "json_schema",
                "json_schema": {
                    "name": schema_model.__name__,
                    "schema": _json_schema_for(schema_model),
                    "strict": True,
                },
            },
            "stream": False,
        }

    def _headers(self) -> dict[str, str]:
        headers = {"Content-Type": "application/json"}
        if self._config.api_key is not None:
            headers["Authorization"] = f"Bearer {self._config.api_key.get_secret_value()}"
        return headers

    # -- transport + retry -----------------------------------------------------

    def _post_with_retry(self, payload: dict[str, Any]) -> tuple[httpx.Response, int]:
        """POST with bounded exponential backoff on timeout/connection errors.

        HTTP error responses (4xx/5xx) are classified immediately and not retried.
        """
        delay = self._config.retry_base_delay
        attempt = 0
        last_failure: FailureType = FailureType.INTERNAL_ERROR
        last_message = ""
        while attempt < self._config.max_retries + 1:
            attempt += 1
            try:
                response = self._client.post(
                    _CHAT_COMPLETIONS_PATH, json=payload, headers=self._headers()
                )
            except httpx.TimeoutException as exc:
                last_failure, last_message = FailureType.TIMEOUT, str(exc)
            except httpx.ConnectError as exc:
                last_failure, last_message = FailureType.CONNECTION_ERROR, str(exc)
            except httpx.HTTPError as exc:  # other transport errors are not retried
                raise GatewayError(FailureType.CONNECTION_ERROR, str(exc)) from exc
            else:
                if response.status_code >= 400:
                    self._raise_for_http_error(response)
                return response, attempt

            if attempt <= self._config.max_retries:
                if delay > 0:
                    self._sleep(delay)
                delay *= 2

        raise GatewayError(last_failure, last_message or "request failed after retries")

    def _raise_for_http_error(self, response: httpx.Response) -> None:
        message = self._error_message(response)
        lowered = message.lower()
        status = response.status_code
        if status == 404:
            raise GatewayError(FailureType.MODEL_NOT_FOUND, message)
        if status == 400 and any(hint in lowered for hint in _CONTEXT_OVERFLOW_HINTS):
            raise GatewayError(FailureType.CONTEXT_OVERFLOW, message)
        raise GatewayError(FailureType.INTERNAL_ERROR, f"HTTP {status}: {message}")

    @staticmethod
    def _error_message(response: httpx.Response) -> str:
        try:
            body = response.json()
        except ValueError:
            return response.text
        if isinstance(body, dict):
            err = body.get("error")
            if isinstance(err, dict):
                return str(err.get("message", err))
            if err is not None:
                return str(err)
        return response.text

    # -- response parsing ------------------------------------------------------

    @staticmethod
    def _extract_content(response: httpx.Response) -> str:
        try:
            body = response.json()
        except ValueError as exc:
            raise GatewayError(FailureType.INTERNAL_ERROR, f"non-JSON body: {exc}") from exc
        choices = body.get("choices") if isinstance(body, dict) else None
        if not choices:
            raise GatewayError(FailureType.EMPTY_RESPONSE, "no choices in response")
        message = choices[0].get("message") or {}
        return str(message.get("content") or "")

    @staticmethod
    def _extract_usage(response: httpx.Response) -> dict[str, Any] | None:
        try:
            body = response.json()
        except ValueError:
            return None
        usage = body.get("usage") if isinstance(body, dict) else None
        return usage if isinstance(usage, dict) else None

    def _parse_and_validate(self, raw_output: str, schema_model: type[T]) -> T:
        if not raw_output.strip():
            raise GatewayError(FailureType.EMPTY_RESPONSE, "empty content", raw_output=raw_output)

        candidate = raw_output
        try:
            data = json.loads(candidate)
        except json.JSONDecodeError:
            repaired = _repair_json(raw_output)
            if repaired is None:
                raise GatewayError(
                    FailureType.INVALID_JSON, "content is not JSON", raw_output=raw_output
                ) from None
            try:
                data = json.loads(repaired)
            except json.JSONDecodeError as exc:
                raise GatewayError(
                    FailureType.INVALID_JSON, f"repair failed: {exc}", raw_output=raw_output
                ) from exc

        try:
            return schema_model.model_validate(data)
        except ValidationError as exc:
            raise GatewayError(
                FailureType.SCHEMA_VIOLATION, str(exc), raw_output=raw_output
            ) from exc

    # -- audit -----------------------------------------------------------------

    def _audit(
        self,
        payload: dict[str, Any],
        *,
        raw_output: str | None,
        attempts: int,
        usage: TokenUsage,
        failure: FailureType | None,
    ) -> None:
        """Append a raw-output audit record. Never writes secrets (no headers)."""
        record = {
            "ts": time.time(),
            "model": self._config.model,
            "attempts": attempts,
            "usage": usage.model_dump(),
            "failure": failure.value if failure else None,
            "raw_output": raw_output,
        }
        _log.debug(
            "ollama_gateway_call",
            model=self._config.model,
            attempts=attempts,
            failure=failure.value if failure else None,
            total_tokens=usage.total_tokens,
        )
        if self._audit_log is None:
            return
        self._audit_log.parent.mkdir(parents=True, exist_ok=True)
        with self._audit_log.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(record, ensure_ascii=False) + "\n")


_SUPPORTED_LOCAL_PROVIDERS = frozenset({"ollama", "openai_compatible", "lemonade"})


def build_structured_gateway(
    config: ModelConfig,
    *,
    audit_log: Path | None = None,
    client: httpx.Client | None = None,
) -> OllamaGateway:
    """Build the OpenAI-compatible structured gateway for a local model.

    The gateway speaks the OpenAI ``/chat/completions`` API, so it works against
    any OpenAI-compatible local server (Ollama, AMD Lemonade, ...); only
    ``base_url``/``model`` differ. Unknown providers are rejected to catch
    config typos early.
    """
    if config.provider not in _SUPPORTED_LOCAL_PROVIDERS:
        raise ValueError(
            f"unsupported local provider {config.provider!r}; "
            f"expected one of {sorted(_SUPPORTED_LOCAL_PROVIDERS)}"
        )
    return OllamaGateway(config, audit_log=audit_log, client=client)
