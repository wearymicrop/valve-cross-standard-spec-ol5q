"""Service facade for pressure-temperature rating queries and edition snapshots."""

from __future__ import annotations

from typing import Sequence

from valve_spec_query.core.wal_vault import ValveSpecError, WalVault, parse_utc_iso
from valve_spec_query.flange_canon_map.contracts import AliasEdge

from .contracts import EditionSnapshot, PressureRatingCurve, WindowOverlapConflict
from .edition_catalog import (
    PressureDictCatalog,
    SEED_RATINGS,
    infer_standard_system,
    interpolate_allowable_mpa,
)


class PressureDictHubService:
    """Service providing edition lookup, effective-time arbitration, and MPa interpolation."""

    def __init__(self, vault: WalVault) -> None:
        self._vault = vault
        self._catalog = PressureDictCatalog(vault)

    def ensure_seed_edition(
        self,
        edition_id: str = "ed-gb-asme-2026.1",
        namespace: str = "valve_pressure_core",
        aliases: Sequence[AliasEdge] = (),
    ) -> EditionSnapshot:
        """Seed a default ACTIVE dictionary edition if the vault is currently empty."""
        row = self._vault.fetch_one(
            "SELECT edition_id FROM dict_editions WHERE namespace = ? AND status = 'ACTIVE'",
            (namespace,),
        )
        if row is not None:
            return self._catalog.load_edition(row["edition_id"])
        existing = self._vault.fetch_one(
            "SELECT edition_id FROM dict_editions WHERE edition_id = ?",
            (edition_id,),
        )
        if existing is not None:
            return self._catalog.load_edition(edition_id)
        return self._catalog.register_edition(
            edition_id=edition_id,
            namespace=namespace,
            version_num=1,
            effective_from="2026-01-01T00:00:00Z",
            effective_to="2027-01-01T00:00:00Z",
            ratings=SEED_RATINGS,
            aliases=aliases,
            status="ACTIVE",
            notes="Baseline GB/T + ASME pressure-temperature rating curve edition",
        )

    def register_edition(
        self,
        edition_id: str,
        namespace: str,
        version_num: int,
        effective_from: str,
        effective_to: str,
        ratings: Sequence[PressureRatingCurve],
        aliases: Sequence[AliasEdge],
        status: str = "DRAFT",
        notes: str = "",
    ) -> EditionSnapshot:
        """Register a new dictionary edition into the WAL vault."""
        return self._catalog.register_edition(
            edition_id=edition_id,
            namespace=namespace,
            version_num=version_num,
            effective_from=effective_from,
            effective_to=effective_to,
            ratings=ratings,
            aliases=aliases,
            status=status,
            notes=notes,
        )

    def get_active_edition(self, namespace: str = "valve_pressure_core", as_of_utc: str | None = None) -> EditionSnapshot:
        """Fetch the active edition, verifying half-open window containment when as_of_utc is given."""
        overlaps = self._catalog.detect_window_overlaps(namespace, statuses=("ACTIVE",))
        if overlaps:
            raise ValveSpecError(
                "EDITION_WINDOW_OVERLAP",
                f"Overlapping ACTIVE editions in {namespace}: {overlaps[0].edition_a} vs {overlaps[0].edition_b}",
                detail={"conflicts": [c.to_dict() for c in overlaps]},
            )
        rows = self._vault.fetch_all(
            "SELECT edition_id, effective_from, effective_to FROM dict_editions "
            "WHERE namespace = ? AND status = 'ACTIVE' ORDER BY version_num DESC",
            (namespace,),
        )
        if not rows:
            raise ValveSpecError("NO_ACTIVE_EDITION", f"No ACTIVE dictionary edition for namespace {namespace}")
        if as_of_utc is not None:
            target = parse_utc_iso(as_of_utc)
            matching = [
                r for r in rows
                if parse_utc_iso(r["effective_from"]) <= target < parse_utc_iso(r["effective_to"])
            ]
            if not matching:
                raise ValveSpecError(
                    "NO_EFFECTIVE_EDITION_AT_TIME",
                    f"No ACTIVE edition covers timestamp {as_of_utc}",
                )
            return self._catalog.load_edition(matching[0]["edition_id"])
        return self._catalog.load_edition(rows[0]["edition_id"])

    def load_edition(self, edition_id: str) -> EditionSnapshot:
        """Load a specific dictionary edition by ID (used for replay and inspection)."""
        return self._catalog.load_edition(edition_id)

    def check_window_conflicts(self, namespace: str = "valve_pressure_core") -> list[WindowOverlapConflict]:
        """Return any overlapping UTC half-open effective windows across ACTIVE/STAGED editions."""
        return self._catalog.detect_window_overlaps(namespace, statuses=("ACTIVE", "STAGED"))

    def lookup_allowable_mpa(
        self,
        edition_id: str,
        pressure_class: str,
        material_grade: str,
        operating_temp_c: float,
        standard_code: str | None = None,
    ) -> float | None:
        """Compute interpolated allowable MPa for an isolated (system, class, material) triple.

        ``standard_code`` selects the rating standard system. When omitted it is inferred
        from the pressure-class designation; if it cannot be inferred the lookup returns
        ``None`` rather than borrowing another system's curve. The triple is strictly
        partitioned: a curve from a different standard system or a different body material
        (including a WCB fallback) is never used to fill a missing combination.
        """
        resolved_system = standard_code if standard_code is not None else infer_standard_system(pressure_class)
        snapshot = self._catalog.load_edition(edition_id)
        return interpolate_allowable_mpa(
            snapshot.ratings, resolved_system, pressure_class, material_grade, operating_temp_c
        )
