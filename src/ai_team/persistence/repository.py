"""Slice 9 - repository pattern for persistent orchestrator state."""

from __future__ import annotations

import shutil
from datetime import datetime
from pathlib import Path
from typing import Any

from pydantic import BaseModel, ConfigDict
from sqlalchemy import Engine, create_engine, inspect, select, text
from sqlalchemy.orm import Session, sessionmaker

from ..domain import TaskContract, ValidationResult
from .models import Base, AttemptModel, TaskModel, TaskStatus, ValidationRunModel, utc_now


class PersistenceError(Exception):
    """Raised when persistent state cannot be changed safely."""


class TaskSnapshot(BaseModel):
    """Detached task view returned by the repository."""

    model_config = ConfigDict(extra="forbid")

    task_id: str
    title: str
    status: TaskStatus
    priority: int
    parent_id: str | None = None
    dependency_ids: list[str]
    assigned_role: str
    assigned_model: str | None = None
    tags: list[str]
    contract_hash: str
    base_commit: str | None = None
    worktree_path: str | None = None
    checkpoint_path: str | None = None
    locked_by: str | None = None
    locked_at: datetime | None = None


class AttemptSnapshot(BaseModel):
    """Detached attempt view."""

    model_config = ConfigDict(extra="forbid")

    task_id: str
    attempt_number: int
    model: str | None = None
    result: dict[str, Any] | None = None
    failure_type: str | None = None
    token_usage: dict[str, Any] | None = None
    duration_ms: float | None = None
    summary: str


class ValidationRunSnapshot(BaseModel):
    """Detached validation run view."""

    model_config = ConfigDict(extra="forbid")

    task_id: str
    validator: str
    status: str
    exit_code: int | None = None
    summary: str
    artifact_path: str | None = None


_ALLOWED_TRANSITIONS: dict[TaskStatus, frozenset[TaskStatus]] = {
    TaskStatus.DRAFT: frozenset({TaskStatus.VALIDATED, TaskStatus.CANCELLED}),
    TaskStatus.VALIDATED: frozenset({TaskStatus.QUEUED, TaskStatus.CANCELLED}),
    TaskStatus.QUEUED: frozenset({TaskStatus.RUNNING, TaskStatus.CANCELLED}),
    TaskStatus.RUNNING: frozenset(
        {
            TaskStatus.RETRYING,
            TaskStatus.ESCALATED,
            TaskStatus.AWAITING_APPROVAL,
            TaskStatus.COMPLETED,
            TaskStatus.FAILED,
            TaskStatus.CANCELLED,
        }
    ),
    TaskStatus.RETRYING: frozenset({TaskStatus.QUEUED, TaskStatus.ESCALATED, TaskStatus.FAILED}),
    TaskStatus.ESCALATED: frozenset({TaskStatus.AWAITING_APPROVAL, TaskStatus.FAILED}),
    TaskStatus.AWAITING_APPROVAL: frozenset({TaskStatus.QUEUED, TaskStatus.CANCELLED}),
    TaskStatus.COMPLETED: frozenset(),
    TaskStatus.FAILED: frozenset(),
    TaskStatus.CANCELLED: frozenset(),
}


