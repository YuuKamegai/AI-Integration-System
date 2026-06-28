# Slice 3 — Read-only Agents Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Add the first local-LLM read-only agents (`repository_scout`, `summarize_test_failure`, `review_diff`) that never modify files, return structured JSON, verify their own output against real files, and record per-run eval data.

**Architecture:** A common `ReadOnlyAgent` ABC runs a fixed pipeline — deterministic input collection → input cap → role-prompt (Markdown) → existing `OllamaGateway` structured call → file-existence post-verification → eval recording. Three concrete agents differ only in collection, schema, and which output fields hold file paths. A `task run-readonly` CLI command wires it together.

**Tech Stack:** Python 3.12+, Pydantic v2, Typer, httpx (existing `OllamaGateway`), structlog, PyYAML, pytest. Package manager `uv`.

## Global Constraints

- Python `>=3.12`; all new code must pass `uv run ruff check .` and `uv run mypy` (mypy `strict = true`) with zero errors — the repo is currently clean and must stay clean.
- Model names / base_url / timeouts come only from `config/` (never hardcoded). Reuse `ModelConfig.from_models_yaml`.
- Agents are strictly read-only: they must not write any file except eval logs under `.ai-team/reports/eval/`.
- Secrets never enter LLM context or logs: file collection must exclude `.env*` and the configured exclude dirs/extensions.
- Never trust an LLM self-report: every output is post-verified; hallucinated file paths set `trustworthy=False` — they are never silently accepted.
- All new Pydantic models use `model_config = ConfigDict(extra="forbid")`; `confidence` fields are `Field(ge=0.0, le=1.0)`.
- Imports use `from __future__ import annotations` (match existing files).
- **Git:** the repo may not be initialised yet. Before the first commit run: `git rev-parse --git-dir 2>/dev/null || git init` and, if on no feature branch, `git checkout -b ai/slice-3-read-only-agents`. Never commit to `main` directly. If `git` is unavailable, skip commit steps but still run the full check command (`uv run pytest && uv run ruff check . && uv run mypy`) at each commit point.
- Run commands from the repo root `C:\Users\yuu18\ai-agent-integration`. Tests are collected from `tests/` with `pythonpath = ["src"]` (configured in `pyproject.toml`).

---

## File Structure

```
src/ai_team/agents/
  base.py        # NEW: ReadOnlyAgent(ABC), ReadOnlyOutcome[T], StructuredGateway, AgentContext, cap_text, chunk_text
  schemas.py     # NEW: ErrorCategory, RepoScoutResult, TestFailureSummary, DiffReviewResult
  read_only.py   # NEW: RepositoryScout, LogAnalyst, Reviewer, build_agent
  file_lister.py # NEW: list_files (deterministic fs walk, optional git)
  roles.py       # NEW: load_role_prompt
  eval.py        # NEW: compute_input_hash, record_run, read_eval_runs
src/ai_team/agents/settings.py  # NEW: AgentSettings + loader
config/agents.yaml              # NEW: read-only agent settings
config/roles/repository-scout.md  # MODIFY: real prompt
config/roles/log-analyst.md       # MODIFY: real prompt
config/roles/reviewer.md          # MODIFY: real prompt
src/ai_team/cli.py                # MODIFY: add `task run-readonly`
task.md                           # MODIFY: mark Slice 3 progress
tests/unit/test_agent_settings.py       # NEW
tests/unit/test_file_lister.py          # NEW
tests/unit/test_roles.py                # NEW
tests/unit/test_agent_schemas.py        # NEW
tests/unit/test_agent_eval.py           # NEW
tests/unit/test_read_only_base.py       # NEW
tests/unit/test_read_only_agents.py     # NEW
tests/integration/test_run_readonly_cli.py  # NEW
```

---

### Task 1: Agent settings + `config/agents.yaml`

**Files:**
- Create: `src/ai_team/agents/settings.py`
- Create: `config/agents.yaml`
- Test: `tests/unit/test_agent_settings.py`

**Interfaces:**
- Produces: `AgentSettings` (Pydantic model) with fields `max_input_chars:int=24000`, `max_file_bytes:int=200000`, `chunk_chars:int=8000`, `file_lister:str="auto"`, `exclude_dirs:list[str]`, `exclude_extensions:list[str]`; classmethod `AgentSettings.load(config_dir: Path) -> AgentSettings` (returns defaults when `agents.yaml` absent, else validates the `read_only:` sub-mapping).

- [ ] **Step 1: Write the failing test**

```python
# tests/unit/test_agent_settings.py
from __future__ import annotations

from pathlib import Path

from ai_team.agents.settings import AgentSettings


def test_defaults_when_file_absent(tmp_path: Path) -> None:
    s = AgentSettings.load(tmp_path)
    assert s.max_input_chars == 24000
    assert s.file_lister == "auto"
    assert ".git" in s.exclude_dirs
    assert ".png" in s.exclude_extensions


def test_loads_read_only_section(tmp_path: Path) -> None:
    (tmp_path / "agents.yaml").write_text(
        "read_only:\n  max_input_chars: 100\n  file_lister: fs\n",
        encoding="utf-8",
    )
    s = AgentSettings.load(tmp_path)
    assert s.max_input_chars == 100
    assert s.file_lister == "fs"
    # untouched keys keep defaults
    assert s.chunk_chars == 8000
```

- [ ] **Step 2: Run test to verify it fails**

Run: `uv run pytest tests/unit/test_agent_settings.py -v`
Expected: FAIL with `ModuleNotFoundError: No module named 'ai_team.agents.settings'`

- [ ] **Step 3: Write minimal implementation**

