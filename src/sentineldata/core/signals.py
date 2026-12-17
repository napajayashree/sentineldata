"""The common shape of everything a detection layer can report."""

from __future__ import annotations

from dataclasses import asdict, dataclass

BLOCK = "block"
WARN = "warn"


@dataclass
class Signal:
    layer: str  # contract | statistics | model | state
    check: str
    severity: str  # block | warn
    message: str
    column: str | None = None
    observed: float | str | None = None
    expected: float | str | None = None
    threshold: float | str | None = None

    def to_dict(self) -> dict:
        return asdict(self)


def decide(signals: list[Signal]) -> str:
    if any(s.severity == BLOCK for s in signals):
        return "QUARANTINE"
    return "PUBLISH_WITH_WARNING" if signals else "PUBLISH"
