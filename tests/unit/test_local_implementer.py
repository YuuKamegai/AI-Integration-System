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
    FileEdit,
    SearchReplaceEdit,
    count_changed_diff_lines,
    enforce_diff_policy,
    parse_unified_diff,
    validate_edit_targets,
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


def edit(path: str, content: str) -> FileEdit:
    return FileEdit(path=path, content=content)


def patch(files: list[FileEdit], summary: str = "change app") -> ImplementerPatch:
    return ImplementerPatch(summary=summary, files=files, confidence=0.7)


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


def test_validate_edit_targets_accepts_in_scope_files() -> None:
    contract = make_contract()
    edits = [
        FileEdit(path="src/app.py", content="print('new')\n"),
        FileEdit(path="tests/test_app.py", content="def test_ok():\n    assert True\n"),
    ]
    # In-scope, relative, non-forbidden paths must not raise.
    validate_edit_targets(contract, edits)


def test_validate_edit_targets_rejects_empty_edit_list() -> None:
    with pytest.raises(DiffPolicyError, match="no file edits"):
        validate_edit_targets(make_contract(), [])


def test_validate_edit_targets_rejects_too_many_files() -> None:
    contract = make_contract(limits={
        "max_changed_files": 1,
        "max_diff_lines": 20,
        "max_attempts": 2,
        "timeout_seconds": 5,
    })
    edits = [
        FileEdit(path="src/a.py", content="a\n"),
        FileEdit(path="src/b.py", content="b\n"),
    ]
    with pytest.raises(DiffPolicyError, match="exceeds limit"):
        validate_edit_targets(contract, edits)


def test_validate_edit_targets_rejects_path_traversal() -> None:
    edits = [FileEdit(path="../secret.txt", content="x\n")]
    with pytest.raises(DiffPolicyError, match="traversal"):
        validate_edit_targets(make_contract(), edits)


def test_validate_edit_targets_rejects_absolute_path() -> None:
    edits = [FileEdit(path="/etc/passwd", content="x\n")]
    with pytest.raises(DiffPolicyError, match="relative"):
        validate_edit_targets(make_contract(), edits)


def test_validate_edit_targets_rejects_forbidden_file() -> None:
    edits = [FileEdit(path=".env", content="TOKEN=x\n")]
    with pytest.raises(DiffPolicyError, match="forbidden"):
        validate_edit_targets(make_contract(), edits)


def test_validate_edit_targets_rejects_out_of_scope_file() -> None:
    edits = [FileEdit(path="docs/readme.md", content="hi\n")]
    with pytest.raises(DiffPolicyError, match="outside allowed scope"):
        validate_edit_targets(make_contract(), edits)


def test_validate_edit_targets_rejects_duplicate_paths() -> None:
    edits = [
        FileEdit(path="src/app.py", content="a\n"),
        FileEdit(path="src/app.py", content="b\n"),
    ]
    with pytest.raises(DiffPolicyError, match="duplicate"):
        validate_edit_targets(make_contract(), edits)


def test_local_implementer_applies_patch_and_runs_validation(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    init_repo(repo)
    contract = make_contract(repository={"path": str(repo), "base_branch": "main"})
    gateway = FakeGateway([patch([edit("src/app.py", "print('new')\n")])])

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
    assert result.agent_result.changed_files == ["src/app.py"]
    assert (repo / "src" / "app.py").read_text(encoding="utf-8") == "print('new')\n"
    assert result.validation_report is not None
    assert result.validation_report.ok is True


def test_local_implementer_creates_new_file_within_scope(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    init_repo(repo)
    contract = make_contract(repository={"path": str(repo), "base_branch": "main"})
    gateway = FakeGateway([patch([edit("src/helper.py", "VALUE = 1\n")])])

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
    files = [edit(".env", "TOKEN=x\n")]

    result = LocalImplementer(
        FakeGateway([patch(files), patch(files)]),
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
    bad = [edit("tests/test_app.py", "pytest.skip('later')\ndef test_ok():\n    assert True\n")]
    good = [edit("tests/test_app.py", "import pytest\n\n\ndef test_ok():\n    assert True\n")]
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
    bad = [edit("src/app.py", "print('pytest.skip')\n")]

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
    bad = [edit("src/new.py", "x = 'pytest.skip'\n")]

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
