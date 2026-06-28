"""Enumerations shared across domain models."""

from __future__ import annotations

from enum import Enum


class Role(str, Enum):
    """Agent role assigned to a task."""

    REPOSITORY_SCOUT = "repository-scout"
    IMPLEMENTER = "implementer"
    TEST_ENGINEER = "test-engineer"
    REVIEWER = "reviewer"
    LOG_ANALYST = "log-analyst"
    DOCUMENTATION_WRITER = "documentation-writer"


class RiskLevel(str, Enum):
    """Coarse risk level of a task."""

    LOW = "low"
    MEDIUM = "medium"
    HIGH = "high"


class ValidationStatus(str, Enum):
    """Outcome of a single validator run."""

    PASSED = "passed"
    FAILED = "failed"
    SKIPPED = "skipped"
    ERROR = "error"


# Risk categories that must never be completed by a local LLM alone (plan section 2.5 / 25).
HIGH_RISK_CATEGORIES: frozenset[str] = frozenset(
    {
        "authentication",
        "authorization",
        "payment",
        "database_migration",
        "migration",
        "pii",
        "secrets",
        "crypto",
        "public_api_breaking_change",
        "concurrency",
        "infrastructure",
        "production_config",
    }
)