```python
# src/ai_team/agents/settings.py
"""Slice 3 — settings for read-only agents (input caps, file-collection rules)."""

from __future__ import annotations

from pathlib import Path

import yaml
from pydantic import BaseModel, ConfigDict, Field

_DEFAULT_EXCLUDE_DIRS = [".git", ".worktrees", "node_modules", "__pycache__", ".venv", "dist", "build"]
_DEFAULT_EXCLUDE_EXTENSIONS = [
    ".png", ".jpg", ".jpeg", ".gif", ".pdf", ".zip", ".gz", ".exe", ".bin", ".so", ".dll",
]


class AgentSettings(BaseModel):
    """Read-only agent configuration. Sourced from ``config/agents.yaml`` (optional)."""

    model_config = ConfigDict(extra="forbid")

    max_input_chars: int = Field(default=24000, gt=0)
    max_file_bytes: int = Field(default=200000, gt=0)
    chunk_chars: int = Field(default=8000, gt=0)
    file_lister: str = "auto"  # auto | git | fs
    exclude_dirs: list[str] = Field(default_factory=lambda: list(_DEFAULT_EXCLUDE_DIRS))
    exclude_extensions: list[str] = Field(default_factory=lambda: list(_DEFAULT_EXCLUDE_EXTENSIONS))

    @classmethod
    def load(cls, config_dir: Path) -> AgentSettings:
        path = config_dir / "agents.yaml"
        if not path.exists():
            return cls()
        data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
        section = data.get("read_only") if isinstance(data, dict) else None
        return cls.model_validate(section or {})
```

- [ ] **Step 4: Create `config/agents.yaml`**

```yaml
# config/agents.yaml
# Read-only agent settings (Slice 3). Optional: code defaults apply if this file is absent.
read_only:
  max_input_chars: 24000
  max_file_bytes: 200000
  chunk_chars: 8000
  file_lister: auto            # auto | git | fs
  exclude_dirs: [.git, .worktrees, node_modules, __pycache__, .venv, dist, build]
  exclude_extensions: [.png, .jpg, .jpeg, .gif, .pdf, .zip, .gz, .exe, .bin, .so, .dll]
```

- [ ] **Step 5: Run test + checks to verify pass**

Run: `uv run pytest tests/unit/test_agent_settings.py -v && uv run ruff check src/ai_team/agents/settings.py && uv run mypy`
Expected: PASS, ruff clean, mypy clean

- [ ] **Step 6: Commit**

```bash
git add src/ai_team/agents/settings.py config/agents.yaml tests/unit/test_agent_settings.py
git commit -m "feat(slice3): add AgentSettings and config/agents.yaml"
```

---

### Task 2: Deterministic file lister

**Files:**
- Create: `src/ai_team/agents/file_lister.py`
- Test: `tests/unit/test_file_lister.py`

**Interfaces:**
- Consumes: `AgentSettings` (Task 1).
- Produces: `list_files(root: Path, settings: AgentSettings) -> list[str]` — sorted, relative, POSIX-style paths; excludes hidden files/dirs (name starts with `.`), `settings.exclude_dirs`, `settings.exclude_extensions`, `.env*`, and files larger than `settings.max_file_bytes`. Uses an fs walk (the `git`/`auto` strategies are out of scope for this task and treated as fs).

- [ ] **Step 1: Write the failing test**

```python
# tests/unit/test_file_lister.py
from __future__ import annotations

from pathlib import Path

from ai_team.agents.file_lister import list_files
from ai_team.agents.settings import AgentSettings


def _make_tree(root: Path) -> None:
    (root / "src").mkdir()
    (root / "src" / "app.py").write_text("print('hi')", encoding="utf-8")
    (root / "README.md").write_text("# readme", encoding="utf-8")
    (root / ".env").write_text("SECRET=1", encoding="utf-8")
    (root / ".hidden").mkdir()
    (root / ".hidden" / "x.py").write_text("x", encoding="utf-8")
    (root / "__pycache__").mkdir()
    (root / "__pycache__" / "c.pyc").write_text("c", encoding="utf-8")
    (root / "logo.png").write_text("binary", encoding="utf-8")


def test_lists_only_safe_text_files_sorted(tmp_path: Path) -> None:
    _make_tree(tmp_path)
    files = list_files(tmp_path, AgentSettings())
    assert files == ["README.md", "src/app.py"]


def test_excludes_secrets_hidden_and_binary(tmp_path: Path) -> None:
    _make_tree(tmp_path)
    files = list_files(tmp_path, AgentSettings())
    assert ".env" not in files
    assert ".hidden/x.py" not in files
    assert "__pycache__/c.pyc" not in files
    assert "logo.png" not in files


def test_respects_max_file_bytes(tmp_path: Path) -> None:
    (tmp_path / "big.txt").write_text("a" * 50, encoding="utf-8")
    (tmp_path / "small.txt").write_text("a", encoding="utf-8")
    files = list_files(tmp_path, AgentSettings(max_file_bytes=10))
    assert files == ["small.txt"]
```

- [ ] **Step 2: Run test to verify it fails**

Run: `uv run pytest tests/unit/test_file_lister.py -v`
Expected: FAIL with `ModuleNotFoundError: No module named 'ai_team.agents.file_lister'`

- [ ] **Step 3: Write minimal implementation**

```python
# src/ai_team/agents/file_lister.py
"""Slice 3 — deterministic repository file enumeration.

File lists come from the filesystem, never from an LLM (CLAUDE.md §2). Hidden
files/dirs, configured exclude dirs/extensions, ``.env*`` and oversized files are
skipped so secrets and binaries never reach the model.
"""

from __future__ import annotations

from pathlib import Path

from .settings import AgentSettings


def _is_secret_name(name: str) -> bool:
    return name == ".env" or name.startswith(".env.")


def list_files(root: Path, settings: AgentSettings) -> list[str]:
    """Return sorted relative POSIX paths of collectable text files under ``root``."""
    exclude_dirs = set(settings.exclude_dirs)
    exclude_exts = {e.lower() for e in settings.exclude_extensions}
    results: list[str] = []

    for path in root.rglob("*"):
        if not path.is_file():
            continue
        rel_parts = path.relative_to(root).parts
        # skip if any path segment is hidden, a secret, or an excluded dir
        if any(part.startswith(".") and not _is_secret_name(part) for part in rel_parts[:-1]):
            continue
        if any(part in exclude_dirs for part in rel_parts):
            continue
        name = path.name
        if name.startswith(".") and not _is_secret_name(name):
            continue
        if _is_secret_name(name):
            continue
        if path.suffix.lower() in exclude_exts:
            continue
        try:
            if path.stat().st_size > settings.max_file_bytes:
                continue
        except OSError:
            continue
        results.append("/".join(rel_parts))

    return sorted(results)
```

