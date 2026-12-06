"""Contracts for pressure-temperature rating editions and UTC effective windows."""

from __future__ import annotations

from dataclasses import asdict, dataclass
from typing import Any

from valve_spec_query.flange_canon_map.contracts import AliasEdge


@dataclass(frozen=True)
class PressureRatingCurve:
    """Single temperature-pressure anchor point for a valve class and body material."""

    standard_code: str
    pressure_class: str
    material_grade: str
    temp_c: float
    max_mpa: float

    def to_dict(self) -> dict[str, Any]:
        """Serialize rating point into dictionary."""
        return asdict(self)


@dataclass(frozen=True)
class WindowOverlapConflict:
    """Conflict report emitted when two active editions overlap on [from, to) UTC."""

    edition_a: str
    edition_b: str
    namespace: str
    overlap_start: str
    overlap_end: str
    reason_code: str = "EDITION_WINDOW_OVERLAP"

    def to_dict(self) -> dict[str, Any]:
        """Serialize window overlap conflict."""
        return asdict(self)


@dataclass(frozen=True)
class EditionSnapshot:
    """Immutable view of a pressure dictionary edition loaded from SQLite WAL."""

    edition_id: str
    namespace: str
    version_num: int
    lock_version: int
    status: str
    effective_from: str
    effective_to: str
    dict_digest: str
    ratings: tuple[PressureRatingCurve, ...]
    aliases: tuple[AliasEdge, ...]

    def to_dict(self) -> dict[str, Any]:
        """Serialize edition snapshot including curves and alias count."""
        return {
            "edition_id": self.edition_id,
            "namespace": self.namespace,
            "version_num": self.version_num,
            "lock_version": self.lock_version,
            "status": self.status,
            "effective_from": self.effective_from,
            "effective_to": self.effective_to,
            "dict_digest": self.dict_digest,
            "rating_count": len(self.ratings),
            "alias_count": len(self.aliases),
        }
