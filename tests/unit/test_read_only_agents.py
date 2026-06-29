from __future__ import annotations

import hashlib
from pathlib import Path
from typing import Any

import pytest
from pydantic import BaseModel

from ai_team.agents.base import AgentContext
from ai_team.agents.gateway import GatewayResponse, TokenUsage
from ai_team.agents.read_only import (
    LogAnalyst,
    Reviewer,
    RepositoryScout,
    build_agent,
)
from ai_team.agents.schemas import (
    DiffReviewResult,
    ErrorCategory,
    RepoScoutResult,
    TestFailureSummary,
)
from ai_team.agents.settings import AgentSettings
from ai_team.domain.enums import Role

_ROLES = Path("config/roles")


class FakeGateway:
    def __init__(self, parsed: BaseModel) -> None:
        self._parsed = parsed
        self.last_user_prompt: str | None = None

    def complete_structured(self, *, system_prompt: str, user_prompt: str, schema_model: type[Any]) -> GatewayResponse[Any]:
        self.last_user_prompt = user_prompt
        return GatewayResponse(
            parsed=self._parsed, raw_output="{}", usage=TokenUsage(),
            response_time_ms=1.0, model="fake", attempts=1,
        )


def _tree_digest(root: Path) -> str:
    h = hashlib.sha256()
    for p in sorted(root.rglob("*")):
        h.update(str(p.relative_to(root)).encode())
        if p.is_file():
            h.update(p.read_bytes())
    return h.hexdigest()


def test_scout_candidates_exist_and_trustworthy(tmp_path: Path) -> None:
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "app.py").write_text("x", encoding="utf-8")
    gw = FakeGateway(RepoScoutResult(summary="s", candidate_files=["src/app.py"], confidence=0.6))
    agent = RepositoryScout(gw, AgentSettings(), _ROLES, tmp_path / "reports")
    outcome = agent.run(AgentContext(repo_root=tmp_path, objective="find app"))
    assert outcome.trustworthy is True
    assert outcome.hallucinated_files == []


def test_scout_detects_hallucinated_candidate(tmp_path: Path) -> None:
    (tmp_path / "real.py").write_text("x", encoding="utf-8")
    gw = FakeGateway(RepoScoutResult(summary="s", candidate_files=["ghost.py"], confidence=0.6))
    agent = RepositoryScout(gw, AgentSettings(), _ROLES, tmp_path / "reports")
    outcome = agent.run(AgentContext(repo_root=tmp_path, objective="x"))
    assert outcome.hallucinated_files == ["ghost.py"]
    assert outcome.trustworthy is False


def test_agents_do_not_write_target_tree(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "a.py").write_text("x", encoding="utf-8")
    before = _tree_digest(repo)
    gw = FakeGateway(RepoScoutResult(summary="s", candidate_files=["a.py"], confidence=0.6))
    agent = RepositoryScout(gw, AgentSettings(), _ROLES, tmp_path / "reports")
    agent.run(AgentContext(repo_root=repo, objective="x"))
    assert _tree_digest(repo) == before  # repo tree untouched


def test_log_analyst_returns_summary_not_full_log(tmp_path: Path) -> None:
    full_log = "FAILED tests/test_x.py::test_a\n" + ("noise line\n" * 500)
    parsed = TestFailureSummary(
        summary="one test failed on assertion",
        failing_tests=["tests/test_x.py::test_a"],
        error_category=ErrorCategory.ASSERTION, confidence=0.5,
    )
    gw = FakeGateway(parsed)
    agent = LogAnalyst(gw, AgentSettings(), _ROLES, tmp_path / "reports")
    outcome = agent.run(AgentContext(log_text=full_log))
    assert "noise line" not in outcome.result.summary
    assert outcome.result.failing_tests == ["tests/test_x.py::test_a"]
    assert outcome.trustworthy is True  # path appears in the log


def test_log_analyst_flags_test_path_absent_from_log(tmp_path: Path) -> None:
    gw = FakeGateway(TestFailureSummary(
        summary="s", failing_tests=["tests/not_in_log.py::test_z"],
        error_category=ErrorCategory.UNKNOWN, confidence=0.3,
    ))
    agent = LogAnalyst(gw, AgentSettings(), _ROLES, tmp_path / "reports")
    outcome = agent.run(AgentContext(log_text="FAILED tests/test_x.py::test_a"))
    assert outcome.hallucinated_files == ["tests/not_in_log.py::test_z"]


def test_reviewer_referenced_files_subset_of_diff(tmp_path: Path) -> None:
    diff = (
        "--- a/src/app.py\n+++ b/src/app.py\n@@ -1 +1 @@\n-old\n+new\n"
    )
    gw = FakeGateway(DiffReviewResult(summary="s", referenced_files=["src/app.py"], confidence=0.7))
    agent = Reviewer(gw, AgentSettings(), _ROLES, tmp_path / "reports")
    outcome = agent.run(AgentContext(diff_text=diff))
    assert outcome.trustworthy is True


def test_reviewer_detects_file_not_in_diff(tmp_path: Path) -> None:
    diff = "--- a/src/app.py\n+++ b/src/app.py\n@@ -1 +1 @@\n-old\n+new\n"
    gw = FakeGateway(DiffReviewResult(summary="s", referenced_files=["src/other.py"], confidence=0.7))
    agent = Reviewer(gw, AgentSettings(), _ROLES, tmp_path / "reports")
    outcome = agent.run(AgentContext(diff_text=diff))
    assert outcome.hallucinated_files == ["src/other.py"]
    assert outcome.trustworthy is False


def test_build_agent_maps_roles(tmp_path: Path) -> None:
    gw = FakeGateway(RepoScoutResult(summary="s", confidence=0.1))
    assert isinstance(build_agent(Role.REPOSITORY_SCOUT, gw, AgentSettings(), _ROLES, tmp_path), RepositoryScout)
    assert isinstance(build_agent(Role.LOG_ANALYST, gw, AgentSettings(), _ROLES, tmp_path), LogAnalyst)
    assert isinstance(build_agent(Role.REVIEWER, gw, AgentSettings(), _ROLES, tmp_path), Reviewer)


def test_build_agent_rejects_non_readonly_role(tmp_path: Path) -> None:
    gw = FakeGateway(RepoScoutResult(summary="s", confidence=0.1))
    with pytest.raises(ValueError):
        build_agent(Role.IMPLEMENTER, gw, AgentSettings(), _ROLES, tmp_path)
