# tests/unit/test_read_only_base.py
from __future__ import annotations

from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field

from ai_team.agents.base import (
    AgentContext,
    ReadOnlyAgent,
    ReadOnlyOutcome,
    cap_text,
    chunk_text,
)
from ai_team.agents.gateway import GatewayResponse, TokenUsage
from ai_team.agents.settings import AgentSettings
from ai_team.domain.enums import Role


class _Out(BaseModel):
    model_config = ConfigDict(extra="forbid")

    summary: str
    files: list[str] = Field(default_factory=list)
    confidence: float = Field(ge=0.0, le=1.0)


class FakeGateway:
    """Returns a canned parsed object; records the prompts it was given."""

    def __init__(self, parsed: _Out) -> None:
        self._parsed = parsed
        self.last_user_prompt: str | None = None

    def complete_structured(self, *, system_prompt: str, user_prompt: str, schema_model: type[_Out]) -> GatewayResponse[_Out]:
        self.last_user_prompt = user_prompt
        return GatewayResponse(
            parsed=self._parsed, raw_output="{}", usage=TokenUsage(),
            response_time_ms=1.0, model="fake-model", attempts=1,
        )


class _DummyAgent(ReadOnlyAgent[_Out]):
    role = Role.REPOSITORY_SCOUT

    @property
    def schema_model(self) -> type[_Out]:
        return _Out

    def gather(self, ctx: AgentContext) -> tuple[str, set[str]]:
        return ctx.objective, {"real.py"}

    def file_fields(self, result: _Out) -> list[str]:
        return list(result.files)


def test_cap_text_truncates_with_marker() -> None:
    capped = cap_text("a" * 100, 20)
    assert "truncated" in capped
    assert len(capped) < 100


def test_cap_text_passthrough_when_small() -> None:
    assert cap_text("short", 100) == "short"


def test_chunk_text_splits() -> None:
    assert chunk_text("abcdef", 2) == ["ab", "cd", "ef"]


def test_run_trustworthy_when_files_known(tmp_path: Path) -> None:
    gw = FakeGateway(_Out(summary="s", files=["real.py"], confidence=0.5))
    agent = _DummyAgent(gw, AgentSettings(), Path("config/roles"), tmp_path)
    outcome = agent.run(AgentContext(objective="do x"))
    assert isinstance(outcome, ReadOnlyOutcome)
    assert outcome.trustworthy is True
    assert outcome.hallucinated_files == []
    assert outcome.model == "fake-model"


def test_run_flags_hallucinated_files(tmp_path: Path) -> None:
    gw = FakeGateway(_Out(summary="s", files=["real.py", "ghost.py"], confidence=0.5))
    agent = _DummyAgent(gw, AgentSettings(), Path("config/roles"), tmp_path)
    outcome = agent.run(AgentContext(objective="do x"))
    assert outcome.hallucinated_files == ["ghost.py"]
    assert outcome.trustworthy is False


def test_run_records_eval(tmp_path: Path) -> None:
    from ai_team.agents.eval import read_eval_runs

    gw = FakeGateway(_Out(summary="s", files=["real.py"], confidence=0.5))
    agent = _DummyAgent(gw, AgentSettings(), Path("config/roles"), tmp_path)
    outcome = agent.run(AgentContext(objective="do x"))
    runs = read_eval_runs(tmp_path, Role.REPOSITORY_SCOUT, outcome.input_hash)
    assert len(runs) == 1
    assert runs[0]["confidence"] == 0.5


def test_run_caps_input_before_gateway(tmp_path: Path) -> None:
    gw = FakeGateway(_Out(summary="s", files=["real.py"], confidence=0.5))
    agent = _DummyAgent(gw, AgentSettings(max_input_chars=10), Path("config/roles"), tmp_path)
    agent.run(AgentContext(objective="x" * 100))
    assert gw.last_user_prompt is not None
    assert len(gw.last_user_prompt) <= 60  # capped (10) + truncation marker


class _WindowsPathAgent(ReadOnlyAgent[_Out]):
    """Agent whose gather() returns a backslash-separated known-file set (Windows style)."""

    role = Role.REPOSITORY_SCOUT

    @property
    def schema_model(self) -> type[_Out]:
        return _Out

    def gather(self, ctx: AgentContext) -> tuple[str, set[str]]:
        # known set uses Windows-style backslash separators
        return ctx.objective, {"src\\app.py"}

    def file_fields(self, result: _Out) -> list[str]:
        return list(result.files)


def test_verify_windows_backslash_known_matches_forward_slash_output(tmp_path: Path) -> None:
    """Backslash path in known set must match the same path returned with forward slashes."""
    gw = FakeGateway(_Out(summary="s", files=["src/app.py"], confidence=0.5))
    agent = _WindowsPathAgent(gw, AgentSettings(), Path("config/roles"), tmp_path)
    outcome = agent.run(AgentContext(objective="scan"))
    assert outcome.hallucinated_files == []
    assert outcome.trustworthy is True
