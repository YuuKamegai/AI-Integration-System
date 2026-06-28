"""TaskContract and its nested models (plan section 6)."""

from __future__ import annotations

import hashlib
import json
from pathlib import PurePosixPath

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from .enums import HIGH_RISK_CATEGORIES, RiskLevel, Role


def _validate_relative_globs(values: list[str]) -> list[str]:
    """Reject absolute paths and '..' traversal in file globs."""
    for raw in values:
        normalized = raw.replace("\\", "/")
        p = PurePosixPath(normalized)
        if p.is_absolute() or normalized.startswith("/"):
            raise ValueError(f"path must be relative, got absolute: {raw!r}")
        if ".." in p.parts:
            raise ValueError(f"path traversal ('..') is not allowed: {raw!r}")
    return values


class Repository(BaseModel):
    model_config = ConfigDict(extra="forbid")

    path: str
    base_branch: str = "main"


class Limits(BaseModel):
    model_config = ConfigDict(extra="forbid")

    max_changed_files: int = Field(gt=0)
    max_diff_lines: int = Field(gt=0)
    max_attempts: int = Field(gt=0)
    timeout_seconds: int = Field(gt=0)


class Risk(BaseModel):
    model_config = ConfigDict(extra="forbid")

    level: RiskLevel
    categories: list[str] = Field(default_factory=list)


class TaskContract(BaseModel):
    """Machine-checkable unit of work handed to an agent."""

    model_config = ConfigDict(extra="forbid")

    task_id: str
    title: str
    role: Role
    objective: str
    repository: Repository
    allowed_files: list[str] = Field(default_factory=list)
    forbidden_files: list[str] = Field(default_factory=list)
    acceptance_criteria: list[str] = Field(default_factory=list)
    commands: list[str] = Field(default_factory=list)
    limits: Limits
    risk: Risk

    @field_validator("allowed_files", "forbidden_files")
    @classmethod
    def _relative_paths_only(cls, v: list[str]) -> list[str]:
        return _validate_relative_globs(v)

    @model_validator(mode="after")
    def _no_allowed_forbidden_conflict(self) -> TaskContract:
        overlap = set(self.allowed_files) & set(self.forbidden_files)
        if overlap:
            raise ValueError(f"files appear in both allowed and forbidden: {sorted(overlap)}")
        return self

    def requires_escalation(self) -> bool:
        """True if risk level is high or any category is in the high-risk set."""
        if self.risk.level is RiskLevel.HIGH:
            return True
        return any(c in HIGH_RISK_CATEGORIES for c in self.risk.categories)

    def content_hash(self) -> str:
        """Stable sha256 over the canonical contract content."""
        payload = self.model_dump(mode="json")
        canonical = json.dumps(payload, sort_keys=True, separators=(",", ":"))
        return hashlib.sha256(canonical.encode("utf-8")).hexdigest()
