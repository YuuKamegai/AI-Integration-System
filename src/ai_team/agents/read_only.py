"""Slice 3 — the three MVP read-only agents and a role->agent factory."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

from ..domain.enums import Role
from .base import AgentContext, ReadOnlyAgent, StructuredGateway
from .file_lister import list_files
from .schemas import DiffReviewResult, RepoScoutResult, TestFailureSummary
from .settings import AgentSettings

# Path-like tokens in free text, e.g. tests/test_x.py or tests/test_x.py::test_a
_PATH_RE = re.compile(r"[\w./\\-]+\.[A-Za-z0-9]+(?:::[\w\[\]-]+)?")
_DIFF_HEADER_RE = re.compile(r"^(?:---|\+\+\+)\s+(.+)$")


def _paths_in_text(text: str) -> set[str]:
    return {m.group(0) for m in _PATH_RE.finditer(text)}


def _changed_files_in_diff(diff: str) -> set[str]:
    files: set[str] = set()
    for line in diff.splitlines():
        m = _DIFF_HEADER_RE.match(line)
        if not m:
            continue
        token = m.group(1).strip()
        if token == "/dev/null":
            continue
        if token[:2] in ("a/", "b/"):
            token = token[2:]
        files.add(token)
    return files


class RepositoryScout(ReadOnlyAgent[RepoScoutResult]):
    """repository_scout — summarise structure and rank candidate files."""

    role = Role.REPOSITORY_SCOUT

    @property
    def schema_model(self) -> type[RepoScoutResult]:
        return RepoScoutResult

    def gather(self, ctx: AgentContext) -> tuple[str, set[str]]:
        if ctx.repo_root is None:
            raise ValueError("repository-scout requires repo_root")
        files = list_files(ctx.repo_root, self.settings)
        body = f"Objective: {ctx.objective}\n\nRepository files:\n" + "\n".join(files)
        return body, set(files)

    def file_fields(self, result: RepoScoutResult) -> list[str]:
        return list(result.candidate_files)


class LogAnalyst(ReadOnlyAgent[TestFailureSummary]):
    """summarize_test_failure — summarise a test log, classify the error."""

    role = Role.LOG_ANALYST

    @property
    def schema_model(self) -> type[TestFailureSummary]:
        return TestFailureSummary

    def gather(self, ctx: AgentContext) -> tuple[str, set[str]]:
        log = ctx.log_text or ""
        body = "Test log (may be truncated):\n" + log
        return body, _paths_in_text(log)

    def file_fields(self, result: TestFailureSummary) -> list[str]:
        return list(result.failing_tests)


class Reviewer(ReadOnlyAgent[DiffReviewResult]):
    """review_diff — first-pass review of a unified diff."""

    role = Role.REVIEWER

    @property
    def schema_model(self) -> type[DiffReviewResult]:
        return DiffReviewResult

    def gather(self, ctx: AgentContext) -> tuple[str, set[str]]:
        diff = ctx.diff_text or ""
        body = "Unified diff to review:\n" + diff
        return body, _changed_files_in_diff(diff)

    def file_fields(self, result: DiffReviewResult) -> list[str]:
        return list(result.referenced_files)


_AGENTS: dict[Role, type[ReadOnlyAgent[Any]]] = {
    Role.REPOSITORY_SCOUT: RepositoryScout,
    Role.LOG_ANALYST: LogAnalyst,
    Role.REVIEWER: Reviewer,
}


def build_agent(
    role: Role,
    gateway: StructuredGateway,
    settings: AgentSettings,
    roles_dir: Path,
    reports_dir: Path,
) -> ReadOnlyAgent[Any]:
    """Construct the read-only agent for ``role`` (raises for non-read-only roles)."""
    cls = _AGENTS.get(role)
    if cls is None:
        raise ValueError(f"no read-only agent for role: {role.value}")
    return cls(gateway, settings, roles_dir, reports_dir)
