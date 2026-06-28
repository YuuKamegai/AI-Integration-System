"""Slice 3 — structured result schemas for the read-only agents (plan §11)."""

from __future__ import annotations

from enum import Enum

from pydantic import BaseModel, ConfigDict, Field


class ErrorCategory(str, Enum):
    """Coarse classification of a dominant test failure."""

    ASSERTION = "assertion"
    IMPORT = "import"
    SYNTAX = "syntax"
    TIMEOUT = "timeout"
    FIXTURE = "fixture"
    DEPENDENCY = "dependency"
    RUNTIME = "runtime"
    UNKNOWN = "unknown"


class RepoScoutResult(BaseModel):
    """repository_scout output."""

    model_config = ConfigDict(extra="forbid")

    summary: str
    candidate_files: list[str] = Field(default_factory=list)
    symbols: list[str] = Field(default_factory=list)
    dependencies: list[str] = Field(default_factory=list)
    unresolved_questions: list[str] = Field(default_factory=list)
    confidence: float = Field(ge=0.0, le=1.0)


class TestFailureSummary(BaseModel):
    """summarize_test_failure output."""

    # Not a pytest test class despite the "Test" prefix — keep test output pristine.
    __test__ = False

    model_config = ConfigDict(extra="forbid")

    summary: str
    failing_tests: list[str] = Field(default_factory=list)
    error_category: ErrorCategory = ErrorCategory.UNKNOWN
    root_cause_candidates: list[str] = Field(default_factory=list)
    next_investigation: list[str] = Field(default_factory=list)
    confidence: float = Field(ge=0.0, le=1.0)


class DiffReviewResult(BaseModel):
    """review_diff output."""

    model_config = ConfigDict(extra="forbid")

    summary: str
    contract_violations: list[str] = Field(default_factory=list)
    unnecessary_changes: list[str] = Field(default_factory=list)
    security_concerns: list[str] = Field(default_factory=list)
    referenced_files: list[str] = Field(default_factory=list)
    confidence: float = Field(ge=0.0, le=1.0)
