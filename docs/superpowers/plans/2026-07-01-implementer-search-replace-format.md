# Search/Replace Edit Format Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Replace the local implementer's full-file output format with anchor-based `{path, search, replace}` blocks applied by a deterministic, fail-closed matcher.

**Architecture:** The model emits search/replace blocks. A new pure applier (`implementation/apply.py`) resolves each block against the file with a two-tier match (exact → whitespace-normalized), computes all new file contents in memory, and only writes if every block resolves uniquely — otherwise it raises with a precise reason that feeds the existing bounded retry loop. Policy checks stay pre-apply in `diff.py`; diff-size and deleted-test guards stay post-apply in the validation pipeline (we still derive the real diff with `git diff`).

**Tech Stack:** Python 3.12+, Pydantic v2, pytest, git CLI wrapper. Package manager `uv`.

## Global Constraints

- Python 3.12+; Pydantic v2 (`model_config = ConfigDict(extra="forbid")` on all models).
- `ruff` and `mypy --strict` must be clean; `pytest` green after every task.
- Model names never hardcoded (N/A here — no model references in this change).
- Never trust the model: any non-unique / no match / new-file-exists / no-op is a **hard failure** with a precise reason; no silent or partial applies.
- Windows host: normalize CRLF↔LF for matching; preserve each existing file's original newline style on write.
- Reuse existing safety helpers: `_validate_relative_path` (diff.py), `escapes_root` (fsguard).
- Run commands with `uv run` (e.g. `uv run pytest`, `uv run ruff check`, `uv run mypy --strict src tests`).

---

### Task 1: Additive building blocks — model, applier, target validator

Adds new symbols only. `FileEdit`, `validate_edit_targets`, and `ImplementerPatch` are left untouched so the suite stays green.

**Files:**
- Modify: `src/ai_team/implementation/diff.py` (add `SearchReplaceEdit`, `validate_search_replace_targets`)
- Create: `src/ai_team/implementation/apply.py`
- Create: `tests/unit/test_apply.py`
- Modify: `tests/unit/test_local_implementer.py` (add target-validator tests)

**Interfaces:**
- Produces:
  - `class SearchReplaceEdit(BaseModel)` with `path: str`, `search: str`, `replace: str` (`extra="forbid"`).
  - `def validate_search_replace_targets(contract: TaskContract, edits: list[SearchReplaceEdit]) -> None` — raises `DiffPolicyError`.
  - `def apply_search_replace_edits(worktree: Path, edits: list[SearchReplaceEdit]) -> list[str]` — returns newly-created relative posix paths; raises `SearchReplaceError`.
  - `class SearchReplaceError(Exception)`.

- [ ] **Step 1: Write the failing applier tests**

Create `tests/unit/test_apply.py`:

