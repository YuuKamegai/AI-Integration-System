"""Slice 7 - local implementer that applies only validated unified diffs."""

from __future__ import annotations

import fnmatch
import json
import subprocess
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from ..agents.base import StructuredGateway, cap_text
from ..agents.gateway import GatewayError
from ..agents.roles import load_role_prompt
from ..fsguard import escapes_root
from ..domain import AgentResult, TaskContract
from ..domain.enums import Role
from ..validation.pipeline import ValidationPipeline, ValidationReport
from .apply import SearchReplaceError, apply_search_replace_edits
from .diff import DiffPolicyError, SearchReplaceEdit, validate_search_replace_targets

_GIT_TIMEOUT_SECONDS = 60
_MAX_CONTEXT_FILES = 8


class ImplementerPatch(BaseModel):
    """Structured model output carrying anchor-based search/replace edits."""

    model_config = ConfigDict(extra="forbid")

    summary: str
    edits: list[SearchReplaceEdit]
    confidence: float = Field(ge=0.0, le=1.0)


class LocalImplementationResult(BaseModel):
    """Outcome of one local implementation run."""

    model_config = ConfigDict(extra="forbid", arbitrary_types_allowed=True)

    ok: bool
    attempts: int
    agent_result: AgentResult
    validation_report: ValidationReport | None = None


