"""Contracts for valve specification beam-search rewrite trees and cache metadata."""

from __future__ import annotations

from dataclasses import asdict, dataclass
from typing import Any

from valve_spec_query.overpressure_blocker.contracts import BranchRejection, OverpressureBlockTicket


@dataclass(frozen=True)
class RewriteBranch:
    """Single beam hypothesis representing a normalized valve specification path.

    ``standard_system`` is the rating system owning the branch's pressure class;
    ``source_standard_system`` is the system the query pressure requirement originated
    from. ``cross_standard_downgrade`` is True when the branch substituted a pressure
    class from a different rating standard, and ``derating_ratio`` records the resulting
    allowable-pressure ratio so a derated substitute is never presented as equivalent.
    """

    tokens: tuple[str, ...]
    slot_tags: tuple[str, ...]
    raw_log_prob: float
    normalized_score: float
    canonical_model: str
    pressure_class: str
    material_grade: str
    safety_status: str
    standard_system: str = ""
    source_standard_system: str = ""
    cross_standard_downgrade: bool = False
    derating_ratio: float | None = None
    allowable_mpa: float | None = None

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
            "standard_system": self.standard_system,
            "source_standard_system": self.source_standard_system,
            "cross_standard_downgrade": self.cross_standard_downgrade,
            "derating_ratio": round(self.derating_ratio, 6) if self.derating_ratio is not None else None,
            "allowable_mpa": self.allowable_mpa,
        }


@dataclass(frozen=True)
class RewriteTreeResult:
    """Complete rewrite tree, blocked/rejected substitutions, and system attribution."""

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
    rejected_branches: tuple[BranchRejection, ...] = ()
    source_standard_system: str = ""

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
            "rejected_branches": [r.to_dict() for r in self.rejected_branches],
            "ood_rejected": self.ood_rejected,
            "tree_hash": self.tree_hash,
            "source_standard_system": self.source_standard_system,
        }
