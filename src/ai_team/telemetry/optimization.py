"""Slice 12 - optimization metrics, dashboards and routing decisions."""

from __future__ import annotations

import hashlib
from collections import Counter
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from ..persistence.models import TaskStatus
from ..persistence.repository import AttemptSnapshot, PersistentOrchestratorStore, TaskSnapshot


class ModelRoute(BaseModel):
    """Configured model metadata used for cost attribution and routing."""

    model_config = ConfigDict(extra="allow")

    provider: str
    model: str


class AbVariant(BaseModel):
    """One model variant in a deterministic A/B route."""

    model_config = ConfigDict(extra="forbid")

    model: str
    weight: int = Field(ge=0)


class AbTest(BaseModel):
    """A/B routing rule keyed by route name."""

    model_config = ConfigDict(extra="forbid")

    variants: list[AbVariant]


class OptimizationSettings(BaseModel):
    """Thresholds and prices that can change without code edits."""

    model_config = ConfigDict(extra="forbid")

    cloud_cost_per_1k_tokens_usd: float = Field(default=0.02, ge=0.0)
    local_cost_per_1k_tokens_usd: float = Field(default=0.0, ge=0.0)
    min_attempts_for_disable: int = Field(default=10, ge=1)
    failure_rate_disable_threshold: float = Field(default=0.8, ge=0.0, le=1.0)
    ab_tests: dict[str, AbTest] = Field(default_factory=dict)


class OptimizationConfig(BaseModel):
    """Optimization-relevant subset of models.yaml."""

    model_config = ConfigDict(extra="ignore")

    models: dict[str, ModelRoute]
    routing: dict[str, str] = Field(default_factory=dict)
    optimization: OptimizationSettings = Field(default_factory=OptimizationSettings)


class ModelStats(BaseModel):
    """Per-model success, cost and human-followup metrics."""

    model_config = ConfigDict(extra="forbid")

    attempts: int = 0
    successes: int = 0
    failures: int = 0
    total_tokens: int = 0
    cloud_tokens: int = 0
    local_tokens: int = 0
    human_fix_count: int = 0
    human_fix_minutes: float = 0.0

    @property
    def success_rate(self) -> float:
        return self.successes / self.attempts if self.attempts else 0.0

    @property
    def failure_rate(self) -> float:
        return self.failures / self.attempts if self.attempts else 0.0


class TokenSavingsEstimate(BaseModel):
    """Estimated cloud spend avoided by successful local routing."""

    model_config = ConfigDict(extra="forbid")

    estimated_cloud_baseline_usd: float
    actual_model_cost_usd: float
    estimated_net_savings_usd: float


class OptimizationDashboard(BaseModel):
    """Dashboard-ready aggregate metrics."""

    model_config = ConfigDict(extra="forbid")

    total_attempts: int
    model_stats: dict[str, ModelStats]
    cloud_tokens: int
    local_tokens: int
    token_savings: TokenSavingsEstimate
    escalation_reasons: dict[str, int]
    human_fix_count: int
    human_fix_minutes: float
    task_tags: dict[str, int]
    auto_disabled_models: list[str]
    auto_stop_reasons: list[str]


class RoutingDecision(BaseModel):
    """Selected model for a logical route."""

    model_config = ConfigDict(extra="forbid")

    route: str
    model: str
    reason: str