class LocalImplementer:
    """Ask a local model for a unified diff, apply it, then validate measured state."""

    def __init__(
        self,
        gateway: StructuredGateway,
        *,
        roles_dir: Path,
        reports_dir: Path,
        max_input_chars: int = 24000,
    ) -> None:
        self._gateway = gateway
        self._roles_dir = roles_dir
        self._reports_dir = reports_dir
        self._max_input_chars = max_input_chars

    def implement(
        self,
        *,
        contract: TaskContract,
        worktree_root: Path,
        validation_pipeline: ValidationPipeline,
    ) -> LocalImplementationResult:
        """Run the bounded local implementation loop."""
        worktree = worktree_root.resolve()
        self._ensure_git_worktree(worktree)
        max_attempts = min(max(contract.limits.max_attempts, 1), 3)
        prior_failure = ""
        last_issue = "implementation did not run"
        last_report: ValidationReport | None = None
        attempts_used = 0

        for attempt in range(1, max_attempts + 1):
            attempts_used = attempt
            try:
                patch = self._request_patch(contract, worktree, prior_failure=prior_failure)
                validate_search_replace_targets(contract, patch.edits)
                created = apply_search_replace_edits(worktree, patch.edits)
            except (DiffPolicyError, GatewayError, SearchReplaceError, LocalImplementationError) as exc:
                last_issue = str(exc)
                prior_failure = last_issue
                continue

            status = self._measured_status(worktree)
            last_report = validation_pipeline.run(
                changed_files=status.changed_files,
                diff_text=status.diff_text,
                agent_claim=patch.model_dump(mode="json"),
            )
            if last_report.ok:
                return LocalImplementationResult(
                    ok=True,
                    attempts=attempt,
                    agent_result=AgentResult(
                        summary=patch.summary,
                        changed_files=status.changed_files,
                        commands_run=["write-files", "git diff"],
                        unresolved_issues=[],
                        confidence=patch.confidence,
                    ),
                    validation_report=last_report,
                )

            last_issue = self._summarize_validation_failure(last_report)
            try:
                self._revert_edits(worktree, patch.edits, created)
            except LocalImplementationError as exc:
                last_issue = f"validation failed and edits could not be reverted: {exc}"
                break
            if attempt < max_attempts:
                prior_failure = last_issue

        return LocalImplementationResult(
            ok=False,
            attempts=attempts_used,
            agent_result=AgentResult(
                summary="local implementation failed",
                changed_files=self._safe_changed_files(worktree),
                commands_run=["write-files"],
                unresolved_issues=[last_issue],
                confidence=0.0,
            ),
            validation_report=last_report,
        )

    def _request_patch(
        self, contract: TaskContract, worktree: Path, *, prior_failure: str
    ) -> ImplementerPatch:
        system_prompt = load_role_prompt(Role.IMPLEMENTER, self._roles_dir)
        user_prompt = cap_text(
            self._build_user_prompt(contract, worktree, prior_failure=prior_failure),
            self._max_input_chars,
        )
        response = self._gateway.complete_structured(
            system_prompt=system_prompt,
            user_prompt=user_prompt,
            schema_model=ImplementerPatch,
        )
        return response.parsed

    def _build_user_prompt(
        self, contract: TaskContract, worktree: Path, *, prior_failure: str
    ) -> str:
        contract_json = contract.model_dump(mode="json")
        file_context = self._fit_file_context(
            contract_json, prior_failure, self._file_context(contract, worktree)
        )
        payload: dict[str, Any] = {
            "task_contract": contract_json,
            "prior_failure": prior_failure,
            "file_context": file_context,
        }
        return json.dumps(payload, indent=2, sort_keys=True)

    def _fit_file_context(
        self,
        contract_json: dict[str, Any],
        prior_failure: str,
        contexts: list[dict[str, str]],
    ) -> list[dict[str, str]]:
        """Trim file context so ``task_contract`` and ``prior_failure`` always fit.

        The retry hint (``prior_failure``) and the task definition must never be
        truncated away by the outer ``cap_text`` budget. Since ``file_context``
        sorts first in the JSON and can be large (the per-file cap was removed),
        bound it here: keep whole files verbatim while they fit; if none fit,
        include the first file head/tail-capped so the model still has context.
        """
        fitted: list[dict[str, str]] = []
        for entry in contexts:
            candidate = [*fitted, entry]
            if self._prompt_len(contract_json, prior_failure, candidate) <= self._max_input_chars:
                fitted = candidate
            else:
                break
        if not fitted and contexts:
            base_len = self._prompt_len(contract_json, prior_failure, [])
            remaining = self._max_input_chars - base_len - 64  # slack for path + JSON punctuation
            if remaining > 0:
                first = contexts[0]
                fitted = [{"path": first["path"], "content": cap_text(first["content"], remaining)}]
        return fitted

    def _prompt_len(
        self,
        contract_json: dict[str, Any],
        prior_failure: str,
        file_context: list[dict[str, str]],
    ) -> int:
        payload = {
            "task_contract": contract_json,
            "prior_failure": prior_failure,
            "file_context": file_context,
        }
        return len(json.dumps(payload, indent=2, sort_keys=True))

    def _file_context(self, contract: TaskContract, worktree: Path) -> list[dict[str, str]]:
        contexts: list[dict[str, str]] = []
        patterns = contract.allowed_files or ["**/*"]
        forbidden = contract.forbidden_files
        for path in sorted(p for p in worktree.rglob("*") if p.is_file()):
            rel = path.relative_to(worktree).as_posix()
            # Never read a file reached via a symlink escaping the worktree;
            # a planted link could leak secrets from outside into the prompt.
            if path.is_symlink() or escapes_root(path, worktree):
                continue
            if self._is_hidden_or_binary_candidate(rel):
                continue
            if forbidden and self._matches_any(rel, forbidden):
                continue
            if not self._matches_any(rel, patterns):
                continue
            try:
                text = path.read_text(encoding="utf-8")
            except (OSError, UnicodeDecodeError):
                continue
            # Full content: with search/replace the model must quote regions
            # verbatim. The overall prompt is still bounded by max_input_chars.
            contexts.append({"path": rel, "content": text})
            if len(contexts) >= _MAX_CONTEXT_FILES:
                break
        return contexts

    @staticmethod
    def _matches_any(path: str, patterns: Sequence[str]) -> bool:
        return any(fnmatch.fnmatch(path, pattern.replace("\\", "/")) for pattern in patterns)

    @staticmethod
    def _is_hidden_or_binary_candidate(path: str) -> bool:
        parts = Path(path).parts
        return any(part.startswith(".") for part in parts) or Path(path).suffix.lower() in {
            ".png",
            ".jpg",
            ".jpeg",
            ".gif",
            ".pdf",
            ".zip",
            ".gz",
            ".exe",
            ".bin",
            ".so",
            ".dll",
        }

    def _revert_edits(
        self, worktree: Path, edits: list[SearchReplaceEdit], created: Sequence[str]
    ) -> None:
        """Undo one attempt's writes, leaving the worktree as clean as HEAD."""
        created_set = set(created)
        for path in sorted({edit.path.replace("\\", "/") for edit in edits}):
            if path in created_set:
                target = (worktree / path).resolve()
                if target.exists() and not escapes_root(target, worktree):
                    target.unlink()
            else:
                self._run_git(["git", "checkout", "HEAD", "--", path], worktree)

    def _measured_status(self, worktree: Path) -> _MeasuredStatus:
        porcelain = self._run_git(["git", "status", "--porcelain", "--untracked-files=all"], worktree)
        changed = self._porcelain_paths(porcelain)
        diff_parts: list[str] = []
        tracked = self._run_git(["git", "diff", "HEAD"], worktree)
        if tracked:
            diff_parts.append(tracked)
        for rel in changed:
            path = worktree / rel
            if path.exists() and path.is_file() and self._is_untracked(worktree, rel):
                diff_parts.append(self._render_untracked(rel, path))
        return _MeasuredStatus(changed_files=changed, diff_text="\n".join(diff_parts))

    def _safe_changed_files(self, worktree: Path) -> list[str]:
        try:
            return self._measured_status(worktree).changed_files
        except LocalImplementationError:
            return []

    def _is_untracked(self, worktree: Path, rel: str) -> bool:
        return self._run_git(["git", "status", "--porcelain", "--", rel], worktree).startswith("??")

    @staticmethod
    def _porcelain_paths(porcelain: str) -> list[str]:
        paths: list[str] = []
        for line in porcelain.splitlines():
            if not line:
                continue
            rest = line[3:].strip().strip('"')
            if " -> " in rest:
                rest = rest.split(" -> ", 1)[1].strip().strip('"')
            paths.append(rest.replace("\\", "/"))
        return paths

    @staticmethod
    def _render_untracked(rel: str, path: Path) -> str:
        try:
            content = path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            return f"diff --git a/{rel} b/{rel}\n(new binary or unreadable file)\n"
        body = "".join(f"+{line}\n" for line in content.splitlines())
        return f"diff --git a/{rel} b/{rel}\nnew file\n--- /dev/null\n+++ b/{rel}\n{body}"

    def _ensure_git_worktree(self, worktree: Path) -> None:
        inside = self._run_git(["git", "rev-parse", "--is-inside-work-tree"], worktree)
        if inside.strip() != "true":
            raise LocalImplementationError(f"not a git worktree: {worktree}")

    @staticmethod
    def _summarize_validation_failure(report: ValidationReport) -> str:
        failures = [result for result in report.results if not result.ok]
        if not failures:
            return "validation failed"
        return "; ".join(f"{result.validator}: {result.summary}" for result in failures[:5])

    @staticmethod
    def _run_git(args: Sequence[str], cwd: Path, *, input_text: str | None = None) -> str:
        try:
            result = subprocess.run(
                list(args),
                cwd=cwd,
                input=input_text,
                capture_output=True,
                text=True,
                timeout=_GIT_TIMEOUT_SECONDS,
                check=False,
            )
        except (OSError, subprocess.SubprocessError) as exc:
            raise LocalImplementationError(f"{' '.join(args)} failed to start: {exc}") from exc
        if result.returncode != 0:
            detail = result.stderr.strip() or result.stdout.strip()
            raise LocalImplementationError(f"{' '.join(args)} failed: {detail}")
        return result.stdout.rstrip("\n")


class _MeasuredStatus(BaseModel):
    model_config = ConfigDict(extra="forbid")

    changed_files: list[str]
    diff_text: str


class LocalImplementationError(Exception):
    """Raised when a local implementation operation cannot safely proceed."""