- [ ] **Step 4: Run test + checks to verify pass**

Run: `uv run pytest tests/unit/test_file_lister.py -v && uv run ruff check src/ai_team/agents/file_lister.py && uv run mypy`
Expected: PASS, ruff clean, mypy clean

- [ ] **Step 5: Commit**

```bash
git add src/ai_team/agents/file_lister.py tests/unit/test_file_lister.py
git commit -m "feat(slice3): add deterministic file_lister"
```

---

### Task 3: Role-prompt loader + real role prompts

**Files:**
- Create: `src/ai_team/agents/roles.py`
- Modify: `config/roles/repository-scout.md`, `config/roles/log-analyst.md`, `config/roles/reviewer.md`
- Test: `tests/unit/test_roles.py`

**Interfaces:**
- Consumes: `Role` enum from `ai_team.domain.enums`.
- Produces: `load_role_prompt(role: Role, roles_dir: Path) -> str` — reads `roles_dir/<role.value>.md`, raises `FileNotFoundError` if missing and `ValueError` if empty.

- [ ] **Step 1: Write the failing test**

```python
# tests/unit/test_roles.py
from __future__ import annotations

from pathlib import Path

import pytest

from ai_team.agents.roles import load_role_prompt
from ai_team.domain.enums import Role

_ROLES_DIR = Path("config/roles")


def test_loads_repository_scout_prompt() -> None:
    text = load_role_prompt(Role.REPOSITORY_SCOUT, _ROLES_DIR)
    assert text.strip()
    assert "TODO" not in text  # placeholder must be gone


@pytest.mark.parametrize("role", [Role.REPOSITORY_SCOUT, Role.LOG_ANALYST, Role.REVIEWER])
def test_mvp_role_prompts_have_no_placeholder(role: Role) -> None:
    text = load_role_prompt(role, _ROLES_DIR)
    assert "Placeholder" not in text
    assert "TODO" not in text


def test_missing_role_file_raises(tmp_path: Path) -> None:
    with pytest.raises(FileNotFoundError):
        load_role_prompt(Role.REVIEWER, tmp_path)
```

- [ ] **Step 2: Run test to verify it fails**

Run: `uv run pytest tests/unit/test_roles.py -v`
Expected: FAIL — `ModuleNotFoundError: No module named 'ai_team.agents.roles'` (and, once the loader exists, the placeholder assertions fail until the `.md` files are rewritten)

- [ ] **Step 3: Write the loader**

```python
# src/ai_team/agents/roles.py
"""Slice 3 — load version-controlled role prompts from Markdown (never hardcoded)."""

from __future__ import annotations

from pathlib import Path

from ..domain.enums import Role


def load_role_prompt(role: Role, roles_dir: Path) -> str:
    """Read ``roles_dir/<role>.md`` as the agent system prompt."""
    path = roles_dir / f"{role.value}.md"
    if not path.exists():
        raise FileNotFoundError(f"role prompt not found: {path}")
    text = path.read_text(encoding="utf-8")
    if not text.strip():
        raise ValueError(f"role prompt is empty: {path}")
    return text
```

- [ ] **Step 4: Rewrite `config/roles/repository-scout.md`**

```markdown
# Role: repository-scout

You are a read-only repository scout. You never modify files and never run commands.

## Objective
From a list of real repository file paths and a stated objective, identify the files,
symbols, and dependencies most relevant to the objective, and summarise the repo's
structure. You help a planner decide where to work.

## Inputs (provided by orchestrator)
- `Objective`: the goal the planner is pursuing.
- `Repository files`: the complete list of real, relative file paths. This is the
  ground truth — every file you name MUST come from this list verbatim.

## Output (structured JSON)
Return an object with:
- `summary`: a short prose summary of the repository structure relevant to the objective.
- `candidate_files`: relative paths (from the provided list) most worth reading. Do not invent paths.
- `symbols`: likely-relevant function/class/symbol names (best-effort; may be empty).
- `dependencies`: notable external dependencies or internal modules involved (may be empty).
- `unresolved_questions`: anything you could not determine from the inputs.
- `confidence`: 0.0–1.0, your confidence in the candidate selection.

## Constraints
- Do not invent file paths; only reference files from the provided list.
- Do not request secrets or `.env` contents.
- Do not claim to have read file contents you were not given.
```

- [ ] **Step 5: Rewrite `config/roles/log-analyst.md`**

```markdown
# Role: log-analyst

You are a read-only test-log analyst. You never modify files and never run commands.

## Objective
Summarise a test/CI log, classify the dominant error, propose root-cause candidates,
and suggest the next places to investigate.

## Inputs (provided by orchestrator)
- `Test log`: raw test output. It may be truncated (head + tail) — note that in your reasoning.

## Output (structured JSON)
Return an object with:
- `summary`: a concise summary of what failed and why — NOT the full log.
- `failing_tests`: identifiers/paths of failing tests, taken only from the log text.
- `error_category`: one of `assertion`, `import`, `syntax`, `timeout`, `fixture`,
  `dependency`, `runtime`, `unknown`.
- `root_cause_candidates`: ranked hypotheses for the failure.
- `next_investigation`: concrete next steps or files to inspect.
- `confidence`: 0.0–1.0.

## Constraints
- Return a summary, never echo the full log back.
- Only reference test names/paths that appear in the log.
- Do not request secrets or `.env` contents.
```

- [ ] **Step 6: Rewrite `config/roles/reviewer.md`**

