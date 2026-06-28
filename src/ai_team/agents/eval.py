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
