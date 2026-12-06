"""Contracts for optimistic-locked dictionary edition promotion and rollback."""

from __future__ import annotations

from dataclasses import asdict, dataclass
from typing import Any


@dataclass(frozen=True)
class EditionTransitionRequest:
    """Optimistic-locked state transition command for a pressure dictionary edition."""

    edition_id: str
    expected_lock_version: int
    target_status: str
    reason: str = ""

    def to_dict(self) -> dict[str, Any]:
        """Serialize transition request into a dictionary."""
        return asdict(self)


@dataclass(frozen=True)
class EditionPromotionReceipt:
    """Audit receipt returned after a dictionary edition state transition."""

    edition_id: str
    namespace: str
    previous_status: str
    new_status: str
    new_lock_version: int
    dict_digest: str
    invalidated_cache_rows: int
    promoted_at: str

    def to_dict(self) -> dict[str, Any]:
        """Serialize promotion receipt to JSON-friendly dictionary."""
        return asdict(self)
