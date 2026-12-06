"""Contracts for rewrite audit journal records and deterministic edition replay."""

from __future__ import annotations

from dataclasses import asdict, dataclass
from typing import Any


@dataclass(frozen=True)
class JournalEntry:
    """Persisted WAL audit entry capturing a valve query rewrite and blocked tickets."""

    journal_id: str
    raw_query: str
    norm_query: str
    edition_id: str
    config_digest: str
    operating_temp_c: float
    operating_pressure_mpa: float
    tree_hash: str
    blocked_count: int
    created_at: str
    rejected_count: int = 0
    source_standard_system: str = ""

    def to_dict(self) -> dict[str, Any]:
        """Serialize journal entry to dictionary."""
        return asdict(self)


@dataclass(frozen=True)
class ReplayAuditResult:
    """Comparison between recorded historical rewrite hash and replayed rewrite tree."""

    journal_id: str
    recorded_edition_id: str
    replay_edition_id: str
    recorded_tree_hash: str
    replayed_tree_hash: str
    hash_match: bool
    recorded_blocked_count: int
    replayed_blocked_count: int
    drift_summary: str
    recorded_rejected_count: int = 0
    replayed_rejected_count: int = 0
    recorded_source_standard_system: str = ""
    replayed_source_standard_system: str = ""

    def to_dict(self) -> dict[str, Any]:
        """Serialize replay audit result to dictionary."""
        return asdict(self)
