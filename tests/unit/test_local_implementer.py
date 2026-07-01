"""Slice 7 - local implementer."""

from __future__ import annotations

import subprocess
from pathlib import Path
from typing import Any

import pytest

from ai_team.agents.gateway import GatewayResponse, TokenUsage
from ai_team.domain import TaskContract
from ai_team.implementation import ImplementerPatch, LocalImplementer
from ai_team.implementation.diff import (
    DiffPolicyError,
    SearchReplaceEdit,
    count_changed_diff_lines,
    enforce_diff_policy,
    parse_unified_diff,
    validate_search_replace_targets,
)
from ai_team.validation.pipeline import ValidationPipeline


class FakeGateway:
    def __init__(self, patches: list[ImplementerPatch]) -> None:
        self._patches = patches
        self.prompts: list[str] = []

    def complete_structured(
        self, *, system_prompt: str, user_prompt: str, schema_model: type[Any]
    ) -> GatewayResponse[Any]:
        _ = system_prompt
        self.prompts.append(user_prompt)
        parsed = self._patches.pop(0)
        return GatewayResponse(
            parsed=parsed,
            raw_output=parsed.model_dump_json(),
            usage=TokenUsage(),
            response_time_ms=1.0,
            model="fake",
            attempts=1,
        )


def make_contract(**overrides: Any) -> TaskContract:
    data: dict[str, Any] = {
        "task_id": "TASK-700",
        "title": "implement",
        "role": "implementer",
        "objective": "change app",
        "repository": {"path": ".", "base_branch": "main"},
        "allowed_files": ["src/**", "tests/**"],
        "forbidden_files": [".env*", "secrets/**"],
        "acceptance_criteria": ["validation passes"],
        "commands": [],
        "limits": {
            "max_changed_files": 3,
            "max_diff_lines": 20,
            "max_attempts": 2,
            "timeout_seconds": 5,
        },
        "risk": {"level": "low", "categories": []},
    }
    data.update(overrides)
    return TaskContract.model_validate(data)


def init_repo(path: Path) -> None:
    path.mkdir()
    run_git(path, "init")
    run_git(path, "config", "user.email", "test@example.com")
    run_git(path, "config", "user.name", "Test User")
    (path / "src").mkdir()
    (path / "src" / "app.py").write_text("print('old')\n", encoding="utf-8")
    (path / "tests").mkdir()
    (path / "tests" / "test_app.py").write_text("def test_ok():\n    assert True\n", encoding="utf-8")
    run_git(path, "add", ".")
    run_git(path, "commit", "-m", "init")


def run_git(cwd: Path, *args: str) -> str:
    result = subprocess.run(
        ["git", *args],
        cwd=cwd,
        capture_output=True,
        text=True,
        check=False,
        timeout=30,
    )
    assert result.returncode == 0, result.stderr
    return result.stdout


def make_pipeline(repo: Path, reports: Path, contract: TaskContract) -> ValidationPipeline:
    return ValidationPipeline(
        contract=contract,
        worktree_root=repo,
        reports_dir=reports,
        required_validators=[
            "worktree_boundary",
            "changed_files_policy",
            "diff_size_policy",
            "forbidden_pattern",
        ],
    )


def sr(path: str, search: str, replace: str) -> SearchReplaceEdit:
    return SearchReplaceEdit(path=path, search=search, replace=replace)


def patch(edits: list[SearchReplaceEdit], summary: str = "change app") -> ImplementerPatch:
    return ImplementerPatch(summary=summary, edits=edits, confidence=0.7)


def test_count_changed_diff_lines_ignores_headers() -> None:
    diff = (
        "diff --git a/x b/x\n"
        "--- a/x\n"
        "+++ b/x\n"
        "@@ -1 +1 @@\n"
        "-old\n"
        "+new\n"
        "+added\n"
    )
    # -old, +new, +added = 3; file headers (---/+++) excluded.
    assert count_changed_diff_lines(diff) == 3


def test_parse_unified_diff_uses_shared_line_counter() -> None:
    diff = (
        "diff --git a/x b/x\n"
        "--- a/x\n"
        "+++ b/x\n"
        "@@ -1 +1 @@\n"
        "-old\n"
        "+new\n"
    )
    parsed = parse_unified_diff(diff)
    assert parsed.changed_lines == count_changed_diff_lines(diff)


def test_parse_rejects_path_traversal() -> None:
    diff = "diff --git a/../secret.txt b/../secret.txt\n--- a/../secret.txt\n+++ b/../secret.txt\n+x\n"

    with pytest.raises(DiffPolicyError, match="traversal"):
        parse_unified_diff(diff)


def test_enforce_policy_rejects_deleted_tests() -> None:
    contract = make_contract()
    parsed = parse_unified_diff(
        "diff --git a/tests/test_app.py b/tests/test_app.py\n"
        "deleted file mode 100644\n"
        "--- a/tests/test_app.py\n"
        "+++ /dev/null\n"
        "-def test_ok():\n"
    )

    with pytest.raises(DiffPolicyError, match="existing test deletion"):
        enforce_diff_policy(contract, parsed)


