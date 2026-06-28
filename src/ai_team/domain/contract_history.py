"""Slice 2 — append-only change history for Task Contracts.

Records a new entry only when a contract's content hash differs from the last one
seen for that ``task_id``, so the history is a precise audit of *changes*.
"""

from __future__ import annotations

import time
from pathlib import Path

from pydantic import BaseModel

from .task import TaskContract


class HistoryEntry(BaseModel):
    """One recorded snapshot of a contract's identity."""

    ts: float
    task_id: str
    title: str
    content_hash: str
    changed: bool


class ContractHistory:
    """JSONL-backed history of contract content hashes."""

    def __init__(self, history_path: Path) -> None:
        self._path = history_path

    def entries(self, task_id: str | None = None) -> list[HistoryEntry]:
        if not self._path.exists():
            return []
        out: list[HistoryEntry] = []
        for line in self._path.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if not line:
                continue
            entry = HistoryEntry.model_validate_json(line)
            if task_id is None or entry.task_id == task_id:
                out.append(entry)
        return out

    def last_hash(self, task_id: str) -> str | None:
        entries = self.entries(task_id)
        return entries[-1].content_hash if entries else None

    def record(self, contract: TaskContract) -> HistoryEntry:
        """Append an entry iff the contract changed; always return the latest entry."""
        new_hash = contract.content_hash()
        changed = self.last_hash(contract.task_id) != new_hash
        entry = HistoryEntry(
            ts=time.time(),
            task_id=contract.task_id,
            title=contract.title,
            content_hash=new_hash,
            changed=changed,
        )
        if changed:
            self._path.parent.mkdir(parents=True, exist_ok=True)
            with self._path.open("a", encoding="utf-8") as fh:
                fh.write(entry.model_dump_json() + "\n")
        return entry