```markdown
# Role: reviewer

You are a read-only first-pass diff reviewer. You never modify files and never run commands.

## Objective
Review a unified diff for likely Task-Contract violations, unnecessary changes, and
security concerns, and summarise the change.

## Inputs (provided by orchestrator)
- `Unified diff`: the change to review. The set of changed files is defined by the diff headers.

## Output (structured JSON)
Return an object with:
- `summary`: a short summary of what the diff does.
- `contract_violations`: candidate violations (scope creep, forbidden files, deleted tests, etc.).
- `unnecessary_changes`: changes that appear unrelated to the objective.
- `security_concerns`: injection, secrets, auth/crypto, unsafe shell, etc. (may be empty).
- `referenced_files`: files you reference — each MUST be a file changed in the diff.
- `confidence`: 0.0–1.0.

## Constraints
- Only reference files that appear in the diff headers.
- Do not request secrets or `.env` contents.
- Flag, do not fix — you are read-only.
```

- [ ] **Step 7: Run test + checks to verify pass**

Run: `uv run pytest tests/unit/test_roles.py -v && uv run ruff check src/ai_team/agents/roles.py && uv run mypy`
Expected: PASS, ruff clean, mypy clean

- [ ] **Step 8: Commit**

```bash
git add src/ai_team/agents/roles.py config/roles/repository-scout.md config/roles/log-analyst.md config/roles/reviewer.md tests/unit/test_roles.py
git commit -m "feat(slice3): add role-prompt loader and fill MVP role prompts"
```

---

### Task 4: Result schemas

**Files:**
- Create: `src/ai_team/agents/schemas.py`
- Test: `tests/unit/test_agent_schemas.py`

**Interfaces:**
- Produces: enum `ErrorCategory(str, Enum)` with members `ASSERTION="assertion"`, `IMPORT="import"`, `SYNTAX="syntax"`, `TIMEOUT="timeout"`, `FIXTURE="fixture"`, `DEPENDENCY="dependency"`, `RUNTIME="runtime"`, `UNKNOWN="unknown"`; models `RepoScoutResult`, `TestFailureSummary`, `DiffReviewResult` (all `extra="forbid"`, `confidence` `ge=0.0,le=1.0`). Field names exactly as in the test below.

- [ ] **Step 1: Write the failing test**

```python
# tests/unit/test_agent_schemas.py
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
```

- [ ] **Step 2: Run test to verify it fails**

Run: `uv run pytest tests/unit/test_agent_schemas.py -v`
Expected: FAIL with `ModuleNotFoundError: No module named 'ai_team.agents.schemas'`

- [ ] **Step 3: Write minimal implementation**

```python
# src/ai_team/agents/schemas.py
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
```

- [ ] **Step 4: Run test + checks to verify pass**

Run: `uv run pytest tests/unit/test_agent_schemas.py -v && uv run ruff check src/ai_team/agents/schemas.py && uv run mypy`
Expected: PASS, ruff clean, mypy clean

- [ ] **Step 5: Commit**

```bash
git add src/ai_team/agents/schemas.py tests/unit/test_agent_schemas.py
git commit -m "feat(slice3): add read-only agent result schemas"
```

---

### Task 5: Eval recording

**Files:**
- Create: `src/ai_team/agents/eval.py`
- Test: `tests/unit/test_agent_eval.py`

**Interfaces:**
- Consumes: `Role` enum.
- Produces:
  - `compute_input_hash(role: Role, system_prompt: str, user_prompt: str) -> str` (sha256 hex).
  - `record_run(reports_dir: Path, role: Role, input_hash: str, record: dict[str, Any]) -> None` — appends one JSON line to `reports_dir/eval/<role>/<input_hash>.jsonl`, creating dirs.
  - `read_eval_runs(reports_dir: Path, role: Role, input_hash: str) -> list[dict[str, Any]]` — reads them back ([] if none).

- [ ] **Step 1: Write the failing test**

```python
# tests/unit/test_agent_eval.py
from __future__ import annotations

from pathlib import Path

from ai_team.agents.eval import compute_input_hash, read_eval_runs, record_run
from ai_team.domain.enums import Role


def test_same_input_same_hash() -> None:
    a = compute_input_hash(Role.REVIEWER, "sys", "user")
    b = compute_input_hash(Role.REVIEWER, "sys", "user")
    assert a == b and len(a) == 64


def test_different_input_different_hash() -> None:
    a = compute_input_hash(Role.REVIEWER, "sys", "user")
    b = compute_input_hash(Role.REVIEWER, "sys", "USER2")
    assert a != b


def test_two_runs_same_input_produce_two_records(tmp_path: Path) -> None:
    h = compute_input_hash(Role.REPOSITORY_SCOUT, "sys", "user")
    record_run(tmp_path, Role.REPOSITORY_SCOUT, h, {"confidence": 0.4})
    record_run(tmp_path, Role.REPOSITORY_SCOUT, h, {"confidence": 0.6})
    runs = read_eval_runs(tmp_path, Role.REPOSITORY_SCOUT, h)
    assert len(runs) == 2
    assert [r["confidence"] for r in runs] == [0.4, 0.6]


def test_read_missing_returns_empty(tmp_path: Path) -> None:
    assert read_eval_runs(tmp_path, Role.REVIEWER, "deadbeef") == []
```

- [ ] **Step 2: Run test to verify it fails**

Run: `uv run pytest tests/unit/test_agent_eval.py -v`
Expected: FAIL with `ModuleNotFoundError: No module named 'ai_team.agents.eval'`

- [ ] **Step 3: Write minimal implementation**

