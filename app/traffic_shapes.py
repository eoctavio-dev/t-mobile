"""Time-dependent traffic profiles; stochastic paths are seeded and query-order independent."""

import math
import random
from dataclasses import dataclass

TRAFFIC_SHAPES = (
    "uniform_steady",
    "periodic_cron_spikes",
    "sawtooth_ramp",
    "sinusoidal_diurnal",
    "flash_crowd_storm",
    "double_tap_burst",
    "adversarial_wave",
    "otel_drift_oscillation",
    "heavy_tail_pareto",
    "random_walk_markov",
    "random_brownian",
)


@dataclass(frozen=True)
class TrafficState:
    rps_multiplier: float
    attack_ratio: float
    force_otel_drift: bool
    phase: str


def _clamp(value: float, lower: float, upper: float) -> float:
    return max(lower, min(upper, value))


class TrafficShapeController:
    def __init__(self, shape: str, seed: int) -> None:
        if shape not in TRAFFIC_SHAPES:
            raise ValueError(f"Unknown traffic shape: {shape}")
        self.shape = shape
        self.seed = seed
        self.rng = random.Random(seed)
        self._walk = [(1.0, 0.02, 0.0)]

    def _walk_at(self, step: int, *, brownian: bool) -> tuple[float, float, float]:
        while len(self._walk) <= step:
            rate, attack, drift = self._walk[-1]
            if brownian:
                dt = 0.1
                rate = _clamp(
                    rate
                    + 0.6 * (1.0 - rate) * dt
                    + 0.5 * math.sqrt(dt) * self.rng.gauss(0, 1),
                    0.15,
                    3.0,
                )
                attack = _clamp(
                    attack
                    + 0.6 * (0.02 - attack) * dt
                    + 0.03 * math.sqrt(dt) * self.rng.gauss(0, 1),
                    0.0,
                    0.4,
                )
                drift = _clamp(
                    drift
                    - 0.6 * drift * dt
                    + 0.25 * math.sqrt(dt) * self.rng.gauss(0, 1),
                    0.0,
                    1.0,
                )
            else:
                rate = _clamp(rate + self.rng.uniform(-0.35, 0.40), 0.15, 2.8)
                attack = _clamp(attack + self.rng.uniform(-0.025, 0.03), 0.0, 0.4)
                drift = _clamp(drift + self.rng.uniform(-0.2, 0.2), 0.0, 1.0)
            self._walk.append((rate, attack, drift))
        return self._walk[step]

    def state_at(self, elapsed_s: float) -> TrafficState:
        if not math.isfinite(elapsed_s) or elapsed_s < 0:
            raise ValueError("Elapsed time must be finite and non-negative")
        shape = self.shape
        if shape == "periodic_cron_spikes":
            spike = elapsed_s % 15 < 2
            return TrafficState(
                2.5 if spike else 0.35, 0.02, False, "spike" if spike else "base"
            )
        if shape == "sawtooth_ramp":
            return TrafficState(0.2 + 2.0 * (elapsed_s % 20) / 20, 0.02, False, "ramp")
        if shape == "sinusoidal_diurnal":
            return TrafficState(
                1.05 + 0.75 * math.sin(2 * math.pi * elapsed_s / 30),
                0.02,
                False,
                "diurnal",
            )
        if shape == "flash_crowd_storm":
            phase = elapsed_s % 30
            if phase < 10:
                return TrafficState(0.25, 0.02, False, "calm")
            if phase < 15:
                return TrafficState(3.0, 0.02, False, "storm")
            return TrafficState(
                0.25 + 2.75 * (30 - phase) / 15, 0.02, False, "cooldown"
            )
        if shape == "double_tap_burst":
            phase = elapsed_s % 20
            burst = 5 <= phase < 7 or 9 <= phase < 11
            return TrafficState(
                2.2 if burst else 0.35, 0.02, False, "burst" if burst else "pause"
            )
        if shape == "adversarial_wave":
            attack = 10 <= elapsed_s % 20 < 15
            return TrafficState(
                1.0, 0.4 if attack else 0.02, False, "attack" if attack else "normal"
            )
        if shape == "otel_drift_oscillation":
            drift = 10 <= elapsed_s % 20 < 15
            return TrafficState(1.0, 0.02, drift, "drift" if drift else "healthy")
        if shape == "heavy_tail_pareto":
            window = int(elapsed_s // 2)
            rng = random.Random(f"{self.seed}:pareto:{window}")
            multiplier = min(3.0, 0.35 * rng.paretovariate(1.5))
            return TrafficState(
                multiplier, 0.02, False, "burst" if multiplier >= 1.0 else "base"
            )
        if shape == "random_walk_markov":
            rate, attack, drift = self._walk_at(int(elapsed_s // 2), brownian=False)
            return TrafficState(
                rate, attack, drift >= 0.5, "drift" if drift >= 0.5 else "walk"
            )
        if shape == "random_brownian":
            position = elapsed_s * 10
            step = int(position)
            fraction = position - step
            before = self._walk_at(step, brownian=True)
            after = self._walk_at(step + 1, brownian=True)
            rate, attack, drift = (
                a + (b - a) * fraction for a, b in zip(before, after, strict=True)
            )
            return TrafficState(
                rate, attack, drift >= 0.5, "drift" if drift >= 0.5 else "brownian"
            )
        return TrafficState(1.0, 0.02, False, "steady")
