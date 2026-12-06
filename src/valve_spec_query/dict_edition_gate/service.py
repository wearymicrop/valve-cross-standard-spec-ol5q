"""Service facade for dictionary edition lifecycle transitions and rollback."""

from __future__ import annotations

from typing import Sequence

from valve_spec_query.core.wal_vault import WalVault
from valve_spec_query.flange_canon_map.contracts import AliasEdge
from valve_spec_query.flange_canon_map.service import FlangeCanonService
from valve_spec_query.pressure_dict_hub.contracts import EditionSnapshot, PressureRatingCurve
from valve_spec_query.pressure_dict_hub.service import PressureDictHubService

from .contracts import EditionPromotionReceipt, EditionTransitionRequest
from .optimistic_gate import OptimisticEditionGate


class DictEditionGateService:
    """Service coordinating optimistic-locked edition creation, promotion, and cache purge."""

    def __init__(
        self,
        vault: WalVault,
        dict_hub: PressureDictHubService,
        canon_service: FlangeCanonService,
    ) -> None:
        self._vault = vault
        self._dict_hub = dict_hub
        self._canon = canon_service
        self._gate = OptimisticEditionGate(vault, dict_hub, canon_service)

    def stage_edition(
        self,
        edition_id: str,
        version_num: int,
        effective_from: str,
        effective_to: str,
        ratings: Sequence[PressureRatingCurve],
        aliases: Sequence[AliasEdge],
        namespace: str = "valve_pressure_core",
        notes: str = "",
    ) -> EditionSnapshot:
        """Register a new DRAFT edition after validating alias DAG acyclicity."""
        if aliases:
            self._canon.assert_acyclic(aliases)
        return self._dict_hub.register_edition(
            edition_id=edition_id,
            namespace=namespace,
            version_num=version_num,
            effective_from=effective_from,
            effective_to=effective_to,
            ratings=ratings,
            aliases=aliases,
            status="DRAFT",
            notes=notes,
        )

    def apply_transition(self, request: EditionTransitionRequest) -> EditionPromotionReceipt:
        """Execute an optimistic-locked transition and invalidate stale cache on activation."""
        prev_status, updated = self._gate.transition(
            edition_id=request.edition_id,
            expected_lock_version=request.expected_lock_version,
            target_status=request.target_status,
            reason=request.reason,
        )
        purged = 0
        if request.target_status == "ACTIVE":
            purged = self._gate.invalidate_outdated_cache(request.edition_id)
        return EditionPromotionReceipt(
            edition_id=str(updated["edition_id"]),
            namespace=str(updated["namespace"]),
            previous_status=prev_status,
            new_status=str(updated["status"]),
            new_lock_version=int(updated["lock_version"]),
            dict_digest=str(updated["dict_digest"]),
            invalidated_cache_rows=purged,
            promoted_at=self._gate.build_receipt_timestamp(),
        )

    def promote_active(self, edition_id: str, expected_lock_version: int, reason: str = "") -> EditionPromotionReceipt:
        """Promote an edition to ACTIVE under optimistic lock protection."""
        req = EditionTransitionRequest(
            edition_id=edition_id,
            expected_lock_version=expected_lock_version,
            target_status="ACTIVE",
            reason=reason,
        )
        return self.apply_transition(req)

    def list_editions(self, namespace: str = "valve_pressure_core") -> list[dict[str, object]]:
        """List all editions in chronological version order."""
        return self._gate.list_editions(namespace)
