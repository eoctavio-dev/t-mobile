"""Strategy Pattern: las tres propuestas arquitectónicas bajo evaluación."""

from abc import ABC, abstractmethod

DEFAULT_PATTERN = "hybrid_otel"


class ArchStrategy(ABC):
    name: str
    propagate_w3c: bool = True
    structured_logs: bool = True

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


class CentralizedStrategy(ArchStrategy):
    """DLP central (semáforo) y límite de Log Sinks compartidos."""

    name = "centralized"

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


class BrokenOtelStrategy(ArchStrategy):
    """Pierde la propagación W3C, emite logs sin correlación y limita Sinks."""

    name = "broken_otel"
    propagate_w3c = False
    structured_logs = False

    def __init__(self, sink_limit: int = 16) -> None:
        super().__init__()
        self.sink_limit = sink_limit

    def check_capacity(self) -> int | None:
        return 507 if self.active >= self.sink_limit else None


class HybridOtelStrategy(ArchStrategy):
    """DLP local, W3C intacto y Log Views (sin límite de Sinks)."""

    name = "hybrid_otel"

    def check_capacity(self) -> int | None:
        return None


STRATEGIES: dict[str, ArchStrategy] = {
    strategy.name: strategy
    for strategy in (CentralizedStrategy(), BrokenOtelStrategy(), HybridOtelStrategy())
}


def get_strategy(name: str | None) -> ArchStrategy | None:
    return STRATEGIES.get(name or DEFAULT_PATTERN)
