"""ValidationResult — outcome of a single deterministic validator (plan section 14)."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict

from .enums import ValidationStatus


class ValidationResult(BaseModel):
    """Result of one validator. `ok` is true only when the validator passed."""

    model_config = ConfigDict(extra="forbid")

    validator: str
    status: ValidationStatus
    exit_code: int | None = None
    summary: str = ""
    artifact_path: str | None = None

    @property
    def ok(self) -> bool:
        return self.status is ValidationStatus.PASSED
