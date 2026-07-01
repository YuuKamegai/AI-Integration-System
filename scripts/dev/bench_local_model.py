"""Reproducible local-model benchmark for comparing Ollama/CPU vs Lemonade/NPU.

Runs the local implementer against a throwaway target repo for a fixed task
(gcd or calc) and prints a single JSON line with timing, token usage, and
per-validator pass/fail status.

Usage:
    python scripts/dev/bench_local_model.py --config-dir config --task gcd --label ollama-gcd
    python scripts/dev/bench_local_model.py --config-dir config --task calc --label ollama-calc
"""

from __future__ import annotations

import argparse
import json
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any

import yaml

REPO_ROOT = Path(r"C:\Users\yuu18\ai-agent-integration")
sys.path.insert(0, str(REPO_ROOT / "src"))

from ai_team.mcp.server import McpToolService  # noqa: E402
from ai_team.persistence.repository import PersistentOrchestratorStore  # noqa: E402

# ---------------------------------------------------------------------------
# Verbatim file contents for each task (copied from reference scripts)
# ---------------------------------------------------------------------------

GCD_MATHUTILS = (
    'def gcd(a: int, b: int) -> int:\n'
    '    """Return the greatest common divisor of a and b."""\n'
    "    raise NotImplementedError\n"
)

GCD_TEST_MATHUTILS = (
    "from mathutils import gcd\n\n\n"
    "def test_gcd_basic() -> None:\n"
    "    assert gcd(12, 8) == 4\n\n\n"
    "def test_gcd_coprime() -> None:\n"
    "    assert gcd(9, 28) == 1\n\n\n"
    "def test_gcd_zero() -> None:\n"
    "    assert gcd(0, 5) == 5\n"
)

CALC_TOKENIZER_STUB = '''\
from __future__ import annotations


def tokenize(expr: str) -> list[str]:
    """Split an arithmetic expression into tokens.

    Tokens are integer strings and the single-character operators + - * / ( ).
    Whitespace is ignored. Raise ValueError on any unsupported character.
    """
    raise NotImplementedError
'''

CALC_EVALUATOR_STUB = '''\
from __future__ import annotations

from .tokenizer import tokenize

__all__ = ["evaluate"]


def evaluate(expr: str) -> int:
    """Evaluate an integer arithmetic expression.

    Supports + - * / with normal precedence and parentheses. Division is
    integer division truncating toward zero (int(a / b)). Raise ZeroDivisionError
    on divide-by-zero and ValueError on malformed input (bad char, mismatched
    parentheses, or empty expression). Must use tokenize() from .tokenizer.
    """
    _ = tokenize
    raise NotImplementedError
'''

CALC_TESTS = '''\
import pytest

from calc.evaluator import evaluate


def test_precedence() -> None:
    assert evaluate("2 + 3 * 4") == 14


def test_parentheses() -> None:
    assert evaluate("(2 + 3) * 4") == 20


def test_nested() -> None:
    assert evaluate("2 * (3 + (4 - 1))") == 12


def test_division_truncates() -> None:
    assert evaluate("7 / 2") == 3


def test_division_by_zero() -> None:
    with pytest.raises(ZeroDivisionError):
        evaluate("1 / 0")


def test_invalid_char() -> None:
    with pytest.raises(ValueError):
        evaluate("2 & 3")


def test_mismatched_paren() -> None:
    with pytest.raises(ValueError):
        evaluate("(2 + 3")
'''


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def run_git(cwd: Path, *args: str) -> None:
    result = subprocess.run(
        ["git", *args], cwd=cwd, capture_output=True, text=True, check=False, timeout=60
    )
    if result.returncode != 0:
        raise RuntimeError(f"git {' '.join(args)} failed: {result.stderr}")


def rmtree(path: Path) -> None:
    shutil.rmtree(path, ignore_errors=True)