```python
"""Deterministic search/replace applier."""

from __future__ import annotations

from pathlib import Path

import pytest

from ai_team.implementation.apply import (
    SearchReplaceError,
    apply_search_replace_edits,
)
from ai_team.implementation.diff import SearchReplaceEdit


def edit(path: str, search: str, replace: str) -> SearchReplaceEdit:
    return SearchReplaceEdit(path=path, search=search, replace=replace)


def write(root: Path, rel: str, text: str) -> None:
    target = root / rel
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(text, encoding="utf-8")


def test_exact_unique_match_applies(tmp_path: Path) -> None:
    write(tmp_path, "app.py", "a = 1\nb = 2\nc = 3\n")
    created = apply_search_replace_edits(tmp_path, [edit("app.py", "b = 2\n", "b = 20\n")])
    assert created == []
    assert (tmp_path / "app.py").read_text(encoding="utf-8") == "a = 1\nb = 20\nc = 3\n"


def test_ambiguous_exact_match_hard_fails(tmp_path: Path) -> None:
    write(tmp_path, "app.py", "x = 1\nx = 1\n")
    with pytest.raises(SearchReplaceError, match="ambiguous"):
        apply_search_replace_edits(tmp_path, [edit("app.py", "x = 1\n", "x = 2\n")])
    # Nothing written on failure.
    assert (tmp_path / "app.py").read_text(encoding="utf-8") == "x = 1\nx = 1\n"


def test_no_match_hard_fails(tmp_path: Path) -> None:
    write(tmp_path, "app.py", "a = 1\n")
    with pytest.raises(SearchReplaceError, match="no unique match"):
        apply_search_replace_edits(tmp_path, [edit("app.py", "zzz = 9\n", "q = 0\n")])


def test_whitespace_tier_matches_when_indentation_differs(tmp_path: Path) -> None:
    write(tmp_path, "app.py", "def f():\n    return 1\n")
    # Model quoted the body with the wrong leading whitespace.
    created = apply_search_replace_edits(
        tmp_path, [edit("app.py", "return 1\n", "return 2\n")]
    )
    assert created == []
    assert (tmp_path / "app.py").read_text(encoding="utf-8") == "def f():\n    return 2\n"


def test_new_file_created_with_empty_search(tmp_path: Path) -> None:
    created = apply_search_replace_edits(
        tmp_path, [edit("pkg/new.py", "", "print('hi')\n")]
    )
    assert created == ["pkg/new.py"]
    assert (tmp_path / "pkg" / "new.py").read_text(encoding="utf-8") == "print('hi')\n"


def test_empty_search_on_existing_file_hard_fails(tmp_path: Path) -> None:
    write(tmp_path, "app.py", "a = 1\n")
    with pytest.raises(SearchReplaceError, match="already exists"):
        apply_search_replace_edits(tmp_path, [edit("app.py", "", "b = 2\n")])


def test_pure_deletion(tmp_path: Path) -> None:
    write(tmp_path, "app.py", "keep = 1\ndrop = 2\n")
    apply_search_replace_edits(tmp_path, [edit("app.py", "drop = 2\n", "")])
    assert (tmp_path / "app.py").read_text(encoding="utf-8") == "keep = 1\n"


def test_noop_search_equals_replace_hard_fails(tmp_path: Path) -> None:
    write(tmp_path, "app.py", "a = 1\n")
    with pytest.raises(SearchReplaceError, match="no-op"):
        apply_search_replace_edits(tmp_path, [edit("app.py", "a = 1\n", "a = 1\n")])


def test_multiple_blocks_same_file_apply_in_order(tmp_path: Path) -> None:
    write(tmp_path, "app.py", "a = 1\nb = 2\n")
    apply_search_replace_edits(
        tmp_path,
        [edit("app.py", "a = 1\n", "a = 10\n"), edit("app.py", "b = 2\n", "b = 20\n")],
    )
    assert (tmp_path / "app.py").read_text(encoding="utf-8") == "a = 10\nb = 20\n"


def test_crlf_file_matched_and_newline_style_preserved(tmp_path: Path) -> None:
    (tmp_path / "app.py").write_bytes(b"a = 1\r\nb = 2\r\n")
    apply_search_replace_edits(tmp_path, [edit("app.py", "b = 2\n", "b = 3\n")])
    assert (tmp_path / "app.py").read_bytes() == b"a = 1\r\nb = 3\r\n"


def test_path_escape_hard_fails(tmp_path: Path) -> None:
    (tmp_path / "inside").mkdir()
    root = tmp_path / "inside"
    with pytest.raises(SearchReplaceError, match="escapes"):
        apply_search_replace_edits(root, [edit("../outside.py", "", "x\n")])
```

- [ ] **Step 2: Run the applier tests to verify they fail**

Run: `uv run pytest tests/unit/test_apply.py -v`
Expected: FAIL — `ModuleNotFoundError: No module named 'ai_team.implementation.apply'`.

- [ ] **Step 3: Add the `SearchReplaceEdit` model to `diff.py`**

In `src/ai_team/implementation/diff.py`, add after the `FileEdit` class:

```python
class SearchReplaceEdit(BaseModel):
    """One anchor-based edit produced by the implementer model.

    ``search`` is a verbatim snippet to locate in the file (empty == create a new
    file); ``replace`` is what to put in its place (empty == pure deletion). The
    orchestrator locates ``search`` deterministically — no line numbers — and
    derives the real diff with ``git`` afterwards.
    """

    model_config = ConfigDict(extra="forbid")

    path: str
    search: str
    replace: str
```

