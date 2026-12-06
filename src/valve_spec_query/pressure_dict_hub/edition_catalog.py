"""Catalog persistence, piecewise pressure interpolation, and UTC window arbitration."""

from __future__ import annotations

from datetime import datetime
from typing import Sequence

from valve_spec_query.core.wal_vault import (
    ValveSpecError,
    WalVault,
    canonical_sha256,
    parse_utc_iso,
    utc_now_iso,
)
from valve_spec_query.flange_canon_map.contracts import AliasEdge

from .contracts import EditionSnapshot, PressureRatingCurve, WindowOverlapConflict

SEED_RATINGS: tuple[PressureRatingCurve, ...] = (
    # GB/T PN16 WCB & CF8
    PressureRatingCurve("GB/T", "PN16", "MAT_WCB", 20.0, 1.60),
    PressureRatingCurve("GB/T", "PN16", "MAT_WCB", 120.0, 1.50),
    PressureRatingCurve("GB/T", "PN16", "MAT_WCB", 250.0, 1.30),
    PressureRatingCurve("GB/T", "PN16", "MAT_WCB", 350.0, 1.05),
    PressureRatingCurve("GB/T", "PN16", "MAT_CF8", 20.0, 1.60),
    PressureRatingCurve("GB/T", "PN16", "MAT_CF8", 200.0, 1.28),
    # GB/T PN25 WCB
    PressureRatingCurve("GB/T", "PN25", "MAT_WCB", 20.0, 2.50),
    PressureRatingCurve("GB/T", "PN25", "MAT_WCB", 120.0, 2.34),
    PressureRatingCurve("GB/T", "PN25", "MAT_WCB", 250.0, 2.02),
    PressureRatingCurve("GB/T", "PN25", "MAT_WCB", 350.0, 1.68),
    # GB/T PN40 WCB & CF8M
    PressureRatingCurve("GB/T", "PN40", "MAT_WCB", 20.0, 4.00),
    PressureRatingCurve("GB/T", "PN40", "MAT_WCB", 120.0, 3.74),
    PressureRatingCurve("GB/T", "PN40", "MAT_WCB", 250.0, 3.24),
    PressureRatingCurve("GB/T", "PN40", "MAT_WCB", 350.0, 2.68),
    PressureRatingCurve("GB/T", "PN40", "MAT_CF8M", 20.0, 4.00),
    PressureRatingCurve("GB/T", "PN40", "MAT_CF8M", 250.0, 3.10),
    # ASME Class150 -> PN20 nominal curve
    PressureRatingCurve("ASME", "Class150", "MAT_WCB", 20.0, 1.96),
    PressureRatingCurve("ASME", "Class150", "MAT_WCB", 120.0, 1.68),
    PressureRatingCurve("ASME", "Class150", "MAT_WCB", 250.0, 1.21),
    PressureRatingCurve("ASME", "Class150", "MAT_WCB", 350.0, 0.84),
    PressureRatingCurve("ASME", "PN20", "MAT_WCB", 20.0, 1.96),
    PressureRatingCurve("ASME", "PN20", "MAT_WCB", 120.0, 1.68),
    PressureRatingCurve("ASME", "PN20", "MAT_WCB", 250.0, 1.21),
    # ASME Class150 -> PN20 nominal curve for A105 forged carbon steel (Group 1.1, shared with WCB)
    PressureRatingCurve("ASME", "Class150", "MAT_A105", 20.0, 1.96),
    PressureRatingCurve("ASME", "Class150", "MAT_A105", 120.0, 1.68),
    PressureRatingCurve("ASME", "Class150", "MAT_A105", 250.0, 1.21),
    PressureRatingCurve("ASME", "Class150", "MAT_A105", 350.0, 0.84),
    PressureRatingCurve("ASME", "PN20", "MAT_A105", 20.0, 1.96),
    PressureRatingCurve("ASME", "PN20", "MAT_A105", 120.0, 1.68),
    PressureRatingCurve("ASME", "PN20", "MAT_A105", 250.0, 1.21),
    # ASME Class300 -> PN50 nominal curve
    PressureRatingCurve("ASME", "Class300", "MAT_WCB", 20.0, 5.11),
    PressureRatingCurve("ASME", "Class300", "MAT_WCB", 120.0, 4.65),
    PressureRatingCurve("ASME", "Class300", "MAT_WCB", 250.0, 4.19),
    PressureRatingCurve("ASME", "Class300", "MAT_WCB", 350.0, 3.69),
    PressureRatingCurve("ASME", "PN50", "MAT_WCB", 20.0, 5.11),
    PressureRatingCurve("ASME", "PN50", "MAT_WCB", 120.0, 4.65),
    PressureRatingCurve("ASME", "PN50", "MAT_WCB", 250.0, 4.19),
    # ASME Class300 -> PN50 nominal curve for A105 forged carbon steel (Group 1.1)
    PressureRatingCurve("ASME", "Class300", "MAT_A105", 20.0, 5.11),
    PressureRatingCurve("ASME", "Class300", "MAT_A105", 120.0, 4.65),
    PressureRatingCurve("ASME", "Class300", "MAT_A105", 250.0, 4.19),
    PressureRatingCurve("ASME", "Class300", "MAT_A105", 350.0, 3.69),
    PressureRatingCurve("ASME", "PN50", "MAT_A105", 20.0, 5.11),
    PressureRatingCurve("ASME", "PN50", "MAT_A105", 120.0, 4.65),
    PressureRatingCurve("ASME", "PN50", "MAT_A105", 250.0, 4.19),
)


