"""Detect the first sustained degradation from measured telemetry."""

import math
from dataclasses import dataclass


@dataclass(frozen=True)
class Sample:
    scenario: str
    agents_count: int
    second: int
    fault_phase: str
    p95_ms: float | None
    backlog: float | None
    accepted_pct: float | None
    trace_loss_pct: float | None


class BreakingPointDetector:
    def __init__(
        self,
        p95_sla_ms: float,
        backlog_threshold: float,
        trace_loss_threshold_pct: float,
        sustained_samples: int = 3,
    ) -> None:
        thresholds = (p95_sla_ms, backlog_threshold, trace_loss_threshold_pct)
        if not all(math.isfinite(value) for value in thresholds):
            raise ValueError("Thresholds must be finite")
        if p95_sla_ms <= 0 or backlog_threshold < 0:
            raise ValueError("Invalid latency or backlog threshold")
        if not 0 <= trace_loss_threshold_pct <= 100 or sustained_samples < 2:
            raise ValueError("Invalid trace-loss threshold or sample count")
        self.p95_sla_ms = p95_sla_ms
        self.backlog_threshold = backlog_threshold
        self.trace_loss_threshold_pct = trace_loss_threshold_pct
        self.sustained_samples = sustained_samples
        self._scope: tuple[str, int] | None = None
        self._last_second: int | None = None
        self._latency_streak = 0
        self._backlogs: list[float] = []
        self.first: dict[str, object] | None = None

    def observe(self, sample: Sample) -> dict[str, object] | None:
        if not sample.scenario or sample.agents_count <= 0 or sample.second < 0:
            raise ValueError("Invalid scenario, agent count or timestamp")
        for value in (
            sample.p95_ms,
            sample.backlog,
            sample.accepted_pct,
            sample.trace_loss_pct,
        ):
            if value is not None and (not math.isfinite(value) or value < 0):
                raise ValueError("Measurements must be finite and non-negative")
        for value in (sample.accepted_pct, sample.trace_loss_pct):
            if value is not None and value > 100:
                raise ValueError("Percentages must not exceed 100")

        scope = (sample.scenario, sample.agents_count)
        if self._scope != scope:
            self._scope = scope
            self._last_second = None
            self._latency_streak = 0
            self._backlogs.clear()
        if self._last_second is not None and sample.second <= self._last_second:
            raise ValueError("Samples must be in increasing time order")
        if self._last_second is not None and sample.second != self._last_second + 1:
            self._latency_streak = 0
            self._backlogs.clear()
        self._last_second = sample.second

        if sample.p95_ms is not None and sample.p95_ms >= self.p95_sla_ms:
            self._latency_streak += 1
        else:
            self._latency_streak = 0
        if sample.backlog is None:
            self._backlogs.clear()
        else:
            self._backlogs.append(sample.backlog)
            self._backlogs = self._backlogs[-self.sustained_samples :]

        reason = None
        if self._latency_streak >= self.sustained_samples:
            reason = "sustained_p95"
        elif (
            len(self._backlogs) == self.sustained_samples
            and all(value >= self.backlog_threshold for value in self._backlogs)
            and all(a <= b for a, b in zip(self._backlogs, self._backlogs[1:]))
        ):
            reason = "backlog_not_draining"
        elif sample.accepted_pct is not None and sample.accepted_pct < 99:
            reason = "accepted_below_99_pct"
        elif (
            sample.trace_loss_pct is not None
            and sample.trace_loss_pct > self.trace_loss_threshold_pct
        ):
            reason = "trace_loss_above_threshold"

        if reason and self.first is None:
            self.first = {
                "scenario": sample.scenario,
                "agents_count": sample.agents_count,
                "second": sample.second,
                "p95_ms": sample.p95_ms,
                "backlog": sample.backlog,
                "accepted_pct": sample.accepted_pct,
                "fault_phase": sample.fault_phase,
                "reason": reason,
            }
        return self.first