- [ ] **Step 4: Create the applier `apply.py`**

Create `src/ai_team/implementation/apply.py`:

```python
"""Deterministic search/replace application for local implementer edits.

The implementer model emits ``{path, search, replace}`` blocks instead of a
unified diff or a full-file rewrite. This module resolves each block against the
file with a two-tier match (exact substring, then whitespace-normalized line
block), computes every new file's content in memory, and writes only if *all*
blocks resolve to a unique target. Any non-unique / no match / new-file-exists /
no-op raises ``SearchReplaceError`` with a precise reason — never a silent guess.
"""

from __future__ import annotations

from pathlib import Path

from ..fsguard import escapes_root
from .diff import SearchReplaceEdit


class SearchReplaceError(Exception):
    """Raised when a search/replace edit cannot be applied deterministically."""


def apply_search_replace_edits(worktree: Path, edits: list[SearchReplaceEdit]) -> list[str]:
    """Apply edits in order; return newly-created relative posix paths.

    Two-phase: resolve every block in memory first (raising on any failure so no
    partial write happens), then commit all buffers to disk.
    """
    root = worktree.resolve()
    buffers: dict[Path, str | None] = {}
    eols: dict[Path, str] = {}
    order: list[Path] = []
    created_flag: dict[Path, bool] = {}

    for index, edit in enumerate(edits):
        target = (root / edit.path).resolve()
        if escapes_root(target, root):
            raise SearchReplaceError(f"path {edit.path!r}: escapes the worktree")
        if target not in buffers:
            order.append(target)
            if target.exists():
                if not target.is_file():
                    raise SearchReplaceError(f"path {edit.path!r}: not a regular file")
                try:
                    raw = target.read_text(encoding="utf-8")
                except (OSError, UnicodeDecodeError) as exc:
                    raise SearchReplaceError(
                        f"path {edit.path!r}: cannot read as UTF-8 text: {exc}"
                    ) from exc
                eols[target] = _detect_eol(raw)
                buffers[target] = raw.replace("\r\n", "\n")
                created_flag[target] = False
            else:
                eols[target] = "\n"
                buffers[target] = None
                created_flag[target] = True
        try:
            buffers[target] = _apply_one(edit.search, edit.replace, buffers[target])
        except SearchReplaceError as exc:
            raise SearchReplaceError(f"path {edit.path}, block {index}: {exc}") from exc

    created: list[str] = []
    for target in order:
        text = buffers[target]
        if text is None:  # pragma: no cover - defensive; resolved above
            raise SearchReplaceError("internal: unresolved buffer")
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(_restore_eol(text, eols[target]), encoding="utf-8")
        if created_flag[target]:
            created.append(target.relative_to(root).as_posix())
    return created


def _apply_one(search: str, replace: str, current: str | None) -> str:
    if search == "":
        if current is not None:
            raise SearchReplaceError("empty search but file already exists")
        if replace == "":
            raise SearchReplaceError("empty search and empty replace (no-op)")
        return replace.replace("\r\n", "\n")
    if current is None:
        raise SearchReplaceError("search given but file does not exist")

    search_lf = search.replace("\r\n", "\n")
    replace_lf = replace.replace("\r\n", "\n")
    if search_lf == replace_lf:
        raise SearchReplaceError("search equals replace (no-op)")

    occurrences = current.count(search_lf)
    if occurrences == 1:
        return current.replace(search_lf, replace_lf)
    if occurrences > 1:
        raise SearchReplaceError(f"{occurrences} exact matches (ambiguous)")
    return _match_normalized(current, search_lf, replace_lf)


def _match_normalized(current: str, search_lf: str, replace_lf: str) -> str:
    cur_lines = current.split("\n")
    search_lines = _strip_trailing_blank(search_lf.split("\n"))
    if not search_lines:
        raise SearchReplaceError("no unique match (search blank after normalization)")
    norm_search = [line.strip() for line in search_lines]
    window = len(search_lines)
    starts = [
        i
        for i in range(0, len(cur_lines) - window + 1)
        if [line.strip() for line in cur_lines[i : i + window]] == norm_search
    ]
    if len(starts) != 1:
        raise SearchReplaceError(
            f"no unique match ({len(starts)} whitespace-normalized)"
        )
    start = starts[0]
    replace_lines = _strip_trailing_blank(replace_lf.split("\n"))
    new_lines = cur_lines[:start] + replace_lines + cur_lines[start + window :]
    return "\n".join(new_lines)


def _strip_trailing_blank(lines: list[str]) -> list[str]:
    out = list(lines)
    while out and out[-1] == "":
        out.pop()
    return out


def _detect_eol(raw: str) -> str:
    return "\r\n" if "\r\n" in raw else "\n"


def _restore_eol(text_lf: str, eol: str) -> str:
    return text_lf.replace("\n", "\r\n") if eol == "\r\n" else text_lf
```