def compute_edition_digest(
    ratings: Sequence[PressureRatingCurve],
    aliases: Sequence[AliasEdge],
) -> str:
    """Compute canonical SHA-256 digest of ratings and alias rules."""
    payload = {
        "ratings": [
            (r.standard_code, r.pressure_class, r.material_grade, round(r.temp_c, 3), round(r.max_mpa, 4))
            for r in sorted(ratings, key=lambda x: (x.standard_code, x.pressure_class, x.material_grade, x.temp_c))
        ],
        "aliases": [
            (a.src_term, a.dst_term, a.category, a.standard_system, round(a.weight, 4))
            for a in sorted(aliases, key=lambda x: (x.src_term, x.dst_term, x.category))
        ],
    }
    return canonical_sha256(payload)


def check_half_open_overlap(
    start_a: datetime,
    end_a: datetime,
    start_b: datetime,
    end_b: datetime,
) -> tuple[datetime, datetime] | None:
    """Check overlap between two half-open UTC intervals [start, end)."""
    if start_a >= end_a or start_b >= end_b:
        raise ValveSpecError(
            "INVALID_EFFECTIVE_WINDOW",
            "Effective window must satisfy effective_from < effective_to",
        )
    latest_start = max(start_a, start_b)
    earliest_end = min(end_a, end_b)
    if latest_start < earliest_end:
        return (latest_start, earliest_end)
    return None


def infer_standard_system(pressure_class: str) -> str:
    """Infer the rating standard system from a bare pressure-class designation.

    Used only as a fallback when alias provenance does not carry an explicit system.
    Unknown designations return an empty string so callers treat them as unverifiable
    instead of silently borrowing another system's curve.
    """
    token = (pressure_class or "").strip().upper()
    if not token:
        return ""
    if token.startswith("CLASS") or token.startswith("CL") or token.endswith("LB"):
        return "ASME"
    if token.startswith("PN"):
        return "GB/T"
    return ""


def interpolate_allowable_mpa(
    curves: Sequence[PressureRatingCurve],
    standard_code: str,
    pressure_class: str,
    material_grade: str,
    operating_temp_c: float,
) -> float | None:
    """Piecewise linear derating interpolation isolated to (system, class, material).

    The lookup is strictly partitioned by rating standard system, pressure class and
    material grade. A missing combination returns ``None`` and must be intercepted by
    the caller; curves from another system/material are never used to fill the gap.
    """
    if not standard_code:
        return None
    pts = sorted(
        (
            c
            for c in curves
            if c.standard_code == standard_code
            and c.pressure_class == pressure_class
            and c.material_grade == material_grade
        ),
        key=lambda x: x.temp_c,
    )
    if not pts:
        return None
    if operating_temp_c <= pts[0].temp_c:
        return pts[0].max_mpa
    if operating_temp_c >= pts[-1].temp_c:
        # Above maximum rated curve point: conservative steep derating or reject
        last = pts[-1]
        excess = operating_temp_c - last.temp_c
        return max(0.0, round(last.max_mpa - excess * 0.015, 4))
    for left, right in zip(pts, pts[1:]):
        if left.temp_c <= operating_temp_c <= right.temp_c:
            span = right.temp_c - left.temp_c
            if span <= 1e-9:
                return min(left.max_mpa, right.max_mpa)
            ratio = (operating_temp_c - left.temp_c) / span
            return round(left.max_mpa + ratio * (right.max_mpa - left.max_mpa), 4)
    return None


