"""Architecture descriptors; inclusion does not imply a deployed implementation."""

from dataclasses import dataclass

TELEMETRY_TOPOLOGIES = (
    "centralized_sinks",
    "decentralized_sinks",
    "hybrid_log_views",
    "direct_export",
    "centralized_otel_collector",
    "distributed_otel_collectors",
)

RUNTIME_MODELS = (
    "single_event_loop",
    "multiple_event_loops",
    "multithreading",
    "multiprocessing",
    "isolated_containers",
    "shared_containers",
)


@dataclass(frozen=True)
class Architecture:
    """A topology/runtime combination, not a claim about a real deployment."""

    topology: str
    runtime_model: str

    def __post_init__(self) -> None:
        if self.topology not in TELEMETRY_TOPOLOGIES:
            raise ValueError(f"Unknown telemetry topology: {self.topology!r}")
        if self.runtime_model not in RUNTIME_MODELS:
            raise ValueError(f"Unknown runtime model: {self.runtime_model!r}")

    @property
    def architecture_id(self) -> str:
        return f"{self.topology}+{self.runtime_model}"
