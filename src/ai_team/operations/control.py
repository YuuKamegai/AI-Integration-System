"""Slice 11 - controls for safe long-running operation."""

from __future__ import annotations

import json
import shutil
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from ..git.worktree import WorktreeManager
from ..persistence.repository import PersistentOrchestratorStore


class OperationLimits(BaseModel):
    """Runtime limits that gate new automated work."""

    model_config = ConfigDict(extra="forbid")

    max_parallel_tasks: int = Field(default=1, gt=0)
    daily_cloud_token_budget: int = Field(default=200_000, ge=0)
    daily_cloud_cost_budget_usd: float = Field(default=10.0, ge=0)
    max_worktrees: int = Field(default=4, ge=0)
    max_disk_bytes: int = Field(default=1_000_000_000, ge=0)
    max_log_bytes: int = Field(default=10_000_000, ge=0)
    stale_after_seconds: int = Field(default=300, gt=0)


class RunGate(BaseModel):
    """Decision for whether a new run may start."""

    model_config = ConfigDict(extra="forbid")

    allowed: bool
    reasons: list[str] = Field(default_factory=list)


class StopResult(BaseModel):
    """Result of requesting a graceful or forced stop."""

    model_config = ConfigDict(extra="forbid")

    stop_requested: bool
    force: bool
    recovered_tasks: list[str] = Field(default_factory=list)
    orphan_worktrees: list[str] = Field(default_factory=list)


class LongRunningController:
    """Filesystem-backed controls for workers, budgets, logs and stop requests."""

    def __init__(
        self,
        state_dir: Path,
        *,
        limits: OperationLimits | None = None,
        store: PersistentOrchestratorStore | None = None,
        repo_root: Path | None = None,
    ) -> None:
        self._state_dir = state_dir
        self._limits = limits or OperationLimits()
        self._store = store
        self._repo_root = repo_root
        self._usage_path = self._state_dir / "usage.json"
        self._heartbeat_dir = self._state_dir / "heartbeats"
        self._stop_path = self._state_dir / "stop.json"

    @property
    def state_dir(self) -> Path:
        return self._state_dir

    @property
    def limits(self) -> OperationLimits:
        return self._limits

    def record_cloud_usage(
        self, *, tokens: int, cost_usd: float, now: datetime | None = None
    ) -> None:
        """Accumulate daily cloud usage counters used by the run gate."""
        current = self._as_utc(now or self._now())
        usage = self._usage_for_day(current)
        usage["tokens"] = int(usage.get("tokens", 0)) + tokens
        usage["cost_usd"] = float(usage.get("cost_usd", 0.0)) + cost_usd
        usage["date"] = current.date().isoformat()
        usage["updated_at"] = current.isoformat()
        self._write_json(self._usage_path, usage)

    def can_start_new_run(
        self, *, running_tasks: int, worktree_count: int, now: datetime | None = None
    ) -> RunGate:
        """Return whether a new worker run may start under current limits."""
        reasons: list[str] = []
        usage = self._usage_for_day(self._as_utc(now or self._now()))
        tokens = int(usage.get("tokens", 0))
        cost = float(usage.get("cost_usd", 0.0))

        if self.stop_requested():
            reasons.append("stop requested")
        if running_tasks >= self._limits.max_parallel_tasks:
            reasons.append("parallel task limit reached")
        if worktree_count >= self._limits.max_worktrees:
            reasons.append("worktree limit exceeded")
        if tokens > self._limits.daily_cloud_token_budget:
            reasons.append("token budget exceeded")
        if cost > self._limits.daily_cloud_cost_budget_usd:
            reasons.append("cloud cost budget exceeded")
        disk_bytes = self._dir_size(self._state_dir)
        if disk_bytes > self._limits.max_disk_bytes:
            reasons.append("disk quota exceeded")

        return RunGate(allowed=not reasons, reasons=reasons)

    def heartbeat(self, worker_id: str, *, now: datetime | None = None) -> None:
        """Record a worker heartbeat."""
        self._write_json(
            self._heartbeat_dir / f"{worker_id}.json",
            {
                "worker_id": worker_id,
                "updated_at": self._as_utc(now or self._now()).isoformat(),
            },
        )

    def detect_stale_workers(self, *, now: datetime | None = None) -> list[str]:
        """Return worker ids whose heartbeat age exceeds the stale threshold."""
        current = self._as_utc(now or self._now())
        stale: list[str] = []
        if not self._heartbeat_dir.exists():
            return stale
        for path in sorted(self._heartbeat_dir.glob("*.json")):
            heartbeat = self._read_json(path)
            worker_id = str(heartbeat.get("worker_id", path.stem))
            updated_at_raw = heartbeat.get("updated_at")
            if not isinstance(updated_at_raw, str):
                stale.append(worker_id)
                continue
            try:
                updated_at = self._as_utc(datetime.fromisoformat(updated_at_raw))
            except ValueError:
                stale.append(worker_id)
                continue
            if (current - updated_at).total_seconds() > self._limits.stale_after_seconds:
                stale.append(worker_id)
        return stale

    def rotate_log(self, log_path: Path) -> Path | None:
        """Rotate an oversized log file and recreate an empty active log."""
        if not log_path.exists() or log_path.stat().st_size <= self._limits.max_log_bytes:
            return None
        rotated = log_path.with_name(f"{log_path.name}.1")
        rotated.parent.mkdir(parents=True, exist_ok=True)
        if rotated.exists():
            rotated.unlink()
        shutil.move(str(log_path), str(rotated))
        log_path.touch()
        return rotated

    def request_stop(self, *, force: bool = False) -> StopResult:
        """Create a visible stop flag and optionally recover crash-prone state."""
        self._write_json(
            self._stop_path,
            {"requested_at": self._now().isoformat(), "force": force},
        )
        recovered: list[str] = []
        orphan_worktrees: list[str] = []
        if force and self._store is not None:
            recovered = self._store.recover_running_tasks()
        if force and self._repo_root is not None:
            orphan_worktrees = WorktreeManager(self._repo_root).cleanup_orphans()
        return StopResult(
            stop_requested=self.stop_requested(),
            force=force,
            recovered_tasks=recovered,
            orphan_worktrees=orphan_worktrees,
        )

    def stop_requested(self) -> bool:
        return self._stop_path.exists()

    @staticmethod
    def _now() -> datetime:
        return datetime.now(timezone.utc)

    @staticmethod
    def _as_utc(value: datetime) -> datetime:
        if value.tzinfo is None:
            return value.replace(tzinfo=timezone.utc)
        return value.astimezone(timezone.utc)

    @staticmethod
    def _read_json(path: Path) -> dict[str, Any]:
        if not path.exists():
            return {}
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return {}
        return data if isinstance(data, dict) else {}

    def _usage_for_day(self, now: datetime) -> dict[str, Any]:
        usage = self._read_json(self._usage_path)
        if usage.get("date") != now.date().isoformat():
            return {"date": now.date().isoformat(), "tokens": 0, "cost_usd": 0.0}
        return usage

    @staticmethod
    def _write_json(path: Path, payload: dict[str, Any]) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(payload, sort_keys=True), encoding="utf-8")

    @staticmethod
    def _dir_size(path: Path) -> int:
        if not path.exists():
            return 0
        total = 0
        for child in path.rglob("*"):
            try:
                if child.is_file():
                    total += child.stat().st_size
            except OSError:
                continue
        return total
