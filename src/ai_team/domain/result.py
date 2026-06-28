"""AgentResult — the structured output every agent must return (plan section 6)."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field


class AgentResult(BaseModel):
    """Structured agent output. Never treated as a completion signal on its own."""

    model_config = ConfigDict(extra="forbid")

    summary: str
    changed_files: list[str] = Field(default_factory=list)
    commands_run: list[str] = Field(default_factory=list)
    unresolved_issues: list[str] = Field(default_factory=list)
    confidence: float = Field(ge=0.0, le=1.0)