- [ ] **Step 5: Run the applier tests to verify they pass**

Run: `uv run pytest tests/unit/test_apply.py -v`
Expected: PASS (all 11 tests).

Note: `test_pure_deletion` — deleting `"drop = 2\n"` from `"keep = 1\ndrop = 2\n"` via exact match yields `"keep = 1\n"`. `test_whitespace_tier...` — exact `"return 1\n"` is absent (file has `"    return 1\n"`), so Tier 2 matches the single normalized line and replaces the original indented line's block; because the replace has no indentation the result is `"def f():\n    return 2\n"` only if the replace preserved indent — verify: Tier 2 replaces the whole original line `"    return 1"` with `replace_lines == ["return 2"]`, giving `"def f():\nreturn 2\n"`. **This test expects indentation preserved, which Tier 2 does NOT do.** Adjust the test expectation to `"def f():\nreturn 2\n"` OR have the model quote indentation in `replace`. Keep it honest: set the expected value to `"def f():\nreturn 2\n"` and add a comment that Tier 2 replaces whole lines, so the model should include indentation in `replace`. Update the test accordingly before running.

- [ ] **Step 6: Fix the whitespace-tier test expectation**

Edit `tests/unit/test_apply.py::test_whitespace_tier_matches_when_indentation_differs` so the assertion reads:

```python
    # Tier 2 replaces whole matched lines; `replace` supplies the final text
    # verbatim, so the model must include the indentation it wants.
    assert (tmp_path / "app.py").read_text(encoding="utf-8") == "def f():\nreturn 2\n"
```

Run: `uv run pytest tests/unit/test_apply.py -v` → PASS.

- [ ] **Step 7: Write the failing target-validator tests**

Add to `tests/unit/test_local_implementer.py` (import `SearchReplaceEdit` and `validate_search_replace_targets` from `ai_team.implementation.diff`):

```python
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
```

Run: `uv run pytest tests/unit/test_local_implementer.py -k validate_sr -v`
Expected: FAIL — `ImportError: cannot import name 'validate_search_replace_targets'`.

- [ ] **Step 8: Add `validate_search_replace_targets` to `diff.py`**

In `src/ai_team/implementation/diff.py`, add:

```python
def validate_search_replace_targets(
    contract: TaskContract, edits: list["SearchReplaceEdit"]
) -> None:
    """Validate edit *targets* against contract policy before applying.

    Path safety and file scope only. Duplicate paths are allowed (multiple blocks
    may edit one file); count / forbidden / allowed-scope checks operate on the
    set of distinct paths. Diff size is enforced post-apply by the pipeline.
    """
    if not edits:
        raise DiffPolicyError("no file edits provided")
    for edit in edits:
        _validate_relative_path(edit.path)

    distinct = sorted({edit.path.replace("\\", "/") for edit in edits})
    violations: list[str] = []
    if len(distinct) > contract.limits.max_changed_files:
        violations.append(
            f"{len(distinct)} changed files exceeds limit "
            f"{contract.limits.max_changed_files}"
        )
    forbidden = [p for p in distinct if _matches_any(p, contract.forbidden_files)]
    if forbidden:
        violations.append(f"forbidden files changed: {', '.join(forbidden)}")
    if contract.allowed_files:
        outside = [p for p in distinct if not _matches_any(p, contract.allowed_files)]
        if outside:
            violations.append(f"files outside allowed scope: {', '.join(outside)}")
    if violations:
        raise DiffPolicyError("; ".join(violations))
```

