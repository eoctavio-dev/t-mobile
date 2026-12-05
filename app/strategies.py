"""Strategy Pattern ortogonal: gobernanza de logging (eje A) x OpenTelemetry (eje B)."""

import asyncio
from abc import ABC, abstractmethod
from dataclasses import dataclass

DEFAULT_PATTERN = "hybrid_otel"


@dataclass(frozen=True)
class Quotas:
    """Cuotas simuladas (supuestos del laboratorio, no valores reales de GCP).

    Los valores por defecto conservan el comportamiento de v0.05/v0.06.
    """

    dlp_slots: int = 8  # llamadas DLP centrales en paralelo (semáforo)
    dlp_queue_limit: int = 0  # esperando semáforo antes de responder 429
    dlp_service_ms: float = 0.0  # tiempo de DLP central por registro de log
    sink_active_limit: int = 16  # peticiones simultáneas que soportan los Sinks
    sink_agent_quota: int | None = None  # agentes con Log Sink propio (507 al exceder)


class LoggingGovernanceStrategy(ABC):
    """Eje A: dónde se redacta la PII y cómo se enruta el log (capacidad)."""

    name: str
    local_dlp: bool = True  # False: la redacción ocurre después de formatear el log

    def __init__(self) -> None:
        self.quotas = Quotas()
        self.reset()

    def reset(self) -> None:
        self.active = 0
        self.rejected = 0  # presión acumulada en la ráfaga actual
        self.sink_agents: set[str] = set()

    def admit(self, agent_id: str | None = None) -> int | None:
        """Reserva capacidad; devuelve un HTTP de rechazo o None si se acepta."""
        rejection = self.check_capacity(agent_id)
        if rejection is None:
            self.active += 1
        return rejection

    def release(self) -> None:
        self.active -= 1
        if self.active == 0:
            self.rejected = 0

    async def dlp_stage(self, log_count: int) -> None:
        """Procesamiento DLP centralizado; sin costo para estrategias locales."""

    def _claim_sink(self, agent_id: str | None) -> bool:
        quota = self.quotas.sink_agent_quota
        if quota is None or agent_id is None or agent_id in self.sink_agents:
            return True
        if len(self.sink_agents) >= quota:
            return False
        self.sink_agents.add(agent_id)
        return True

    def _sink_exhausted(self, agent_id: str | None) -> bool:
        if (
            self.active + self.rejected >= self.quotas.sink_active_limit
            or not self._claim_sink(agent_id)
        ):
            self.rejected += 1
            return True
        return False

    @abstractmethod
    def check_capacity(self, agent_id: str | None) -> int | None: ...


class CentralizedSinksStrategy(LoggingGovernanceStrategy):
    """DLP central (semáforo + cola) tras formatear el log y Log Sinks con cuota."""

    name = "centralized_sinks"
    local_dlp = False

    def __init__(self) -> None:
        super().__init__()
        self._semaphore: tuple[asyncio.AbstractEventLoop, asyncio.Semaphore] | None = (
            None
        )

    def check_capacity(self, agent_id: str | None) -> int | None:
        if self._sink_exhausted(agent_id):
            return 507  # Log Sinks agotados
        if self.active >= self.quotas.dlp_slots + self.quotas.dlp_queue_limit:
            self.rejected += 1
            return 429  # cola del semáforo DLP central llena
        return None

    async def dlp_stage(self, log_count: int) -> None:
        if self.quotas.dlp_service_ms <= 0:
            return
        loop = asyncio.get_running_loop()
        if self._semaphore is None or self._semaphore[0] is not loop:
            self._semaphore = (loop, asyncio.Semaphore(self.quotas.dlp_slots))
        async with self._semaphore[1]:
            await asyncio.sleep(self.quotas.dlp_service_ms * log_count / 1000)


class DecentralizedSinksStrategy(LoggingGovernanceStrategy):
    """DLP local por agente, pero enrutamiento por Log Sinks con cuota."""

    name = "decentralized_sinks"

    def check_capacity(self, agent_id: str | None) -> int | None:
        return 507 if self._sink_exhausted(agent_id) else None


class HybridLogViewsStrategy(LoggingGovernanceStrategy):
    """DLP local pre-logger y Log Views por agent_id/team_id (sin límite de Sinks)."""

    name = "hybrid_log_views"

    def check_capacity(self, agent_id: str | None) -> int | None:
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


def apply_quotas(quotas: Quotas) -> None:
    for strategy in LOGGING_STRATEGIES.values():
        strategy.quotas = quotas
        strategy.reset()


def reset_quotas() -> None:
    apply_quotas(Quotas())
