"""Contracts for valve specification beam-search rewrite trees and cache metadata."""

from __future__ import annotations

from dataclasses import asdict, dataclass
from typing import Any

from valve_spec_query.overpressure_blocker.contracts import OverpressureBlockTicket


@dataclass(frozen=True)
class RewriteBranch:
    """Single beam hypothesis representing a normalized valve specification path."""

    tokens: tuple[str, ...]
    slot_tags: tuple[str, ...]
    raw_log_prob: float
    normalized_score: float
    canonical_model: str
    pressure_class: str
    material_grade: str
    safety_status: str

    def to_dict(self) -> dict[str, Any]:
        """Serialize rewrite branch to dictionary."""
        return {
            "tokens": list(self.tokens),
            "slot_tags": list(self.slot_tags),
            "raw_log_prob": round(self.raw_log_prob, 6),
            "normalized_score": round(self.normalized_score, 6),
            "canonical_model": self.canonical_model,
            "pressure_class": self.pressure_class,
            "material_grade": self.material_grade,
            "safety_status": self.safety_status,
        }


@dataclass(frozen=True)
class RewriteTreeResult:
    """Complete rewrite tree and blocked overpressure substitutions for a query."""

    raw_query: str
    normalized_query: str
    edition_id: str
    dict_digest: str
    config_digest: str
    cache_key: str
    cache_hit: bool
    branches: tuple[RewriteBranch, ...]
    blocked_tickets: tuple[OverpressureBlockTicket, ...]
    ood_rejected: bool
    tree_hash: str

    def to_dict(self) -> dict[str, Any]:
        """Serialize rewrite tree result to JSON-ready dictionary."""
        return {
            "raw_query": self.raw_query,
            "normalized_query": self.normalized_query,
            "edition_id": self.edition_id,
            "dict_digest": self.dict_digest,
            "config_digest": self.config_digest,
            "cache_key": self.cache_key,
            "cache_hit": self.cache_hit,
            "branches": [b.to_dict() for b in self.branches],
            "blocked_tickets": [t.to_dict() for t in self.blocked_tickets],
            "ood_rejected": self.ood_rejected,
            "tree_hash": self.tree_hash,
        }