```python
# src/ai_team/agents/eval.py
"""Slice 3 — per-run eval recording so result variance for the same input is measurable."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any

from ..domain.enums import Role


def compute_input_hash(role: Role, system_prompt: str, user_prompt: str) -> str:
    """Stable sha256 over the agent's full input (role + both prompts)."""
    h = hashlib.sha256()
    h.update(role.value.encode("utf-8"))
    h.update(b"\x00")
    h.update(system_prompt.encode("utf-8"))
    h.update(b"\x00")
    h.update(user_prompt.encode("utf-8"))
    return h.hexdigest()


def _eval_path(reports_dir: Path, role: Role, input_hash: str) -> Path:
    return reports_dir / "eval" / role.value / f"{input_hash}.jsonl"


def record_run(reports_dir: Path, role: Role, input_hash: str, record: dict[str, Any]) -> None:
    """Append one run record as a JSON line (same input -> same file -> appended line)."""
    path = _eval_path(reports_dir, role, input_hash)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(record, ensure_ascii=False) + "\n")


def read_eval_runs(reports_dir: Path, role: Role, input_hash: str) -> list[dict[str, Any]]:
    """Read back all recorded runs for one input ([] if none)."""
    path = _eval_path(reports_dir, role, input_hash)
    if not path.exists():
        return []
    runs: list[dict[str, Any]] = []
    for line in path.read_text(encoding="utf-8").splitlines():
        if line.strip():
            runs.append(json.loads(line))
    return runs
```

- [ ] **Step 4: Run test + checks to verify pass**

Run: `uv run pytest tests/unit/test_agent_eval.py -v && uv run ruff check src/ai_team/agents/eval.py && uv run mypy`
Expected: PASS, ruff clean, mypy clean

- [ ] **Step 5: Commit**

```bash
git add src/ai_team/agents/eval.py tests/unit/test_agent_eval.py
git commit -m "feat(slice3): add eval recording for read-only agents"
```

---

### Task 6: Read-only agent base (ABC + pipeline)

**Files:**
- Create: `src/ai_team/agents/base.py`
- Test: `tests/unit/test_read_only_base.py`

**Interfaces:**
- Consumes: `GatewayResponse`, `TokenUsage` from `ai_team.agents.gateway`; `AgentSettings`; `Role`; `load_role_prompt`; `compute_input_hash`, `record_run`.
- Produces:
  - `StructuredGateway` (Protocol) with `complete_structured(*, system_prompt, user_prompt, schema_model) -> GatewayResponse[T]`.
  - `AgentContext` dataclass: `repo_root: Path | None = None`, `objective: str = ""`, `log_text: str | None = None`, `diff_text: str | None = None`.
  - `cap_text(text: str, max_chars: int) -> str` (head+tail truncation marker).
  - `chunk_text(text: str, chunk_chars: int) -> list[str]`.
  - `ReadOnlyOutcome[T]` (frozen dataclass): `result: T`, `hallucinated_files: list[str]`, `trustworthy: bool`, `input_hash: str`, `model: str`, `attempts: int`, `response_time_ms: float`, `usage: TokenUsage`.
  - `ReadOnlyAgent(ABC, Generic[T])` with `__init__(self, gateway, settings, roles_dir, reports_dir)`; class attr `role: ClassVar[Role]`; abstract `schema_model` (property → `type[T]`), `gather(ctx) -> tuple[str, set[str]]`, `file_fields(result: T) -> list[str]`; concrete `run(ctx: AgentContext) -> ReadOnlyOutcome[T]`.

- [ ] **Step 1: Write the failing test**

```python
# tests/unit/test_read_only_base.py
from __future__ import annotations

from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field

from ai_team.agents.base import (
    AgentContext,
    ReadOnlyAgent,
    ReadOnlyOutcome,
    cap_text,
    chunk_text,
)
from ai_team.agents.gateway import GatewayResponse, TokenUsage
from ai_team.agents.settings import AgentSettings
from ai_team.domain.enums import Role


class _Out(BaseModel):
    model_config = ConfigDict(extra="forbid")

    summary: str
    files: list[str] = Field(default_factory=list)
    confidence: float = Field(ge=0.0, le=1.0)


class FakeGateway:
    """Returns a canned parsed object; records the prompts it was given."""

    def __init__(self, parsed: _Out) -> None:
        self._parsed = parsed
        self.last_user_prompt: str | None = None

    def complete_structured(self, *, system_prompt: str, user_prompt: str, schema_model: type[_Out]) -> GatewayResponse[_Out]:
        self.last_user_prompt = user_prompt
        return GatewayResponse(
            parsed=self._parsed, raw_output="{}", usage=TokenUsage(),
            response_time_ms=1.0, model="fake-model", attempts=1,
        )


class _DummyAgent(ReadOnlyAgent[_Out]):
    role = Role.REPOSITORY_SCOUT

    @property
    def schema_model(self) -> type[_Out]:
        return _Out

    def gather(self, ctx: AgentContext) -> tuple[str, set[str]]:
        return ctx.objective, {"real.py"}

    def file_fields(self, result: _Out) -> list[str]:
        return list(result.files)


def test_cap_text_truncates_with_marker() -> None:
    capped = cap_text("a" * 100, 20)
    assert "truncated" in capped
    assert len(capped) < 100


def test_cap_text_passthrough_when_small() -> None:
    assert cap_text("short", 100) == "short"


def test_chunk_text_splits() -> None:
    assert chunk_text("abcdef", 2) == ["ab", "cd", "ef"]


def test_run_trustworthy_when_files_known(tmp_path: Path) -> None:
    gw = FakeGateway(_Out(summary="s", files=["real.py"], confidence=0.5))
    agent = _DummyAgent(gw, AgentSettings(), Path("config/roles"), tmp_path)
    outcome = agent.run(AgentContext(objective="do x"))
    assert isinstance(outcome, ReadOnlyOutcome)
    assert outcome.trustworthy is True
    assert outcome.hallucinated_files == []
    assert outcome.model == "fake-model"


def test_run_flags_hallucinated_files(tmp_path: Path) -> None:
    gw = FakeGateway(_Out(summary="s", files=["real.py", "ghost.py"], confidence=0.5))
    agent = _DummyAgent(gw, AgentSettings(), Path("config/roles"), tmp_path)
    outcome = agent.run(AgentContext(objective="do x"))
    assert outcome.hallucinated_files == ["ghost.py"]
    assert outcome.trustworthy is False


def test_run_records_eval(tmp_path: Path) -> None:
    from ai_team.agents.eval import read_eval_runs

    gw = FakeGateway(_Out(summary="s", files=["real.py"], confidence=0.5))
    agent = _DummyAgent(gw, AgentSettings(), Path("config/roles"), tmp_path)
    outcome = agent.run(AgentContext(objective="do x"))
    runs = read_eval_runs(tmp_path, Role.REPOSITORY_SCOUT, outcome.input_hash)
    assert len(runs) == 1
    assert runs[0]["confidence"] == 0.5


def test_run_caps_input_before_gateway(tmp_path: Path) -> None:
    gw = FakeGateway(_Out(summary="s", files=["real.py"], confidence=0.5))
    agent = _DummyAgent(gw, AgentSettings(max_input_chars=10), Path("config/roles"), tmp_path)
    agent.run(AgentContext(objective="x" * 100))
    assert gw.last_user_prompt is not None
    assert len(gw.last_user_prompt) <= 60  # capped (10) + truncation marker
```

