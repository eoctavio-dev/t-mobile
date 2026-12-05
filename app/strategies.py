"""Strategy Pattern ortogonal: gobernanza de logging (eje A) x OpenTelemetry (eje B)."""

from abc import ABC, abstractmethod
from dataclasses import dataclass

DEFAULT_PATTERN = "hybrid_otel"


class LoggingGovernanceStrategy(ABC):
    """Eje A: dónde se redacta la PII y cómo se enruta el log (capacidad)."""

    name: str
    local_dlp: bool = True

    def __init__(self) -> None:
        self.active = 0

    def admit(self) -> int | None:
        """Reserva capacidad; devuelve un HTTP de rechazo o None si se acepta."""
        rejection = self.check_capacity()
        if rejection is None:
            self.active += 1
        return rejection

    def release(self) -> None:
        self.active -= 1

    @abstractmethod
    def check_capacity(self) -> int | None: ...


class CentralizedSinksStrategy(LoggingGovernanceStrategy):
    """DLP central (semáforo) y límite de Log Sinks compartidos."""

    name = "centralized_sinks"
    local_dlp = False

    def __init__(self, dlp_slots: int = 8, sink_limit: int = 16) -> None:
        super().__init__()
        self.dlp_slots = dlp_slots
        self.sink_limit = sink_limit
        self.rejected = 0  # presión acumulada en la ráfaga actual

    def check_capacity(self) -> int | None:
        if self.active + self.rejected >= self.sink_limit:
            self.rejected += 1
            return 507  # Log Sinks agotados
        if self.active >= self.dlp_slots:
            self.rejected += 1
            return 429  # contención del semáforo DLP central
        return None

    def release(self) -> None:
        super().release()
        if self.active == 0:
            self.rejected = 0


class DecentralizedSinksStrategy(LoggingGovernanceStrategy):
    """DLP local por agente, pero enrutamiento por Log Sinks con cuota."""

    name = "decentralized_sinks"

    def __init__(self, sink_limit: int = 16) -> None:
        super().__init__()
        self.sink_limit = sink_limit

    def check_capacity(self) -> int | None:
        return 507 if self.active >= self.sink_limit else None


class HybridLogViewsStrategy(LoggingGovernanceStrategy):
    """DLP local pre-logger y Log Views por agent_id/team_id (sin límite de Sinks)."""

    name = "hybrid_log_views"

    def check_capacity(self) -> int | None:
        return None


@dataclass(frozen=True)
class ObservabilityStrategy:
    """Eje B: qué tramos conservan el contexto W3C y el log estructurado."""

    name: str
    propagate_to_agent: bool  # extract en el agente
    propagate_to_tools: bool  # inject hacia las herramientas MCP
    structured_logs: bool  # jsonPayload con trace/spanId intactos


BROKEN_OTEL = ObservabilityStrategy("broken_otel", False, False, False)
PARTIAL_OTEL = ObservabilityStrategy("partial_otel", True, False, True)
W3C_FULL_OTEL = ObservabilityStrategy("w3c_full_otel", True, True, True)

LOGGING_STRATEGIES: dict[str, LoggingGovernanceStrategy] = {
    strategy.name: strategy
    for strategy in (
        CentralizedSinksStrategy(),
        DecentralizedSinksStrategy(),
        HybridLogViewsStrategy(),
    )
}
OTEL_STRATEGIES: dict[str, ObservabilityStrategy] = {
    strategy.name: strategy for strategy in (BROKEN_OTEL, PARTIAL_OTEL, W3C_FULL_OTEL)
}

# X-Arch-Pattern (v0.05) mapeado a combinaciones predefinidas.
LEGACY_PATTERNS: dict[str, tuple[str, str]] = {
    "centralized": ("centralized_sinks", "w3c_full_otel"),
    "broken_otel": ("decentralized_sinks", "broken_otel"),
    "hybrid_otel": ("hybrid_log_views", "w3c_full_otel"),
}


@dataclass(frozen=True)
class Combination:
    logging: LoggingGovernanceStrategy
    otel: ObservabilityStrategy
    label: str  # valor de la etiqueta `arch_pattern` en las métricas

    @property
    def combination_id(self) -> str:
        return f"{self.logging.name}+{self.otel.name}"


def all_combination_ids() -> list[str]:
    return [f"{a}+{b}" for a in LOGGING_STRATEGIES for b in OTEL_STRATEGIES]


def resolve(
    arch_pattern: str | None = None,
    logging_name: str | None = None,
    otel_name: str | None = None,
) -> Combination | None:
    """Devuelve la combinación pedida o None si algún valor es desconocido."""
    legacy = arch_pattern or DEFAULT_PATTERN
    if legacy not in LEGACY_PATTERNS:
        return None
    default_logging, default_otel = LEGACY_PATTERNS[legacy]
    logging_strategy = LOGGING_STRATEGIES.get(logging_name or default_logging)
    otel = OTEL_STRATEGIES.get(otel_name or default_otel)
    if logging_strategy is None or otel is None:
        return None
    combination = Combination(logging_strategy, otel, label=legacy)
    if logging_name or otel_name:
        return Combination(logging_strategy, otel, label=combination.combination_id)
    return combination