class PressureDictCatalog:
    """SQLite-backed pressure dictionary edition store and window conflict detector."""

    def __init__(self, vault: WalVault) -> None:
        self.vault = vault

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
        """Persist a new pressure dictionary edition and validate UTC half-open window."""
        start_dt = parse_utc_iso(effective_from)
        end_dt = parse_utc_iso(effective_to)
        if start_dt >= end_dt:
            raise ValveSpecError(
                "INVALID_EFFECTIVE_WINDOW",
                f"Edition {edition_id} has invalid window [{effective_from}, {effective_to})",
            )
        digest = compute_edition_digest(ratings, aliases)
        now = utc_now_iso()
        with self.vault.connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            existing = conn.execute(
                "SELECT edition_id FROM dict_editions WHERE edition_id = ?",
                (edition_id,),
            ).fetchone()
            if existing is not None:
                conn.rollback()
                raise ValveSpecError("DUPLICATE_EDITION_ID", f"Edition {edition_id} already exists")
            conn.execute(
                "INSERT INTO dict_editions (edition_id, namespace, version_num, lock_version, status, "
                "effective_from, effective_to, dict_digest, notes, created_at, updated_at) "
                "VALUES (?, ?, ?, 1, ?, ?, ?, ?, ?, ?, ?)",
                (
                    edition_id,
                    namespace,
                    version_num,
                    status,
                    effective_from,
                    effective_to,
                    digest,
                    notes,
                    now,
                    now,
                ),
            )
            for r in ratings:
                conn.execute(
                    "INSERT INTO pressure_ratings (edition_id, standard_code, pressure_class, material_grade, temp_c, max_mpa) "
                    "VALUES (?, ?, ?, ?, ?, ?)",
                    (edition_id, r.standard_code, r.pressure_class, r.material_grade, r.temp_c, r.max_mpa),
                )
            for a in aliases:
                conn.execute(
                    "INSERT INTO alias_rules (edition_id, src_term, dst_term, category, standard_system, weight) "
                    "VALUES (?, ?, ?, ?, ?, ?)",
                    (edition_id, a.src_term, a.dst_term, a.category, a.standard_system, a.weight),
                )
            conn.commit()
        return self.load_edition(edition_id)

    def load_edition(self, edition_id: str) -> EditionSnapshot:
        """Load complete EditionSnapshot by ID."""
        row = self.vault.fetch_one(
            "SELECT * FROM dict_editions WHERE edition_id = ?",
            (edition_id,),
        )
        if row is None:
            raise ValveSpecError("EDITION_NOT_FOUND", f"Edition {edition_id} not found")
        rating_rows = self.vault.fetch_all(
            "SELECT standard_code, pressure_class, material_grade, temp_c, max_mpa "
            "FROM pressure_ratings WHERE edition_id = ? ORDER BY standard_code, pressure_class, material_grade, temp_c",
            (edition_id,),
        )
        alias_rows = self.vault.fetch_all(
            "SELECT src_term, dst_term, category, standard_system, weight "
            "FROM alias_rules WHERE edition_id = ? ORDER BY src_term, dst_term",
            (edition_id,),
        )
        return EditionSnapshot(
            edition_id=row["edition_id"],
            namespace=row["namespace"],
            version_num=int(row["version_num"]),
            lock_version=int(row["lock_version"]),
            status=row["status"],
            effective_from=row["effective_from"],
            effective_to=row["effective_to"],
            dict_digest=row["dict_digest"],
            ratings=tuple(PressureRatingCurve(**r) for r in rating_rows),
            aliases=tuple(AliasEdge(**a) for a in alias_rows),
        )

    def detect_window_overlaps(self, namespace: str, statuses: tuple[str, ...] = ("ACTIVE", "STAGED")) -> list[WindowOverlapConflict]:
        """Find any overlapping [effective_from, effective_to) intervals within namespace."""
        placeholders = ",".join("?" for _ in statuses)
        rows = self.vault.fetch_all(
            f"SELECT edition_id, namespace, effective_from, effective_to FROM dict_editions "
            f"WHERE namespace = ? AND status IN ({placeholders}) ORDER BY effective_from, edition_id",
            (namespace, *statuses),
        )
        conflicts: list[WindowOverlapConflict] = []
        for idx, left in enumerate(rows):
            l_start = parse_utc_iso(left["effective_from"])
            l_end = parse_utc_iso(left["effective_to"])
            for right in rows[idx + 1:]:
                r_start = parse_utc_iso(right["effective_from"])
                r_end = parse_utc_iso(right["effective_to"])
                overlap = check_half_open_overlap(l_start, l_end, r_start, r_end)
                if overlap is not None:
                    conflicts.append(
                        WindowOverlapConflict(
                            edition_a=left["edition_id"],
                            edition_b=right["edition_id"],
                            namespace=namespace,
                            overlap_start=overlap[0].strftime("%Y-%m-%dT%H:%M:%SZ"),
                            overlap_end=overlap[1].strftime("%Y-%m-%dT%H:%M:%SZ"),
                        )
                    )
        return conflicts