class OptimizationReporter:
    """Build optimization reports from persistent task and attempt history."""

    def __init__(self, store: PersistentOrchestratorStore, config: OptimizationConfig) -> None:
        self._store = store
        self._config = config

    def build_dashboard(self) -> OptimizationDashboard:
        tasks = {task.task_id: task for task in self._store.tasks()}
        attempts = self._store.all_attempts()
        model_stats: dict[str, ModelStats] = {}
        escalation_reasons: Counter[str] = Counter()
        task_tags: Counter[str] = Counter()

        for task in tasks.values():
            for tag in self.tags_for_task(task):
                task_tags[tag] += 1

        for attempt in attempts:
            model_key = attempt.model or tasks.get(attempt.task_id, _EMPTY_TASK).assigned_model
            model_key = model_key or "unknown"
            stats = model_stats.setdefault(model_key, ModelStats())
            tokens = self._tokens(attempt.token_usage)
            success = self._success(attempt)
            provider = self._provider_for_model(model_key)

            stats.attempts += 1
            stats.total_tokens += tokens
            if provider in {"ollama", "local"}:
                stats.local_tokens += tokens
            else:
                stats.cloud_tokens += tokens
            if success:
                stats.successes += 1
            else:
                stats.failures += 1

            reason = self._escalation_reason(attempt)
            if reason:
                escalation_reasons[reason] += 1

            fix_count, fix_minutes = self._human_fix(attempt)
            stats.human_fix_count += fix_count
            stats.human_fix_minutes += fix_minutes

        cloud_tokens = sum(stats.cloud_tokens for stats in model_stats.values())
        local_tokens = sum(stats.local_tokens for stats in model_stats.values())
        human_fix_count = sum(stats.human_fix_count for stats in model_stats.values())
        human_fix_minutes = sum(stats.human_fix_minutes for stats in model_stats.values())

        auto_disable_input = {
            model: {"attempts": stats.attempts, "successes": stats.successes}
            for model, stats in model_stats.items()
        }

        return OptimizationDashboard(
            total_attempts=len(attempts),
            model_stats=model_stats,
            cloud_tokens=cloud_tokens,
            local_tokens=local_tokens,
            token_savings=self._token_savings(cloud_tokens, local_tokens),
            escalation_reasons=dict(escalation_reasons),
            human_fix_count=human_fix_count,
            human_fix_minutes=human_fix_minutes,
            task_tags=dict(task_tags),
            auto_disabled_models=self.auto_disabled_models(auto_disable_input),
            auto_stop_reasons=self.auto_stop_reasons(auto_disable_input),
        )

    @staticmethod
    def tags_for_task(task: TaskSnapshot) -> list[str]:
        tags = list(task.tags) if task.tags else [f"role:{task.assigned_role}"]
        if task.assigned_model:
            tags.append(f"model:{task.assigned_model}")
        return sorted(set(tags))

    def auto_disabled_models(self, aggregate: dict[str, dict[str, int]]) -> list[str]:
        return [model for model, _failure_rate, _attempts in self._failure_spikes(aggregate)]

    def auto_stop_reasons(self, aggregate: dict[str, dict[str, int]]) -> list[str]:
        return [
            f"failure-rate spike: {model} failure_rate={failure_rate:.2f} attempts={attempts}"
            for model, failure_rate, attempts in self._failure_spikes(aggregate)
        ]

    def _failure_spikes(self, aggregate: dict[str, dict[str, int]]) -> list[tuple[str, float, int]]:
        spikes: list[tuple[str, float, int]] = []
        settings = self._config.optimization
        for model, row in sorted(aggregate.items()):
            attempts = row.get("attempts", 0)
            successes = row.get("successes", 0)
            if attempts < settings.min_attempts_for_disable:
                continue
            failure_rate = (attempts - successes) / attempts if attempts else 0.0
            if failure_rate >= settings.failure_rate_disable_threshold:
                spikes.append((model, failure_rate, attempts))
        return spikes

    def _provider_for_model(self, model_key: str) -> str:
        route = self._config.models.get(model_key)
        if route is not None:
            return route.provider.lower()
        for configured in self._config.models.values():
            if configured.model == model_key:
                return configured.provider.lower()
        return "unknown"

    @staticmethod
    def _tokens(token_usage: dict[str, Any] | None) -> int:
        if not token_usage:
            return 0
        if "total_tokens" in token_usage:
            return int(token_usage["total_tokens"])
        if "total" in token_usage:
            return int(token_usage["total"])
        prompt = int(token_usage.get("prompt_tokens", token_usage.get("input", 0)))
        completion = int(token_usage.get("completion_tokens", token_usage.get("output", 0)))
        return prompt + completion

    @staticmethod
    def _success(attempt: AttemptSnapshot) -> bool:
        result = attempt.result or {}
        success = result.get("success")
        if isinstance(success, bool):
            return success
        status = result.get("status")
        if isinstance(status, str):
            return status.lower() in {"success", "passed", "completed"}
        return attempt.failure_type is None

    @staticmethod
    def _escalation_reason(attempt: AttemptSnapshot) -> str | None:
        result = attempt.result or {}
        reason = result.get("escalation_reason")
        if isinstance(reason, str) and reason:
            return reason
        if attempt.failure_type and "escalat" in attempt.failure_type:
            return attempt.failure_type
        return None

    @staticmethod
    def _human_fix(attempt: AttemptSnapshot) -> tuple[int, float]:
        result = attempt.result or {}
        count = int(result.get("human_fix_count", 0))
        minutes = float(result.get("human_fix_minutes", 0.0))
        return count, minutes

    def _token_savings(self, cloud_tokens: int, local_tokens: int) -> TokenSavingsEstimate:
        settings = self._config.optimization
        all_tokens = cloud_tokens + local_tokens
        baseline = all_tokens / 1000 * settings.cloud_cost_per_1k_tokens_usd
        actual = (cloud_tokens / 1000 * settings.cloud_cost_per_1k_tokens_usd) + (
            local_tokens / 1000 * settings.local_cost_per_1k_tokens_usd
        )
        return TokenSavingsEstimate(
            estimated_cloud_baseline_usd=round(baseline, 6),
            actual_model_cost_usd=round(actual, 6),
            estimated_net_savings_usd=round(baseline - actual, 6),
        )


class RoutingOptimizer:
    """Choose configured model routes with deterministic A/B support."""

    def __init__(self, config: OptimizationConfig) -> None:
        self._config = config

    def choose_model(self, route: str, *, task_id: str) -> RoutingDecision:
        ab_test = self._config.optimization.ab_tests.get(route)
        if ab_test is not None:
            selected = self._choose_variant(route, task_id, ab_test)
            return RoutingDecision(route=route, model=selected, reason="ab_test")
        model = self._config.routing.get(route, route)
        return RoutingDecision(route=route, model=model, reason="routing")

    @staticmethod
    def _choose_variant(route: str, task_id: str, ab_test: AbTest) -> str:
        variants = [variant for variant in ab_test.variants if variant.weight > 0]
        if not variants:
            raise ValueError(f"A/B test for {route!r} has no positive-weight variants")
        total = sum(variant.weight for variant in variants)
        bucket = int(hashlib.sha256(f"{route}:{task_id}".encode("utf-8")).hexdigest(), 16) % total
        cursor = 0
        for variant in variants:
            cursor += variant.weight
            if bucket < cursor:
                return variant.model
        return variants[-1].model


_EMPTY_TASK = TaskSnapshot(
    task_id="",
    title="",
    status=TaskStatus.QUEUED,
    priority=0,
    dependency_ids=[],
    assigned_role="unknown",
    tags=[],
    contract_hash="",
)
