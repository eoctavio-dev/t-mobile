#!/usr/bin/env python3
import hashlib
import json
import math
import random
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple


@dataclass
class FaultEvent:
    event_id: str
    fault_type: str
    target_component: str
    start_offset_s: float
    duration_s: float
    intensity: float
    seed: int
    generation_mode: str
    parent_event_id: Optional[str] = None
    metadata: Dict[str, Any] = field(default_factory=dict)


class ChaosStochasticEngine:
    def __init__(self, master_seed: int, horizon_s: float = 120.0):
        self.master_seed = int(master_seed)
        self.horizon_s = float(horizon_s)
        self.rng = random.Random(self.master_seed)

    def _derive_seed(self, tag: str) -> int:
        digest = hashlib.sha256(f"{self.master_seed}:{tag}".encode("utf-8")).hexdigest()
        return int(digest[:8], 16)

    def generate_deterministic(self, schedule_specs: List[Dict[str, Any]]) -> List[FaultEvent]:
        events: List[FaultEvent] = []
        for idx, spec in enumerate(schedule_specs, start=1):
            events.append(
                FaultEvent(
                    event_id=f"det_{idx:03d}",
                    fault_type=spec["fault_type"],
                    target_component=spec.get("target_component", "agent_worker"),
                    start_offset_s=float(spec["start_offset_s"]),
                    duration_s=float(spec["duration_s"]),
                    intensity=float(spec["intensity"]),
                    seed=self._derive_seed(f"det:{idx}:{spec['fault_type']}"),
                    generation_mode="deterministic",
                    metadata=spec.get("metadata", {}),
                )
            )
        return sorted(events, key=lambda e: e.start_offset_s)

    def generate_reliability_process(
        self,
        fault_type: str,
        target_component: str,
        weibull_shape_k: float = 1.4,
        weibull_scale_lambda: float = 28.0,
        repair_lognorm_mu: float = 1.8,
        repair_lognorm_sigma: float = 0.55,
        intensity_range: Tuple[float, float] = (0.35, 0.95),
    ) -> List[FaultEvent]:
        events: List[FaultEvent] = []
        t = 0.0
        idx = 0
        while t < self.horizon_s:
            u = max(1e-9, 1.0 - self.rng.random())
            inter_arrival = weibull_scale_lambda * ((-math.log(u)) ** (1.0 / max(weibull_shape_k, 0.1)))
            t += inter_arrival
            if t >= self.horizon_s:
                break
            idx += 1
            dur = min(self.horizon_s - t, self.rng.lognormvariate(repair_lognorm_mu, repair_lognorm_sigma))
            intensity = self.rng.uniform(intensity_range[0], intensity_range[1])
            events.append(
                FaultEvent(
                    event_id=f"rel_{fault_type}_{idx:03d}",
                    fault_type=fault_type,
                    target_component=target_component,
                    start_offset_s=round(t, 3),
                    duration_s=round(max(0.5, dur), 3),
                    intensity=round(intensity, 4),
                    seed=self._derive_seed(f"rel:{fault_type}:{idx}"),
                    generation_mode="weibull_lognormal",
                    metadata={"weibull_k": weibull_shape_k, "weibull_lambda": weibull_scale_lambda},
                )
            )
            t += dur * 0.5
        return events

    def generate_hawkes_bursts(
        self,
        fault_type: str,
        target_component: str,
        baseline_mu: float = 0.03,
        excitation_alpha: float = 0.45,
        decay_beta: float = 0.70,
        mean_duration_s: float = 4.5,
    ) -> List[FaultEvent]:
        events: List[FaultEvent] = []
        t = 0.0
        history: List[float] = []
        idx = 0
        while t < self.horizon_s:
            lambda_bar = baseline_mu + sum(excitation_alpha * math.exp(-decay_beta * (t - ti)) for ti in history)
            if lambda_bar <= 1e-9:
                break
            t += -math.log(max(1e-9, self.rng.random())) / lambda_bar
            if t >= self.horizon_s:
                break
            lambda_t = baseline_mu + sum(excitation_alpha * math.exp(-decay_beta * (t - ti)) for ti in history)
            if self.rng.random() <= (lambda_t / lambda_bar):
                history.append(t)
                idx += 1
                dur = min(self.horizon_s - t, self.rng.expovariate(1.0 / max(mean_duration_s, 0.2)))
                congestion_boost = min(0.4, 0.1 * len([h for h in history if t - h < 10.0]))
                intensity = min(1.0, self.rng.uniform(0.45, 0.75) + congestion_boost)
                events.append(
                    FaultEvent(
                        event_id=f"hwk_{fault_type}_{idx:03d}",
                        fault_type=fault_type,
                        target_component=target_component,
                        start_offset_s=round(t, 3),
                        duration_s=round(max(0.5, dur), 3),
                        intensity=round(intensity, 4),
                        seed=self._derive_seed(f"hwk:{fault_type}:{idx}"),
                        generation_mode="hawkes",
                        metadata={"branching_ratio": round(excitation_alpha / decay_beta, 3)},
                    )
                )
        return events

    def generate_ctmc_intermittent(
        self,
        fault_type: str,
        target_component: str,
        rate_healthy_to_degraded: float = 0.08,
        rate_degraded_to_down: float = 0.15,
        rate_degraded_to_healthy: float = 0.25,
        rate_down_to_healthy: float = 0.20,
    ) -> List[FaultEvent]:
        state = 0
        t = 0.0
        events: List[FaultEvent] = []
        idx = 0
        active_start: Optional[float] = None
        active_intensity = 0.0

        while t < self.horizon_s:
            if state == 0:
                t += self.rng.expovariate(rate_healthy_to_degraded)
                if t >= self.horizon_s:
                    break
                state = 1
                active_start = t
                active_intensity = 0.45
            elif state == 1:
                total_rate = rate_degraded_to_down + rate_degraded_to_healthy
                t_next = min(self.horizon_s, t + self.rng.expovariate(total_rate))
                if active_start is not None:
                    idx += 1
                    events.append(
                        FaultEvent(
                            event_id=f"ctmc_{fault_type}_{idx:03d}",
                            fault_type=fault_type,
                            target_component=target_component,
                            start_offset_s=round(active_start, 3),
                            duration_s=round(max(0.2, t_next - active_start), 3),
                            intensity=active_intensity,
                            seed=self._derive_seed(f"ctmc:{idx}"),
                            generation_mode="ctmc",
                            metadata={"markov_state": "DEGRADED"},
                        )
                    )
                t = t_next
                if t >= self.horizon_s:
                    break
                if self.rng.random() < (rate_degraded_to_down / total_rate):
                    state = 2
                    active_start = t
                    active_intensity = 0.95
                else:
                    state = 0
                    active_start = None
            else:
                t_next = min(self.horizon_s, t + self.rng.expovariate(rate_down_to_healthy))
                if active_start is not None:
                    idx += 1
                    events.append(
                        FaultEvent(
                            event_id=f"ctmc_{fault_type}_{idx:03d}",
                            fault_type=fault_type,
                            target_component=target_component,
                            start_offset_s=round(active_start, 3),
                            duration_s=round(max(0.2, t_next - active_start), 3),
                            intensity=active_intensity,
                            seed=self._derive_seed(f"ctmc:{idx}"),
                            generation_mode="ctmc",
                            metadata={"markov_state": "DOWN"},
                        )
                    )
                t = t_next
                state = 0
                active_start = None
        return events

    def generate_correlated_simultaneous(
        self,
        coupled_faults: List[Tuple[str, str]],
        correlation_rho: float = 0.85,
        start_offset_s: float = 35.0,
        base_duration_s: float = 18.0,
    ) -> List[FaultEvent]:
        z0 = self.rng.gauss(0.0, 1.0)
        events: List[FaultEvent] = []
        for idx, (ftype, comp) in enumerate(coupled_faults, start=1):
            zi = self.rng.gauss(0.0, 1.0)
            correlated_z = correlation_rho * z0 + math.sqrt(max(0.0, 1.0 - correlation_rho ** 2)) * zi
            u = 0.5 * (1.0 + math.erf(correlated_z / math.sqrt(2.0)))
            intensity = 0.40 + 0.58 * u
            jitter_start = max(0.0, start_offset_s + self.rng.uniform(-0.8, 1.2))
            dur = base_duration_s * (0.85 + 0.30 * u)
            events.append(
                FaultEvent(
                    event_id=f"corr_{idx:03d}",
                    fault_type=ftype,
                    target_component=comp,
                    start_offset_s=round(jitter_start, 3),
                    duration_s=round(dur, 3),
                    intensity=round(intensity, 4),
                    seed=self._derive_seed(f"corr:{ftype}:{idx}"),
                    generation_mode="correlated",
                    metadata={"correlation_rho": correlation_rho},
                )
            )
        return sorted(events, key=lambda e: e.start_offset_s)

    def propagate_cascade_on_graph(
        self,
        root_events: List[FaultEvent],
        dependency_graph: Dict[str, List[Dict[str, Any]]],
        percolation_threshold: float = 0.45,
        max_hops: int = 4,
    ) -> List[FaultEvent]:
        all_events = list(root_events)
        frontier = [(ev, 0) for ev in root_events]
        cascade_idx = 0

        while frontier:
            current_ev, hop = frontier.pop(0)
            if hop >= max_hops:
                continue
            for edge in dependency_graph.get(current_ev.target_component, []):
                p_transmit = min(1.0, current_ev.intensity * float(edge.get("coupling_weight", 0.5)))
                if p_transmit >= percolation_threshold and self.rng.random() <= p_transmit:
                    cascade_idx += 1
                    prop_start = current_ev.start_offset_s + float(edge.get("delay_s", 1.0))
                    if prop_start >= self.horizon_s:
                        continue
                    induced_intensity = round(min(1.0, current_ev.intensity * float(edge.get("amplification", 0.9))), 4)
                    induced_dur = round(min(self.horizon_s - prop_start, current_ev.duration_s * 0.85), 3)
                    child_ev = FaultEvent(
                        event_id=f"casc_{cascade_idx:03d}",
                        fault_type=edge.get("induced_fault", current_ev.fault_type),
                        target_component=edge["target"],
                        start_offset_s=round(prop_start, 3),
                        duration_s=max(0.5, induced_dur),
                        intensity=induced_intensity,
                        seed=self._derive_seed(f"casc:{cascade_idx}:{edge['target']}"),
                        generation_mode="cascade",
                        parent_event_id=current_ev.event_id,
                        metadata={
                            "hop": hop + 1,
                            "p_transmit": round(p_transmit, 4),
                            "percolation_threshold": percolation_threshold,
                        },
                    )
                    all_events.append(child_ev)
                    frontier.append((child_ev, hop + 1))

        return sorted(all_events, key=lambda e: e.start_offset_s)


def export_scenario_manifest(events: List[FaultEvent], out_path: str) -> str:
    Path(out_path).parent.mkdir(parents=True, exist_ok=True)
    with open(out_path, "w", encoding="utf-8") as fh:
        json.dump([asdict(e) for e in events], fh, indent=2)
    return out_path
