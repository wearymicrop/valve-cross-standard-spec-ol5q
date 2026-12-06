"""Contracts for alias graph edges, Tarjan cycle diagnostics, and canonical mapping."""

from __future__ import annotations

from dataclasses import asdict, dataclass
from typing import Any


@dataclass(frozen=True)
class AliasEdge:
    """Directed conversion or alias edge between industrial valve specification terms."""

    src_term: str
    dst_term: str
    category: str
    standard_system: str
    weight: float = 1.0
    bidirectional: bool = False

    def to_dict(self) -> dict[str, Any]:
        """Serialize alias edge to dictionary."""
        return asdict(self)


@dataclass(frozen=True)
class CycleDiagnostic:
    """Diagnostic record emitted when Tarjan SCC detects a circular rewrite rule."""

    cycle_nodes: tuple[str, ...]
    broken_edge: tuple[str, str]
    reason_code: str = "ALIAS_DEPENDENCY_CYCLE"

    def to_dict(self) -> dict[str, Any]:
        """Serialize cycle diagnostic to dictionary."""
        return {
            "cycle_nodes": list(self.cycle_nodes),
            "broken_edge": list(self.broken_edge),
            "reason_code": self.reason_code,
        }


@dataclass(frozen=True)
class CanonResolution:
    """Result of resolving an alias term to its canonical designation and equivalents."""

    query_term: str
    canonical_term: str
    standard_system: str
    equivalents: tuple[str, ...]
    conversion_hops: int
    cycles_detected: tuple[CycleDiagnostic, ...]

    def to_dict(self) -> dict[str, Any]:
        """Serialize canonical resolution to dictionary."""
        return {
            "query_term": self.query_term,
            "canonical_term": self.canonical_term,
            "standard_system": self.standard_system,
            "equivalents": list(self.equivalents),
            "conversion_hops": self.conversion_hops,
            "cycles_detected": [c.to_dict() for c in self.cycles_detected],
        }
