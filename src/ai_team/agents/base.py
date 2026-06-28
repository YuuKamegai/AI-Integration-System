"""Slice 3 — read-only agent base class and fixed pipeline (plan §11, CLAUDE.md §2).

Every agent runs the same steps: deterministic gather -> input cap -> role prompt ->
structured gateway call -> file-existence post-verification -> eval record. The base
class owns verification and recording so an agent cannot skip them.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass
from pathlib import Path
from typing import ClassVar, Generic, Protocol, TypeVar, final

from pydantic import BaseModel

from ..domain.enums import Role
from .eval import compute_input_hash, record_run
from .gateway import GatewayResponse, TokenUsage
from .roles import load_role_prompt
from .settings import AgentSettings

T = TypeVar("T", bound=BaseModel)


class StructuredGateway(Protocol):
    """Subset of OllamaGateway the agents depend on (so tests can fake it)."""

    def complete_structured(
        self, *, system_prompt: str, user_prompt: str, schema_model: type[T]
    ) -> GatewayResponse[T]: ...


@dataclass
class AgentContext:
    """All possible read-only agent inputs; each agent reads only what it needs."""

    repo_root: Path | None = None
    objective: str = ""
    log_text: str | None = None
    diff_text: str | None = None


@dataclass(frozen=True)
class ReadOnlyOutcome(Generic[T]):
    """An agent's parsed result plus verification and telemetry."""

    result: T
    hallucinated_files: list[str]
    trustworthy: bool
    input_hash: str
    model: str
    attempts: int
    response_time_ms: float
    usage: TokenUsage


def cap_text(text: str, max_chars: int) -> str:
    """Truncate to ``max_chars`` keeping head and tail, with an explicit marker."""
    if len(text) <= max_chars:
        return text
    half = max(1, max_chars // 2)
    dropped = len(text) - 2 * half
    return f"{text[:half]}\n...[truncated {dropped} chars]...\n{text[-half:]}"


def chunk_text(text: str, chunk_chars: int) -> list[str]:
    """Split ``text`` into ``chunk_chars``-sized pieces."""
    if not text:
        return [""]
    return [text[i : i + chunk_chars] for i in range(0, len(text), chunk_chars)]


class ReadOnlyAgent(ABC, Generic[T]):
    """Base class for read-only agents."""

    role: ClassVar[Role]

    def __init__(
        self,
        gateway: StructuredGateway,
        settings: AgentSettings,
        roles_dir: Path,
        reports_dir: Path,
    ) -> None:
        self._gateway = gateway
        self._settings = settings
        self._roles_dir = roles_dir
        self._reports_dir = reports_dir

    @property
    def settings(self) -> AgentSettings:
        return self._settings

    @property
    @abstractmethod
    def schema_model(self) -> type[T]: ...

    @abstractmethod
    def gather(self, ctx: AgentContext) -> tuple[str, set[str]]:
        """Return ``(user_prompt_body, known_files)`` collected deterministically."""

    @abstractmethod
    def file_fields(self, result: T) -> list[str]:
        """Return the output paths to verify against the known-files set."""

    @final
    def run(self, ctx: AgentContext) -> ReadOnlyOutcome[T]:
        body, known = self.gather(ctx)
        body = cap_text(body, self._settings.max_input_chars)
        system_prompt = load_role_prompt(self.role, self._roles_dir)
        response = self._gateway.complete_structured(
            system_prompt=system_prompt, user_prompt=body, schema_model=self.schema_model
        )
        hallucinated = self._verify(response.parsed, known, ctx.repo_root)
        input_hash = compute_input_hash(self.role, system_prompt, body)
        outcome = ReadOnlyOutcome(
            result=response.parsed,
            hallucinated_files=hallucinated,
            trustworthy=not hallucinated,
            input_hash=input_hash,
            model=response.model,
            attempts=response.attempts,
            response_time_ms=response.response_time_ms,
            usage=response.usage,
        )
        record_run(
            self._reports_dir,
            self.role,
            input_hash,
            {
                "model": outcome.model,
                "confidence": response.parsed.model_dump().get("confidence"),
                "hallucinated_files": hallucinated,
                "trustworthy": outcome.trustworthy,
                "response_time_ms": outcome.response_time_ms,
                "usage": outcome.usage.model_dump(),
                "result": response.parsed.model_dump(mode="json"),
            },
        )
        return outcome

    def _verify(self, result: T, known: set[str], repo_root: Path | None) -> list[str]:
        norm_known = {k.replace("\\", "/") for k in known}
        hallucinated: list[str] = []
        for raw in self.file_fields(result):
            norm = raw.replace("\\", "/")
            if norm in norm_known:
                continue
            if repo_root is not None and (repo_root / norm).exists():
                continue
            hallucinated.append(raw)
        return hallucinated