def test_implement_applies_and_validates(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    init_repo(repo)
    reports = tmp_path / "reports"
    reports.mkdir()
    contract = make_contract()
    gateway = FakeGateway([patch([sr("src/app.py", "print('old')\n", "print('new')\n")])])
    impl = LocalImplementer(gateway, roles_dir=Path("config/roles"), reports_dir=reports)
    result = impl.implement(
        contract=contract,
        worktree_root=repo,
        validation_pipeline=make_pipeline(repo, reports, contract),
    )
    assert result.ok is True
    assert (repo / "src" / "app.py").read_text(encoding="utf-8") == "print('new')\n"


def test_local_implementer_creates_new_file_within_scope(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    init_repo(repo)
    contract = make_contract(repository={"path": str(repo), "base_branch": "main"})
    gateway = FakeGateway([patch([sr("src/helper.py", "", "VALUE = 1\n")])])

    result = LocalImplementer(
        gateway,
        roles_dir=Path("config/roles"),
        reports_dir=tmp_path / "reports",
    ).implement(
        contract=contract,
        worktree_root=repo,
        validation_pipeline=make_pipeline(repo, tmp_path / "reports", contract),
    )

    assert result.ok is True
    assert result.agent_result.changed_files == ["src/helper.py"]
    assert (repo / "src" / "helper.py").read_text(encoding="utf-8") == "VALUE = 1\n"


def test_forbidden_file_patch_is_not_applied(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    init_repo(repo)
    contract = make_contract(repository={"path": str(repo), "base_branch": "main"})
    edits = [sr(".env", "", "TOKEN=x\n")]

    result = LocalImplementer(
        FakeGateway([patch(edits), patch(edits)]),
        roles_dir=Path("config/roles"),
        reports_dir=tmp_path / "reports",
    ).implement(
        contract=contract,
        worktree_root=repo,
        validation_pipeline=make_pipeline(repo, tmp_path / "reports", contract),
    )

    assert result.ok is False
    assert "forbidden files" in result.agent_result.unresolved_issues[0]
    assert not (repo / ".env").exists()


def test_validation_failure_is_retried_with_prior_failure(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    init_repo(repo)
    contract = make_contract(
        repository={"path": str(repo), "base_branch": "main"},
        allowed_files=["tests/**"],
    )
    bad = [sr(
        "tests/test_app.py",
        "def test_ok():\n    assert True\n",
        "pytest.skip('later')\ndef test_ok():\n    assert True\n",
    )]
    good = [sr(
        "tests/test_app.py",
        "def test_ok():\n    assert True\n",
        "import pytest\n\n\ndef test_ok():\n    assert True\n",
    )]
    gateway = FakeGateway([patch(bad, "bad"), patch(good, "good")])

    result = LocalImplementer(
        gateway,
        roles_dir=Path("config/roles"),
        reports_dir=tmp_path / "reports",
    ).implement(
        contract=contract,
        worktree_root=repo,
        validation_pipeline=make_pipeline(repo, tmp_path / "reports", contract),
    )

    assert result.ok is True
    assert result.attempts == 2
    assert "forbidden_pattern" in gateway.prompts[1]


def test_final_validation_failure_reverts_patch(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    init_repo(repo)
    contract = make_contract(
        repository={"path": str(repo), "base_branch": "main"},
        limits={
            "max_changed_files": 3,
            "max_diff_lines": 20,
            "max_attempts": 1,
            "timeout_seconds": 5,
        },
    )
    bad = [sr("src/app.py", "print('old')\n", "print('pytest.skip')\n")]

    result = LocalImplementer(
        FakeGateway([patch(bad)]),
        roles_dir=Path("config/roles"),
        reports_dir=tmp_path / "reports",
    ).implement(
        contract=contract,
        worktree_root=repo,
        validation_pipeline=make_pipeline(repo, tmp_path / "reports", contract),
    )

    assert result.ok is False
    assert result.attempts == 1
    assert (repo / "src" / "app.py").read_text(encoding="utf-8") == "print('old')\n"
    assert run_git(repo, "status", "--porcelain") == ""


def test_final_validation_failure_removes_created_file(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    init_repo(repo)
    contract = make_contract(
        repository={"path": str(repo), "base_branch": "main"},
        limits={
            "max_changed_files": 3,
            "max_diff_lines": 20,
            "max_attempts": 1,
            "timeout_seconds": 5,
        },
    )
    bad = [sr("src/new.py", "", "x = 'pytest.skip'\n")]

    result = LocalImplementer(
        FakeGateway([patch(bad)]),
        roles_dir=Path("config/roles"),
        reports_dir=tmp_path / "reports",
    ).implement(
        contract=contract,
        worktree_root=repo,
        validation_pipeline=make_pipeline(repo, tmp_path / "reports", contract),
    )

    assert result.ok is False
    # A newly-created file must be removed on revert, leaving a clean worktree.
    assert not (repo / "src" / "new.py").exists()
    assert run_git(repo, "status", "--porcelain") == ""


def sredit(path: str, search: str = "x\n", replace: str = "y\n") -> SearchReplaceEdit:
    return SearchReplaceEdit(path=path, search=search, replace=replace)


def test_validate_sr_targets_accepts_in_scope_distinct_paths() -> None:
    validate_search_replace_targets(
        make_contract(),
        [sredit("src/app.py"), sredit("tests/test_app.py")],
    )


def test_validate_sr_targets_allows_duplicate_paths() -> None:
    # Multiple blocks may target one file; this must NOT be rejected.
    validate_search_replace_targets(
        make_contract(),
        [sredit("src/app.py", "a\n", "b\n"), sredit("src/app.py", "c\n", "d\n")],
    )


def test_validate_sr_targets_counts_distinct_paths_for_limit() -> None:
    contract = make_contract(limits={
        "max_changed_files": 1, "max_diff_lines": 20,
        "max_attempts": 2, "timeout_seconds": 5,
    })
    # Two blocks, one file -> within the 1-file limit.
    validate_search_replace_targets(
        contract, [sredit("src/app.py", "a\n", "b\n"), sredit("src/app.py", "c\n", "d\n")]
    )
    with pytest.raises(DiffPolicyError, match="exceeds limit"):
        validate_search_replace_targets(contract, [sredit("src/a.py"), sredit("src/b.py")])


def test_validate_sr_targets_rejects_traversal_and_forbidden() -> None:
    with pytest.raises(DiffPolicyError, match="traversal"):
        validate_search_replace_targets(make_contract(), [sredit("../secret.txt")])
    with pytest.raises(DiffPolicyError, match="forbidden"):
        validate_search_replace_targets(make_contract(), [sredit(".env")])


def test_validate_sr_targets_rejects_empty_list() -> None:
    with pytest.raises(DiffPolicyError):
        validate_search_replace_targets(make_contract(), [])


def test_file_context_shows_large_allowed_file_in_full(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    init_repo(repo)
    big = "\n".join(f"line_{i} = {i}" for i in range(600)) + "\n"  # > 4000 chars
    (repo / "src" / "big.py").write_text(big, encoding="utf-8")
    contract = make_contract(allowed_files=["src/**"])
    impl = LocalImplementer(FakeGateway([]), roles_dir=Path("config/roles"), reports_dir=tmp_path)
    context = impl._file_context(contract, repo.resolve())
    big_entry = next(entry for entry in context if entry["path"] == "src/big.py")
    assert big_entry["content"] == big  # full content, not truncated


def test_prior_failure_survives_when_file_context_overflows_budget(tmp_path: Path) -> None:
    """A huge file_context must not truncate the retry hint out of the prompt.

    file_context sorts first in the JSON and cap_text drops the middle, so an
    oversized context would otherwise evict prior_failure. _build_user_prompt
    now budgets file_context so the contract + prior_failure always survive.
    """
    repo = tmp_path / "repo"
    init_repo(repo)
    huge = "\n".join(f"row_{i} = {i}" for i in range(1200)) + "\n"  # ~16 KB
    (repo / "src" / "big.py").write_text(huge, encoding="utf-8")
    # Pad the contract so task_contract alone exceeds cap_text's half-window,
    # guaranteeing the tail keeps contract text and prior_failure sits in the
    # droppable middle before the fix.
    contract = make_contract(allowed_files=["src/**"], objective="OBJ-" + "y" * 3000)
    gateway = FakeGateway([patch([sr("src/app.py", "print('old')\n", "print('new')\n")])])
    impl = LocalImplementer(
        gateway, roles_dir=Path("config/roles"), reports_dir=tmp_path, max_input_chars=2000
    )
    sentinel = "SENTINEL_PRIOR_FAILURE_block2_no_unique_match"
    impl._request_patch(contract, repo.resolve(), prior_failure=sentinel)
    assert sentinel in gateway.prompts[0]


# ---------------------------------------------------------------------------
# _revert_edits path normalisation (Fix #2)
# ---------------------------------------------------------------------------

def test_revert_edits_normalizes_backslash_path(tmp_path: Path) -> None:
    """Backslash edit.path must match the posix created_set so the file is unlinked."""
    repo = tmp_path / "repo"
    init_repo(repo)
    reports = tmp_path / "reports"
    reports.mkdir()

    # Simulate a new file that the applier created (posix path in created_set).
    new_file = repo / "src" / "new.py"
    new_file.write_text("x\n", encoding="utf-8")

    impl = LocalImplementer(
        FakeGateway([]),
        roles_dir=Path("config/roles"),
        reports_dir=reports,
    )

    # The model emitted a backslash path; the applier recorded it as a posix path.
    impl._revert_edits(
        repo,
        [SearchReplaceEdit(path="src\\new.py", search="", replace="x\n")],
        ["src/new.py"],
    )

    # Backslash path must be recognised as the same posix created path → file unlinked.
    assert not new_file.exists()