- [ ] **Step 2: Run test to verify it fails**

Run: `uv run pytest tests/unit/test_read_only_base.py -v`
Expected: FAIL with `ModuleNotFoundError: No module named 'ai_team.agents.base'`

- [ ] **Step 3: Write minimal implementation**

```python
# src/ai_team/agents/base.py
"""Slice 3 — read-only agent base class and fixed pipeline (plan §11, CLAUDE.md §2).

Every agent runs the same steps: deterministic gather -> input cap -> role prompt ->
structured gateway call -> file-existence post-verification -> eval record. The base
class owns verification and recording so an agent cannot skip them.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass
from pathlib import Path
from typing import ClassVar, Generic, Protocol, TypeVar

from pydantic import BaseModel

from ..domain.enums import Role
from .eval import compute_input_hash, record_run
from .gateway import GatewayResponse, TokenUsage
from .roles import load_role_prompt
from .settings import AgentSettings

T = TypeVar("T", bound=BaseModel)


class StructuredGateway(Protocol):
    """Subset of OllamaGateway the agents depend on (so tests can fake it)."""

    def complete_structured(
        self, *, system_prompt: str, user_prompt: str, schema_model: type[T]
    ) -> GatewayResponse[T]: ...


@dataclass
class AgentContext:
    """All possible read-only agent inputs; each agent reads only what it needs."""

    repo_root: Path | None = None
    objective: str = ""
    log_text: str | None = None
    diff_text: str | None = None


@dataclass(frozen=True)
class ReadOnlyOutcome(Generic[T]):
    """An agent's parsed result plus verification and telemetry."""

    result: T
    hallucinated_files: list[str]
    trustworthy: bool
    input_hash: str
    model: str
    attempts: int
    response_time_ms: float
    usage: TokenUsage


def cap_text(text: str, max_chars: int) -> str:
    """Truncate to ``max_chars`` keeping head and tail, with an explicit marker."""
    if len(text) <= max_chars:
        return text
    half = max(1, max_chars // 2)
    dropped = len(text) - 2 * half
    return f"{text[:half]}\n...[truncated {dropped} chars]...\n{text[-half:]}"


def chunk_text(text: str, chunk_chars: int) -> list[str]:
    """Split ``text`` into ``chunk_chars``-sized pieces."""
    if not text:
        return [""]
    return [text[i : i + chunk_chars] for i in range(0, len(text), chunk_chars)]


class ReadOnlyAgent(ABC, Generic[T]):
    """Base class for read-only agents."""

    role: ClassVar[Role]

    def __init__(
        self,
        gateway: StructuredGateway,
        settings: AgentSettings,
        roles_dir: Path,
        reports_dir: Path,
    ) -> None:
        self._gateway = gateway
        self._settings = settings
        self._roles_dir = roles_dir
        self._reports_dir = reports_dir

    @property
    def settings(self) -> AgentSettings:
        return self._settings

    @property
    @abstractmethod
    def schema_model(self) -> type[T]: ...

    @abstractmethod
    def gather(self, ctx: AgentContext) -> tuple[str, set[str]]:
        """Return ``(user_prompt_body, known_files)`` collected deterministically."""

    @abstractmethod
    def file_fields(self, result: T) -> list[str]:
        """Return the output paths to verify against the known-files set."""

    def run(self, ctx: AgentContext) -> ReadOnlyOutcome[T]:
        body, known = self.gather(ctx)
        body = cap_text(body, self._settings.max_input_chars)
        system_prompt = load_role_prompt(self.role, self._roles_dir)
        response = self._gateway.complete_structured(
            system_prompt=system_prompt, user_prompt=body, schema_model=self.schema_model
        )
        hallucinated = self._verify(response.parsed, known, ctx.repo_root)
        input_hash = compute_input_hash(self.role, system_prompt, body)
        outcome = ReadOnlyOutcome(
            result=response.parsed,
            hallucinated_files=hallucinated,
            trustworthy=not hallucinated,
            input_hash=input_hash,
            model=response.model,
            attempts=response.attempts,
            response_time_ms=response.response_time_ms,
            usage=response.usage,
        )
        record_run(
            self._reports_dir,
            self.role,
            input_hash,
            {
                "model": outcome.model,
                "confidence": response.parsed.model_dump().get("confidence"),
                "hallucinated_files": hallucinated,
                "trustworthy": outcome.trustworthy,
                "response_time_ms": outcome.response_time_ms,
                "usage": outcome.usage.model_dump(),
                "result": response.parsed.model_dump(mode="json"),
            },
        )
        return outcome

    def _verify(self, result: T, known: set[str], repo_root: Path | None) -> list[str]:
        hallucinated: list[str] = []
        for raw in self.file_fields(result):
            norm = raw.replace("\\", "/")
            if norm in known:
                continue
            if repo_root is not None and (repo_root / norm).exists():
                continue
            hallucinated.append(raw)
        return hallucinated
```

- [ ] **Step 4: Run test + checks to verify pass**

Run: `uv run pytest tests/unit/test_read_only_base.py -v && uv run ruff check src/ai_team/agents/base.py && uv run mypy`
Expected: PASS, ruff clean, mypy clean

