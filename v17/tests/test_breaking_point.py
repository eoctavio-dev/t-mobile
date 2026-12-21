from dataclasses import replace

import pytest

from v17.breaking_point import BreakingPointDetector, Sample


def sample(second: int, **changes: object) -> Sample:
    base = Sample("scenario", 2500, second, "2_FAULT_INJECTION", 100, 0, 100, 0)
    return replace(base, **changes)


def detector() -> BreakingPointDetector:
    return BreakingPointDetector(500, 50, 1)


def test_sustained_latency_and_first_result_are_preserved() -> None:
    d = detector()
    assert d.observe(sample(0, p95_ms=500)) is None
    assert d.observe(sample(1, p95_ms=501)) is None
    result = d.observe(sample(2, p95_ms=500))
    assert result is not None
    assert result["reason"] == "sustained_p95"
    assert result["second"] == 2
    assert d.observe(sample(3, accepted_pct=50)) == result


def test_latency_streak_resets_for_gaps_and_tier_changes() -> None:
    d = detector()
    for s in (
        sample(0, p95_ms=600),
        sample(2, p95_ms=600),
        sample(3, p95_ms=600, agents_count=5000),
        sample(4, p95_ms=None, agents_count=5000),
        sample(5, p95_ms=600, agents_count=5000),
    ):
        assert d.observe(s) is None


def test_backlog_must_not_drain_for_three_consecutive_samples() -> None:
    d = detector()
    for second, backlog in enumerate((50, 60, 55, 55)):
        assert d.observe(sample(second, backlog=backlog)) is None
    result = d.observe(sample(4, backlog=56))
    assert result is not None
    assert result["reason"] == "backlog_not_draining"


@pytest.mark.parametrize(
    ("changes", "reason"),
    [
        ({"accepted_pct": 98.99}, "accepted_below_99_pct"),
        ({"trace_loss_pct": 1.01}, "trace_loss_above_threshold"),
    ],
)
def test_single_sample_conditions(changes: dict[str, float], reason: str) -> None:
    result = detector().observe(sample(0, **changes))
    assert result is not None and result["reason"] == reason
    assert result["accepted_pct"] == changes.get("accepted_pct", 100)


def test_missing_values_are_not_degradation_and_invalid_values_fail() -> None:
    d = detector()
    assert (
        d.observe(
            sample(0, p95_ms=None, backlog=None, accepted_pct=None, trace_loss_pct=None)
        )
        is None
    )
    with pytest.raises(ValueError):
        d.observe(sample(1, accepted_pct=101))
    with pytest.raises(ValueError):
        d.observe(sample(0))