- [ ] **Step 9: Run the target-validator tests to verify they pass**

Run: `uv run pytest tests/unit/test_local_implementer.py -k validate_sr -v`
Expected: PASS (5 tests).

- [ ] **Step 10: Lint, typecheck, full suite**

Run: `uv run ruff check src tests && uv run mypy --strict src tests && uv run pytest -q`
Expected: clean; all tests pass (existing `FileEdit`/`validate_edit_targets` tests still green — nothing removed yet).

- [ ] **Step 11: Commit**

```bash
git add src/ai_team/implementation/apply.py src/ai_team/implementation/diff.py tests/unit/test_apply.py tests/unit/test_local_implementer.py
git commit -m "feat(implementer): add search/replace model, applier, target validator"
```

---

### Task 2: Cut LocalImplementer over to search/replace; remove full-file path

Flips `ImplementerPatch`, the implementer wiring, and the test helpers to the new format; deletes the now-dead `FileEdit` / `validate_edit_targets`.

**Files:**
- Modify: `src/ai_team/implementation/local.py`
- Modify: `src/ai_team/implementation/diff.py` (delete `FileEdit`, `validate_edit_targets`)
- Modify: `tests/unit/test_local_implementer.py` (migrate helpers + apply tests)

**Interfaces:**
- Consumes (from Task 1): `SearchReplaceEdit`, `validate_search_replace_targets`, `apply_search_replace_edits`, `SearchReplaceError`.
- Produces: `ImplementerPatch` with field `edits: list[SearchReplaceEdit]` (was `files: list[FileEdit]`); `LocalImplementer.implement(...)` unchanged signature and return type.

- [ ] **Step 1: Migrate the implementer's happy-path test to search/replace**

In `tests/unit/test_local_implementer.py`, replace the `edit()` / `patch()` helpers and any full-file `ImplementerPatch(... files=...)` usages:

```python
def sr(path: str, search: str, replace: str) -> SearchReplaceEdit:
    return SearchReplaceEdit(path=path, search=search, replace=replace)


def patch(edits: list[SearchReplaceEdit], summary: str = "change app") -> ImplementerPatch:
    return ImplementerPatch(summary=summary, edits=edits, confidence=0.7)
```

Update the existing success test to edit the seeded `src/app.py` (`init_repo` writes `print('old')\n`):

```python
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
```

(The existing tests pass `roles_dir=Path("config/roles")` directly — match that.)

- [ ] **Step 2: Run the migrated test to verify it fails**

Run: `uv run pytest tests/unit/test_local_implementer.py::test_implement_applies_and_validates -v`
Expected: FAIL — `TypeError`/`ValidationError`: `ImplementerPatch` has no field `edits` (still `files`).

- [ ] **Step 3: Update `ImplementerPatch` and imports in `local.py`**

In `src/ai_team/implementation/local.py`:

Replace the import line
```python
from .diff import DiffPolicyError, FileEdit, validate_edit_targets
```
with
```python
from .apply import SearchReplaceError, apply_search_replace_edits
from .diff import DiffPolicyError, SearchReplaceEdit, validate_search_replace_targets
```

Change the model field:
```python
class ImplementerPatch(BaseModel):
    """Structured model output carrying anchor-based search/replace edits."""

    model_config = ConfigDict(extra="forbid")

    summary: str
    edits: list[SearchReplaceEdit]
    confidence: float = Field(ge=0.0, le=1.0)
```

- [ ] **Step 4: Rewire the `implement()` loop to the applier**

In `LocalImplementer.implement`, replace the try body that validates + applies:

```python
            try:
                patch = self._request_patch(contract, worktree, prior_failure=prior_failure)
                validate_search_replace_targets(contract, patch.edits)
                created = apply_search_replace_edits(worktree, patch.edits)
            except (DiffPolicyError, GatewayError, SearchReplaceError, LocalImplementationError) as exc:
                last_issue = str(exc)
                prior_failure = last_issue
                continue
```

In the validation-failure branch, revert using the edits' paths:

```python
            self._revert_edits(worktree, patch.edits, created)
```