- [ ] **Step 5: Commit**

```bash
git add src/ai_team/agents/base.py tests/unit/test_read_only_base.py
git commit -m "feat(slice3): add ReadOnlyAgent base pipeline"
```

---

### Task 7: Concrete agents + `build_agent`

**Files:**
- Create: `src/ai_team/agents/read_only.py`
- Test: `tests/unit/test_read_only_agents.py`

**Interfaces:**
- Consumes: everything from Tasks 1–6 plus `RepoScoutResult`, `TestFailureSummary`, `DiffReviewResult` (Task 4) and `list_files` (Task 2).
- Produces:
  - `RepositoryScout(ReadOnlyAgent[RepoScoutResult])`, `LogAnalyst(ReadOnlyAgent[TestFailureSummary])`, `Reviewer(ReadOnlyAgent[DiffReviewResult])`.
  - `build_agent(role: Role, gateway: StructuredGateway, settings: AgentSettings, roles_dir: Path, reports_dir: Path) -> ReadOnlyAgent[Any]` — raises `ValueError` for non-read-only roles.

- [ ] **Step 1: Write the failing test**

```python
# tests/unit/test_read_only_agents.py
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
```

- [ ] **Step 2: Run test to verify it fails**

Run: `uv run pytest tests/unit/test_read_only_agents.py -v`
Expected: FAIL with `ModuleNotFoundError: No module named 'ai_team.agents.read_only'`

- [ ] **Step 3: Write minimal implementation**

```python
# src/ai_team/agents/read_only.py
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
```

- [ ] **Step 4: Run test + checks to verify pass**

Run: `uv run pytest tests/unit/test_read_only_agents.py -v && uv run ruff check src/ai_team/agents/read_only.py && uv run mypy`
Expected: PASS, ruff clean, mypy clean

- [ ] **Step 5: Commit**

```bash
git add src/ai_team/agents/read_only.py tests/unit/test_read_only_agents.py
git commit -m "feat(slice3): add repository-scout, log-analyst, reviewer agents"
```

---

### Task 8: CLI `task run-readonly`

**Files:**
- Modify: `src/ai_team/cli.py`
- Test: `tests/integration/test_run_readonly_cli.py`

**Interfaces:**
- Consumes: `load_contract` (existing), `AgentSettings`, `build_agent`, `AgentContext`, `ModelConfig.from_models_yaml`, `OllamaGateway`.
- Produces: a Typer command `task run-readonly <contract.yaml> [--log FILE] [--diff FILE]`. A module-level seam `_build_gateway(config_dir: Path) -> StructuredGateway` is monkeypatched in tests so no network is needed.

- [ ] **Step 1: Write the failing test**

```python
# tests/integration/test_run_readonly_cli.py
from __future__ import annotations

from pathlib import Path
from typing import Any

import yaml
from typer.testing import CliRunner

import ai_team.cli as cli
from ai_team.agents.gateway import GatewayResponse, TokenUsage
from ai_team.agents.schemas import RepoScoutResult

runner = CliRunner()


class FakeGateway:
    def complete_structured(self, *, system_prompt: str, user_prompt: str, schema_model: type[Any]) -> GatewayResponse[Any]:
        return GatewayResponse(
            parsed=RepoScoutResult(summary="ok", candidate_files=["app.py"], confidence=0.5),
            raw_output="{}", usage=TokenUsage(), response_time_ms=1.0, model="fake", attempts=1,
        )


def _write_contract(path: Path, repo: Path) -> None:
    contract = {
        "task_id": "TASK-RO", "title": "scout", "role": "repository-scout",
        "objective": "find app", "repository": {"path": str(repo), "base_branch": "main"},
        "allowed_files": [], "forbidden_files": [".env"], "acceptance_criteria": ["x"],
        "commands": [],
        "limits": {"max_changed_files": 1, "max_diff_lines": 1, "max_attempts": 1, "timeout_seconds": 60},
        "risk": {"level": "low", "categories": []},
    }
    path.write_text(yaml.safe_dump(contract), encoding="utf-8")


def test_run_readonly_scout(tmp_path: Path, monkeypatch: Any) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "app.py").write_text("print('x')", encoding="utf-8")
    contract = tmp_path / "c.yaml"
    _write_contract(contract, repo)

    monkeypatch.setattr(cli, "_build_gateway", lambda config_dir: FakeGateway())
    result = runner.invoke(cli.app, ["task", "run-readonly", str(contract)])

    assert result.exit_code == 0, result.output
    assert "trustworthy: True" in result.output
    assert "app.py" in result.output
```

- [ ] **Step 2: Run test to verify it fails**

Run: `uv run pytest tests/integration/test_run_readonly_cli.py -v`
Expected: FAIL with `AttributeError: module 'ai_team.cli' has no attribute '_build_gateway'`

- [ ] **Step 3: Add imports + gateway seam to `src/ai_team/cli.py`**

Add to the import block (after the existing `from .domain...` imports):

```python
from .agents.base import AgentContext, StructuredGateway
from .agents.gateway import ModelConfig, OllamaGateway
from .agents.read_only import build_agent
from .agents.settings import AgentSettings
from .domain.enums import Role
from .settings import load_config
```

Add this module-level helper (below the `_HISTORY_PATH` constant):

```python
_ROLES_DIR = _CONFIG_DIR / "roles"
_REPORTS_DIR = Path(".ai-team/reports")


def _build_gateway(config_dir: Path) -> StructuredGateway:
    """Build an OllamaGateway from models.yaml (seam: monkeypatched in tests)."""
    config = load_config(config_dir)
    model_config = ModelConfig.from_models_yaml(config.models, key="local_default")
    audit_log = _REPORTS_DIR / "ollama-audit.jsonl"
    return OllamaGateway(model_config, audit_log=audit_log)
```

- [ ] **Step 4: Add the `run-readonly` command to `src/ai_team/cli.py`**

Add this command (after `task_validate`):

