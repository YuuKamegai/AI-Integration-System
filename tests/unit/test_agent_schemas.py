from __future__ import annotations

import pytest
from pydantic import ValidationError

from ai_team.agents.schemas import (
    DiffReviewResult,
    ErrorCategory,
    RepoScoutResult,
    TestFailureSummary,
)


def test_repo_scout_result_fields() -> None:
    r = RepoScoutResult(
        summary="s", candidate_files=["src/app.py"], symbols=["main"],
        dependencies=["httpx"], unresolved_questions=[], confidence=0.7,
    )
    assert r.candidate_files == ["src/app.py"]


def test_test_failure_summary_enum() -> None:
    r = TestFailureSummary(
        summary="s", failing_tests=["tests/test_x.py::test_a"],
        error_category=ErrorCategory.ASSERTION, root_cause_candidates=["bad assert"],
        next_investigation=["check fixture"], confidence=0.5,
    )
    assert r.error_category is ErrorCategory.ASSERTION


def test_diff_review_result_fields() -> None:
    r = DiffReviewResult(
        summary="s", contract_violations=[], unnecessary_changes=[],
        security_concerns=["hardcoded token"], referenced_files=["a.py"], confidence=0.9,
    )
    assert r.security_concerns == ["hardcoded token"]


def test_confidence_out_of_range_rejected() -> None:
    with pytest.raises(ValidationError):
        RepoScoutResult(summary="s", confidence=1.5)


def test_extra_field_rejected() -> None:
    with pytest.raises(ValidationError):
        DiffReviewResult(summary="s", confidence=0.5, bogus="x")  # type: ignore[call-arg]
