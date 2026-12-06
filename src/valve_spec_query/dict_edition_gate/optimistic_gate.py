"""Optimistic-locking promotion state machine for pressure dictionary editions."""

from __future__ import annotations

from valve_spec_query.core.wal_vault import (
    ValveSpecError,
    WalVault,
    parse_utc_iso,
    utc_now_iso,
)
from valve_spec_query.flange_canon_map.service import FlangeCanonService
from valve_spec_query.pressure_dict_hub.contracts import EditionSnapshot
from valve_spec_query.pressure_dict_hub.service import PressureDictHubService

ALLOWED_EDITION_TRANSITIONS: dict[str, tuple[str, ...]] = {
    "DRAFT": ("STAGED", "ACTIVE", "RETIRED"),
    "STAGED": ("ACTIVE", "RETIRED"),
    "ACTIVE": ("RETIRED",),
    "RETIRED": ("ACTIVE",),
}


class OptimisticEditionGate:
    """Enforces valid state transitions, Tarjan acyclicity, UTC window isolation, and CAS locks."""

    def __init__(
        self,
        vault: WalVault,
        dict_hub: PressureDictHubService,
        canon_service: FlangeCanonService,
    ) -> None:
        self.vault = vault
        self.dict_hub = dict_hub
        self.canon_service = canon_service

    def validate_before_activation(self, snapshot: EditionSnapshot) -> None:
        """Verify alias acyclicity and UTC half-open window boundaries prior to activation."""
        if snapshot.aliases:
            self.canon_service.assert_acyclic(snapshot.aliases)
        start_dt = parse_utc_iso(snapshot.effective_from)
        end_dt = parse_utc_iso(snapshot.effective_to)
        if start_dt >= end_dt:
            raise ValveSpecError(
                "INVALID_EFFECTIVE_WINDOW",
                f"Edition {snapshot.edition_id} has invalid UTC window",
            )
        # Verify no STAGED edition overlaps if staying in STAGED; when promoting to ACTIVE,
        # existing ACTIVE editions in the same namespace will be retired atomically.
        other_active = self.vault.fetch_all(
            "SELECT edition_id, effective_from, effective_to FROM dict_editions "
            "WHERE namespace = ? AND status = 'STAGED' AND edition_id != ?",
            (snapshot.namespace, snapshot.edition_id),
        )
        for row in other_active:
            o_start = parse_utc_iso(row["effective_from"])
            o_end = parse_utc_iso(row["effective_to"])
            if max(start_dt, o_start) < min(end_dt, o_end):
                raise ValveSpecError(
                    "EDITION_WINDOW_OVERLAP",
                    f"Edition {snapshot.edition_id} overlaps STAGED edition {row['edition_id']}",
                    detail={
                        "edition_id": snapshot.edition_id,
                        "conflicting_edition": row["edition_id"],
                    },
                )

    def transition(
        self,
        edition_id: str,
        expected_lock_version: int,
        target_status: str,
        reason: str = "",
    ) -> tuple[str, dict[str, object]]:
        """Perform CAS-guarded transition in WAL vault and return (previous_status, row)."""
        snapshot = self.dict_hub.load_edition(edition_id)
        allowed = ALLOWED_EDITION_TRANSITIONS.get(snapshot.status, ())
        if target_status not in allowed:
            raise ValveSpecError(
                "ILLEGAL_EDITION_TRANSITION",
                f"Cannot transition {edition_id} from {snapshot.status} to {target_status}",
                detail={"current_status": snapshot.status, "target_status": target_status},
            )
        if target_status == "ACTIVE":
            self.validate_before_activation(snapshot)
        updated = self.vault.compare_and_swap_edition(
            edition_id=edition_id,
            expected_lock_version=expected_lock_version,
            new_status=target_status,
            notes=reason,
        )
        return snapshot.status, updated

    def invalidate_outdated_cache(self, active_edition_id: str) -> int:
        """Remove cached rewrites tied to superseded editions."""
        return self.vault.execute_write(
            "DELETE FROM rewrite_cache WHERE edition_id != ?",
            (active_edition_id,),
        )

    def list_editions(self, namespace: str = "valve_pressure_core") -> list[dict[str, object]]:
        """Return ordered edition metadata rows from SQLite WAL."""
        return self.vault.fetch_all(
            "SELECT edition_id, namespace, version_num, lock_version, status, "
            "effective_from, effective_to, dict_digest, notes, updated_at "
            "FROM dict_editions WHERE namespace = ? ORDER BY version_num ASC, edition_id ASC",
            (namespace,),
        )

    def build_receipt_timestamp(self) -> str:
        """Return canonical UTC timestamp for promotion receipt."""
        return utc_now_iso()