def read_total_tokens(reports_dir: Path) -> int | None:
    """Sum total_tokens from all records in ollama-audit.jsonl, or None if absent."""
    audit_file = reports_dir / "ollama-audit.jsonl"
    if not audit_file.exists():
        return None
    total = 0
    for line in audit_file.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            record = json.loads(line)
            usage = record.get("usage") or {}
            total += int(usage.get("total_tokens", 0))
        except (json.JSONDecodeError, ValueError):
            pass
    return total


# ---------------------------------------------------------------------------
# GCD task
# ---------------------------------------------------------------------------


def setup_gcd(target: Path, linked: Path) -> None:
    (target).mkdir(parents=True)
    (target / "mathutils.py").write_text(GCD_MATHUTILS, encoding="utf-8")
    (target / "test_mathutils.py").write_text(GCD_TEST_MATHUTILS, encoding="utf-8")
    run_git(target, "init")
    run_git(target, "config", "user.email", "demo@example.com")
    run_git(target, "config", "user.name", "Demo")
    run_git(target, "add", ".")
    run_git(target, "commit", "-m", "init: gcd stub + tests")
    run_git(target, "worktree", "add", "-b", f"ai/BENCH-{linked.name}", str(linked))


def gcd_contract(target: Path, label: str) -> dict[str, Any]:
    return {
        "task_id": f"TASK-GCD-{label}",
        "title": "Implement gcd via Euclidean algorithm",
        "role": "implementer",
        "objective": (
            "Implement the gcd(a, b) function in mathutils.py using the Euclidean "
            "algorithm so that every test in test_mathutils.py passes. Replace the "
            "raise NotImplementedError body. Do not modify the test file."
        ),
        "repository": {"path": str(target), "base_branch": "main"},
        "allowed_files": ["mathutils.py"],
        "forbidden_files": [".env*"],
        "acceptance_criteria": [
            "gcd(12, 8) == 4",
            "gcd(9, 28) == 1",
            "gcd(0, 5) == 5",
            "all validators pass",
        ],
        "commands": ["ruff check .", "mypy .", "pytest -q"],
        "limits": {
            "max_changed_files": 2,
            "max_diff_lines": 50,
            "max_attempts": 2,
            "timeout_seconds": 300,
        },
        "risk": {"level": "low", "categories": []},
    }


# ---------------------------------------------------------------------------
# Calc task
# ---------------------------------------------------------------------------


def setup_calc(target: Path, linked: Path, label: str) -> None:
    (target / "calc").mkdir(parents=True)
    (target / "tests").mkdir(parents=True)
    (target / "calc" / "__init__.py").write_text("", encoding="utf-8")
    (target / "calc" / "tokenizer.py").write_text(CALC_TOKENIZER_STUB, encoding="utf-8")
    (target / "calc" / "evaluator.py").write_text(CALC_EVALUATOR_STUB, encoding="utf-8")
    (target / "tests" / "test_calc.py").write_text(CALC_TESTS, encoding="utf-8")
    (target / "conftest.py").write_text("", encoding="utf-8")
    run_git(target, "init")
    run_git(target, "config", "user.email", "demo@example.com")
    run_git(target, "config", "user.name", "Demo")
    run_git(target, "add", ".")
    run_git(target, "commit", "-m", "init: calc stubs + tests")
    run_git(target, "worktree", "add", "-b", f"ai/TASK-CALC-{label}", str(linked))