- [ ] **Step 5: Replace `_apply_edits` and retype `_revert_edits`**

Delete the whole `_apply_edits` method (its writing responsibility now lives in `apply.py`). Update `_revert_edits` to accept the new edit type and dedupe paths (multiple blocks can touch one file):

```python
    def _revert_edits(
        self, worktree: Path, edits: list[SearchReplaceEdit], created: Sequence[str]
    ) -> None:
        """Undo one attempt's writes, leaving the worktree as clean as HEAD."""
        created_set = set(created)
        for path in sorted({edit.path for edit in edits}):
            if path in created_set:
                target = (worktree / path).resolve()
                if target.exists() and not escapes_root(target, worktree):
                    target.unlink()
            else:
                self._run_git(["git", "checkout", "HEAD", "--", path], worktree)
```

Note: `created` from `apply_search_replace_edits` is a list of posix relative paths, matching `edit.path` values seeded by the model — the `created_set` membership test lines up.

- [ ] **Step 6: Run the migrated implementer test**

Run: `uv run pytest tests/unit/test_local_implementer.py::test_implement_applies_and_validates -v`
Expected: PASS.

- [ ] **Step 7: Delete dead `FileEdit` / `validate_edit_targets` and their tests**

In `src/ai_team/implementation/diff.py`, delete the `FileEdit` class and the `validate_edit_targets` function.

In `tests/unit/test_local_implementer.py`, delete tests that reference `FileEdit` / `validate_edit_targets` (the old `test_validate_edit_targets_*` group and the old `edit()` helper), and remove `FileEdit` / `validate_edit_targets` from the imports. Keep `count_changed_diff_lines`, `parse_unified_diff`, `enforce_diff_policy` and their tests untouched.

Grep to confirm no references remain:

Run: `uv run python -c "import ai_team.implementation.local, ai_team.implementation.diff"` and `grep -rn "FileEdit\|validate_edit_targets" src tests`
Expected: import succeeds; grep returns nothing.

- [ ] **Step 8: Lint, typecheck, full suite**

Run: `uv run ruff check src tests && uv run mypy --strict src tests && uv run pytest -q`
Expected: clean; all tests pass.

- [ ] **Step 9: Commit**

```bash
git add src/ai_team/implementation/local.py src/ai_team/implementation/diff.py tests/unit/test_local_implementer.py
git commit -m "feat(implementer): cut over to search/replace format; drop full-file path"
```

---

### Task 3: Show allowed files in full as edit context

Removes the per-file 4000-char truncation that contradicted full-file output and still matters for verbatim quoting.

**Files:**
- Modify: `src/ai_team/implementation/local.py` (`_file_context`, constant)
- Modify: `tests/unit/test_local_implementer.py`

**Interfaces:**
- Consumes: existing `LocalImplementer._file_context` and `_MAX_FILE_CONTEXT_CHARS`.
- Produces: allowed files appear in `file_context` with full content (bounded only by the global `max_input_chars`).

- [ ] **Step 1: Write the failing context test**

Add to `tests/unit/test_local_implementer.py`:

```python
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
```

- [ ] **Step 2: Run it to verify it fails**

Run: `uv run pytest tests/unit/test_local_implementer.py::test_file_context_shows_large_allowed_file_in_full -v`
Expected: FAIL — content is truncated to ~4000 chars by `cap_text`.

- [ ] **Step 3: Drop the per-file cap in `_file_context`**

In `src/ai_team/implementation/local.py`, change the context append from:

```python
                contexts.append({"path": rel, "content": cap_text(text, _MAX_FILE_CONTEXT_CHARS)})
```
to:

```python
                # Full content: with search/replace the model must quote regions
                # verbatim. The overall prompt is still bounded by max_input_chars.
                contexts.append({"path": rel, "content": text})
```

Delete the now-unused `_MAX_FILE_CONTEXT_CHARS = 4000` constant. Leave `_MAX_CONTEXT_FILES` and the hidden/binary/forbidden/symlink filters unchanged.

- [ ] **Step 4: Run the context test**

Run: `uv run pytest tests/unit/test_local_implementer.py::test_file_context_shows_large_allowed_file_in_full -v`
Expected: PASS.