class PersistentOrchestratorStore:
    """SQLite-backed repository for tasks, attempts and validation runs."""

    def __init__(self, db_path: Path) -> None:
        self._db_path = db_path
        self._db_path.parent.mkdir(parents=True, exist_ok=True)
        self.engine: Engine = create_engine(
            f"sqlite:///{self._db_path.as_posix()}",
            future=True,
            connect_args={"check_same_thread": False},
        )
        self._session_factory = sessionmaker(self.engine, expire_on_commit=False)

    def init_db(self) -> None:
        Base.metadata.create_all(self.engine)
        self._migrate_schema()

    def create_task(
        self,
        contract: TaskContract,
        *,
        priority: int = 0,
        parent_id: str | None = None,
        dependency_ids: list[str] | None = None,
        assigned_model: str | None = None,
        base_commit: str | None = None,
        worktree_path: str | None = None,
        tags: list[str] | None = None,
    ) -> TaskSnapshot:
        with self._session_factory.begin() as session:
            if session.get(TaskModel, contract.task_id) is not None:
                raise PersistenceError(f"task already exists: {contract.task_id}")
            task = TaskModel(
                id=contract.task_id,
                title=contract.title,
                status=TaskStatus.QUEUED.value,
                priority=priority,
                parent_id=parent_id,
                dependency_ids=list(dependency_ids or []),
                assigned_role=contract.role.value,
                assigned_model=assigned_model,
                tags=self._task_tags(contract, assigned_model=assigned_model, tags=tags),
                contract_hash=contract.content_hash(),
                base_commit=base_commit,
                worktree_path=worktree_path,
            )
            session.add(task)
            session.flush()
            return self._task_snapshot(task)

    def get_task(self, task_id: str) -> TaskSnapshot | None:
        with self._session_factory() as session:
            task = session.get(TaskModel, task_id)
            return self._task_snapshot(task) if task is not None else None

    def tasks(self) -> list[TaskSnapshot]:
        with self._session_factory() as session:
            rows = session.scalars(select(TaskModel).order_by(TaskModel.created_at.asc())).all()
            return [self._task_snapshot(row) for row in rows]

    def transition_task(self, task_id: str, new_status: TaskStatus) -> TaskSnapshot:
        with self._session_factory.begin() as session:
            task = self._require_task(session, task_id)
            current = TaskStatus(task.status)
            if new_status not in _ALLOWED_TRANSITIONS[current]:
                raise PersistenceError(f"invalid transition: {current.value} -> {new_status.value}")
            task.status = new_status.value
            if new_status in {TaskStatus.COMPLETED, TaskStatus.FAILED, TaskStatus.CANCELLED}:
                task.locked_by = None
                task.locked_at = None
            task.updated_at = utc_now()
            session.flush()
            return self._task_snapshot(task)

    def claim_next_task(self, worker_id: str) -> TaskSnapshot | None:
        """Atomically claim the next queued task whose dependencies are complete."""
        with self._session_factory.begin() as session:
            candidates = session.scalars(
                select(TaskModel)
                .where(TaskModel.status == TaskStatus.QUEUED.value)
                .order_by(TaskModel.priority.desc(), TaskModel.created_at.asc())
            ).all()
            for task in candidates:
                if not self._dependencies_complete(session, task.dependency_ids):
                    continue
                task.status = TaskStatus.RUNNING.value
                task.locked_by = worker_id
                task.locked_at = utc_now()
                task.updated_at = utc_now()
                session.flush()
                return self._task_snapshot(task)
        return None

    def recover_running_tasks(self) -> list[str]:
        """Return running/retrying tasks to the queue after a process restart."""
        recovered: list[str] = []
        with self._session_factory.begin() as session:
            tasks = session.scalars(
                select(TaskModel).where(
                    TaskModel.status.in_([TaskStatus.RUNNING.value, TaskStatus.RETRYING.value])
                )
            ).all()
            for task in tasks:
                task.status = TaskStatus.QUEUED.value
                task.locked_by = None
                task.locked_at = None
                task.updated_at = utc_now()
                recovered.append(task.id)
        return recovered

    def record_attempt(
        self,
        task_id: str,
        *,
        attempt_number: int,
        model: str | None = None,
        result: dict[str, Any] | None = None,
        failure_type: str | None = None,
        token_usage: dict[str, Any] | None = None,
        duration_ms: float | None = None,
        summary: str = "",
    ) -> AttemptSnapshot:
        with self._session_factory.begin() as session:
            self._require_task(session, task_id)
            attempt = AttemptModel(
                task_id=task_id,
                attempt_number=attempt_number,
                model=model,
                finished_at=utc_now(),
                result=result,
                failure_type=failure_type,
                token_usage=token_usage,
                duration_ms=duration_ms,
                summary=summary,
            )
            session.add(attempt)
            session.flush()
            return self._attempt_snapshot(attempt)

    def attempts(self, task_id: str) -> list[AttemptSnapshot]:
        with self._session_factory() as session:
            rows = session.scalars(
                select(AttemptModel)
                .where(AttemptModel.task_id == task_id)
                .order_by(AttemptModel.attempt_number.asc(), AttemptModel.id.asc())
            ).all()
            return [self._attempt_snapshot(row) for row in rows]

    def all_attempts(self) -> list[AttemptSnapshot]:
        with self._session_factory() as session:
            rows = session.scalars(
                select(AttemptModel).order_by(AttemptModel.finished_at.asc(), AttemptModel.id.asc())
            ).all()
            return [self._attempt_snapshot(row) for row in rows]

    def record_validation_result(
        self,
        task_id: str,
        result: ValidationResult,
    ) -> ValidationRunSnapshot:
        with self._session_factory.begin() as session:
            self._require_task(session, task_id)
            row = ValidationRunModel(
                task_id=task_id,
                validator=result.validator,
                status=result.status.value,
                exit_code=result.exit_code,
                summary=result.summary,
                artifact_path=result.artifact_path,
            )
            session.add(row)
            session.flush()
            return self._validation_snapshot(row)

    def validation_runs(self, task_id: str) -> list[ValidationRunSnapshot]:
        with self._session_factory() as session:
            rows = session.scalars(
                select(ValidationRunModel)
                .where(ValidationRunModel.task_id == task_id)
                .order_by(ValidationRunModel.id.asc())
            ).all()
            return [self._validation_snapshot(row) for row in rows]

    def backup(self, target_path: Path) -> Path:
        """Copy the SQLite database to ``target_path`` for manual recovery."""
        target_path.parent.mkdir(parents=True, exist_ok=True)
        self.engine.dispose()
        shutil.copy2(self._db_path, target_path)
        return target_path

    def _migrate_schema(self) -> None:
        """Apply tiny forward-only SQLite migrations until a real migrator exists."""
        inspector = inspect(self.engine)
        if "tasks" not in inspector.get_table_names():
            return
        task_columns = {column["name"] for column in inspector.get_columns("tasks")}
        if "tags" not in task_columns:
            with self.engine.begin() as connection:
                connection.execute(text("ALTER TABLE tasks ADD COLUMN tags JSON DEFAULT '[]'"))

    def _dependencies_complete(self, session: Session, dependency_ids: list[str]) -> bool:
        for dependency_id in dependency_ids:
            dep = session.get(TaskModel, dependency_id)
            if dep is None or dep.status != TaskStatus.COMPLETED.value:
                return False
        return True

    @staticmethod
    def _require_task(session: Session, task_id: str) -> TaskModel:
        task = session.get(TaskModel, task_id)
        if task is None:
            raise PersistenceError(f"unknown task: {task_id}")
        return task

    @staticmethod
    def _task_tags(
        contract: TaskContract, *, assigned_model: str | None, tags: list[str] | None
    ) -> list[str]:
        result = [
            f"role:{contract.role.value}",
            f"risk:{contract.risk.level.value}",
            *contract.risk.categories,
        ]
        if assigned_model:
            result.append(f"model:{assigned_model}")
        result.extend(tags or [])
        return sorted(set(result))

    @staticmethod
    def _task_snapshot(task: TaskModel) -> TaskSnapshot:
        return TaskSnapshot(
            task_id=task.id,
            title=task.title,
            status=TaskStatus(task.status),
            priority=task.priority,
            parent_id=task.parent_id,
            dependency_ids=list(task.dependency_ids),
            assigned_role=task.assigned_role,
            assigned_model=task.assigned_model,
            tags=list(task.tags or []),
            contract_hash=task.contract_hash,
            base_commit=task.base_commit,
            worktree_path=task.worktree_path,
            checkpoint_path=task.checkpoint_path,
            locked_by=task.locked_by,
            locked_at=task.locked_at,
        )

    @staticmethod
    def _attempt_snapshot(attempt: AttemptModel) -> AttemptSnapshot:
        return AttemptSnapshot(
            task_id=attempt.task_id,
            attempt_number=attempt.attempt_number,
            model=attempt.model,
            result=attempt.result,
            failure_type=attempt.failure_type,
            token_usage=attempt.token_usage,
            duration_ms=attempt.duration_ms,
            summary=attempt.summary,
        )

    @staticmethod
    def _validation_snapshot(row: ValidationRunModel) -> ValidationRunSnapshot:
        return ValidationRunSnapshot(
            task_id=row.task_id,
            validator=row.validator,
            status=row.status,
            exit_code=row.exit_code,
            summary=row.summary,
            artifact_path=row.artifact_path,
        )