def calc_contract(target: Path, label: str) -> dict[str, Any]:
    return {
        "task_id": f"TASK-CALC-{label}",
        "title": "Implement infix arithmetic evaluator",
        "role": "implementer",
        "objective": (
            "Implement calc/tokenizer.py (tokenize) and calc/evaluator.py (evaluate) "
            "so every test in tests/test_calc.py passes. evaluate must support + - * / "
            "with correct precedence and parentheses, integer division truncating toward "
            "zero, raise ZeroDivisionError on divide-by-zero, and raise ValueError on "
            "malformed input (bad character, mismatched parentheses, empty). Do not modify "
            "the tests."
        ),
        "repository": {"path": str(target), "base_branch": "main"},
        "allowed_files": ["calc/tokenizer.py", "calc/evaluator.py"],
        "forbidden_files": [".env*", "tests/**"],
        "acceptance_criteria": [
            "operator precedence correct",
            "parentheses supported",
            "integer division truncates",
            "ZeroDivisionError on 1/0",
            "ValueError on bad input",
            "all validators pass",
        ],
        "commands": ["ruff check .", "mypy .", "pytest -q"],
        "limits": {
            "max_changed_files": 2,
            "max_diff_lines": 160,
            "max_attempts": 2,
            "timeout_seconds": 300,
        },
        "risk": {"level": "low", "categories": []},
    }


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Run the local implementer against a throwaway repo and print one JSON result line."
    )
    parser.add_argument(
        "--config-dir",
        required=True,
        help="Path to a config dir (selects backend, e.g. 'config' for Ollama).",
    )
    parser.add_argument(
        "--task",
        required=True,
        choices=["gcd", "calc"],
        help="Which benchmark task to run.",
    )
    parser.add_argument(
        "--label",
        required=True,
        help="Suffix used to name throwaway artifacts (no spaces; use e.g. 'ollama-gcd').",
    )
    parser.add_argument(
        "--work-dir",
        default=None,
        help="Base dir for throwaway artifacts (default: system temp dir).",
    )
    return parser.parse_args()


def main() -> None:
    args = parse_args()
    config_dir = Path(args.config_dir).resolve()
    label: str = args.label
    task: str = args.task

    if args.work_dir:
        work_dir = Path(args.work_dir).resolve()
        work_dir.mkdir(parents=True, exist_ok=True)
        _tmp_holder = None
    else:
        _tmp_holder = tempfile.mkdtemp(prefix="bench_local_model_")
        work_dir = Path(_tmp_holder)

    target = work_dir / f"bench-target-{label}"
    linked = work_dir / f"bench-worktree-{label}"
    reports = work_dir / f"bench-reports-{label}"
    db_path = work_dir / f"bench-state-{label}.db"

    # Pre-clean previous same-label artifacts
    for path in (target, linked, reports):
        rmtree(path)
    if db_path.exists():
        db_path.unlink()

    reports.mkdir(parents=True, exist_ok=True)

    # Set up throwaway repo
    if task == "gcd":
        setup_gcd(target, linked)
        contract_data = gcd_contract(target, label)
    else:
        setup_calc(target, linked, label)
        contract_data = calc_contract(target, label)

    # Write contract YAML
    contract_path = work_dir / f"contract-{label}.yaml"
    contract_path.write_text(yaml.safe_dump(contract_data, sort_keys=False), encoding="utf-8")

    # Run implementation
    store = PersistentOrchestratorStore(db_path)
    store.init_db()
    service = McpToolService(
        config_dir=config_dir,
        roles_dir=config_dir / "roles",
        reports_dir=reports,
        store=store,
    )

    start = time.perf_counter()
    result: dict[str, Any] = service.delegate_local_implementation(
        str(contract_path), worktree_path=str(linked)
    )
    elapsed = time.perf_counter() - start

    # Extract validators
    validation = result.get("validation") or {}
    val_rows: list[dict[str, Any]] = validation.get("results", []) if validation else []
    validators: dict[str, str] = {
        row["validator"]: row["status"] for row in val_rows if "validator" in row
    }

    # Read token usage
    total_tokens = read_total_tokens(reports)

    output = {
        "label": label,
        "task": task,
        "ok": bool(result.get("ok")),
        "attempts": int(result.get("attempts", 0)),
        "elapsed_s": round(elapsed, 1),
        "total_tokens": total_tokens,
        "validators": validators,
    }
    print(json.dumps(output))


if __name__ == "__main__":
    main()