```python
@task_app.command("run-readonly")
def task_run_readonly(
    path: Path = typer.Argument(..., help="Path to a Task Contract YAML file"),
    log: Path | None = typer.Option(None, "--log", help="Test-log file (log-analyst)"),
    diff: Path | None = typer.Option(None, "--diff", help="Unified-diff file (reviewer)"),
) -> None:
    """Run a read-only agent (repository-scout / log-analyst / reviewer) for a contract."""
    try:
        contract = load_contract(path)
    except FileNotFoundError as exc:
        typer.echo(f"[ERROR] {exc}")
        raise typer.Exit(code=1) from exc

    settings = AgentSettings.load(_CONFIG_DIR)
    gateway = _build_gateway(_CONFIG_DIR)
    try:
        agent = build_agent(contract.role, gateway, settings, _ROLES_DIR, _REPORTS_DIR)
    except ValueError as exc:
        typer.echo(f"[ERROR] {exc}")
        raise typer.Exit(code=1) from exc

    ctx = AgentContext(
        repo_root=Path(contract.repository.path) if contract.role is Role.REPOSITORY_SCOUT else None,
        objective=contract.objective,
        log_text=log.read_text(encoding="utf-8") if log else None,
        diff_text=diff.read_text(encoding="utf-8") if diff else None,
    )
    outcome = agent.run(ctx)

    typer.echo(f"role: {contract.role.value}")
    typer.echo(f"model: {outcome.model}")
    typer.echo(f"trustworthy: {outcome.trustworthy}")
    if outcome.hallucinated_files:
        typer.echo("hallucinated_files (NOT in repo/log/diff):")
        for f in outcome.hallucinated_files:
            typer.echo(f"  - {f}")
    typer.echo("summary:")
    typer.echo(f"  {outcome.result.summary}")
```

- [ ] **Step 5: Run test + full suite + checks to verify pass**

Run: `uv run pytest tests/integration/test_run_readonly_cli.py -v && uv run pytest && uv run ruff check . && uv run mypy`
Expected: PASS (whole suite green), ruff clean, mypy clean

- [ ] **Step 6: Commit**

```bash
git add src/ai_team/cli.py tests/integration/test_run_readonly_cli.py
git commit -m "feat(slice3): wire task run-readonly CLI"
```

---

### Task 9: Mark Slice 3 done in `task.md`

**Files:**
- Modify: `task.md`

**Interfaces:** none (documentation).

- [ ] **Step 1: Run the full verification gate**

Run: `uv run pytest && uv run ruff check . && uv run mypy`
Expected: all tests pass; ruff clean; mypy clean. (Record the pass/fail counts to paste into `task.md`.)

- [ ] **Step 2: Update the Slice 3 section of `task.md`**

Replace the `### Slice 3 — Read-only Agents · Status: not started` block (and check every box) with:

```markdown
### Slice 3 — Read-only Agents  · Status: DONE ✅
- [x] Common agent interface (`ReadOnlyAgent` ABC, fixed gather→cap→prompt→gateway→verify→eval pipeline)
- [x] Role prompts as Markdown in `config/roles/` (repository-scout, log-analyst, reviewer)
- [x] `repository-scout` (file list from fs via `file_lister`, NOT LLM)
- [x] `log-analyst` (`summarize_test_failure`: summary + error classification)
- [x] `reviewer` (`review_diff`: first-pass diff review)
- [x] Structured JSON results (`schemas.py`); per-agent max input size (`AgentSettings`); eval data saved (`eval.py`)
- **MVP scope:** `repository_scout`, `summarize_test_failure`, `review_diff`
- **Accept:** ✅ agents don't write files (tree-digest test) · ✅ candidate files exist
  (verify) · ✅ nonexistent files in output detected (`hallucinated_files`, `trustworthy=False`) ·
  ✅ summaries not full logs (schema + `cap_text`) · ✅ result variance recorded
  (`.ai-team/reports/eval/<role>/<hash>.jsonl`)
- **Code:** `agents/{base,schemas,read_only,file_lister,roles,eval,settings}.py`,
  `config/agents.yaml`, `cli.py` (`task run-readonly`). Tests: see `tests/unit/test_*` +
  `tests/integration/test_run_readonly_cli.py`. ruff + mypy --strict clean.
- **Note:** real-model E2E still needs `ollama pull qwen2.5-coder:7b` (post-Slice-3 checkpoint).
```

Also update line 10's **Current focus** to: `Slice 4 — Git Worktree Manager. (Slices 0–3 complete.)`

- [ ] **Step 3: Commit**

```bash
git add task.md
git commit -m "docs(slice3): mark Slice 3 read-only agents complete"
```

---

## Self-Review

**Spec coverage:**
- §2 architecture (ABC + fixed pipeline) → Task 6. ✓
- §3 core types (`ReadOnlyOutcome`, `StructuredGateway`, `AgentContext`) → Task 6. ✓
- §4 schemas → Task 4. ✓
- §5 per-agent collection + verification → Tasks 2 (lister) + 7 (agents). ✓
- §6 eval/variance → Task 5; exercised in Task 6. ✓
- §7 config → Task 1. ✓
- §8 role prompts → Task 3. ✓
- §9 CLI → Task 8. ✓
- §10 tests (all 9 categories) → distributed across Tasks 1–8; read-only digest (#3) Task 7, eval variance (#6) Tasks 5–6, input cap (#7) Task 6, no-placeholder prompts (#8) Task 3, lister excludes (#9) Task 2. ✓
- §11 acceptance criteria → Task 9 maps each. ✓

**Placeholder scan:** No "TBD/TODO" left in plan code; the only "TODO" strings are inside tests asserting they are ABSENT from role prompts. ✓

**Type consistency:** `complete_structured(*, system_prompt, user_prompt, schema_model)` signature matches `OllamaGateway` and all `FakeGateway`s; `ReadOnlyOutcome` fields consistent across Tasks 6–8; `build_agent(role, gateway, settings, roles_dir, reports_dir)` arg order identical in Tasks 7 and 8; `AgentContext` fields consistent. ✓

No gaps found.