- [ ] **Step 5: Lint, typecheck, full suite**

Run: `uv run ruff check src tests && uv run mypy --strict src tests && uv run pytest -q`
Expected: clean; all tests pass. (If `cap_text` is now unused in `local.py`, drop it from that import to keep ruff clean.)

- [ ] **Step 6: Commit**

```bash
git add src/ai_team/implementation/local.py tests/unit/test_local_implementer.py
git commit -m "feat(implementer): show allowed files in full as search/replace context"
```

---

### Task 4: Rewrite the implementer role prompt

**Files:**
- Modify: `config/roles/implementer.md`

**Interfaces:** none (prompt text; validated end-to-end by the Task 2 tests and manual review).

- [ ] **Step 1: Replace the format sections**

In `config/roles/implementer.md`, replace the "Output (structured JSON — full file contents)" and "Full-file format (REQUIRED)" sections with:

```markdown
## Output (structured JSON — search/replace edits)
Return only structured JSON matching the provided schema:
- `summary`: concise description of the intended change.
- `edits`: a list of edit blocks. Each entry has:
  - `path`: the file path, relative to the repository root (e.g. `src/app.py`).
  - `search`: a snippet copied **verbatim** from the current file that uniquely
    locates where to change. Leave it **empty** (`""`) to create a new file.
  - `replace`: the exact text to put in place of `search`. Leave it **empty** to
    delete the matched text.
- `confidence`: number from 0.0 to 1.0.

## Search/Replace format (REQUIRED)
Do NOT produce a diff, patch, or whole-file rewrite. Emit only the small regions
you change.

- To edit existing code: copy enough consecutive lines into `search` that they
  appear **exactly once** in the file (include surrounding lines if a snippet
  would otherwise be ambiguous). Put the final text in `replace`, including the
  indentation you want — the matched lines are replaced whole.
- To create a new file: set `search` to `""` and put the full file content in
  `replace`.
- To delete code: put the lines in `search` and set `replace` to `""`.
- Use one edit block per contiguous change; you may include several blocks for
  the same file. Do not write line numbers, `@@` hunks, or `+`/`-` markers.

Example:

​```json
{
  "summary": "Return absolute value from gcd",
  "edits": [
    {"path": "mathutils.py", "search": "    return a\n", "replace": "    return abs(a)\n"},
    {"path": "README.md", "search": "", "replace": "# Utils\n\nMath helpers.\n"}
  ],
  "confidence": 0.9
}
​```
```

(Remove the backtick-escaping zero-width joiners shown above; write normal fenced code.) Keep the "## Constraints" section as-is.

- [ ] **Step 2: Verify the prompt still loads**

Run: `uv run python -c "from pathlib import Path; from ai_team.agents.roles import load_role_prompt; from ai_team.domain.enums import Role; print(load_role_prompt(Role.IMPLEMENTER, Path('config/roles'))[:80])"`
Expected: prints the first line of the role prompt without error.

- [ ] **Step 3: Full suite (guards against a broken prompt reference)**

Run: `uv run pytest -q`
Expected: all tests pass.

- [ ] **Step 4: Commit**

```bash
git add config/roles/implementer.md
git commit -m "docs(roles): rewrite implementer prompt for search/replace format"
```

---

## Self-Review Notes

- **Spec coverage:** §1 schema → Task 1 (model) + Task 2 (cutover); §2 applier/tiered match → Task 1; §3 policy validation → Task 1 (`validate_search_replace_targets`) + Task 2 (delete old); §4 context cap → Task 3; §5 role prompt → Task 4; §6 tests → distributed across tasks. Post-apply diff-size/deleted-test guards are untouched (still in the pipeline) — no task needed, verified by existing green suite.
- **Type consistency:** `SearchReplaceEdit{path, search, replace}`, `apply_search_replace_edits(worktree, edits) -> list[str]`, `validate_search_replace_targets(contract, edits) -> None`, `ImplementerPatch.edits` used consistently across tasks.
- **Fail-closed:** every non-unique/no-match/new-file-exists/no-op path raises `SearchReplaceError` caught by `implement()` and routed to retry (Task 2 Step 4).
