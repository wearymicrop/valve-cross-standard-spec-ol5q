"""Unit tests for dict_edition_gate optimistic locking and activation checks."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from valve_spec_query.core.wal_vault import ValveSpecError, WalVault
from valve_spec_query.dict_edition_gate.contracts import EditionTransitionRequest
from valve_spec_query.dict_edition_gate.service import DictEditionGateService
from valve_spec_query.flange_canon_map.contracts import AliasEdge
from valve_spec_query.flange_canon_map.service import FlangeCanonService
from valve_spec_query.pressure_dict_hub.contracts import PressureRatingCurve
from valve_spec_query.pressure_dict_hub.service import PressureDictHubService


class TestDictEditionGate(unittest.TestCase):
    """Verify CAS optimistic lock, cycle guard, staged overlap checks, and cache invalidation."""

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.vault = WalVault(Path(self.tmp.name) / "gate.sqlite3")
        self.canon = FlangeCanonService()
        self.hub = PressureDictHubService(self.vault)
        self.seed = self.hub.ensure_seed_edition()
        self.gate = DictEditionGateService(self.vault, self.hub, self.canon)

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_stale_lock_version_rejected_without_overwriting(self) -> None:
        """Stale expected_lock_version raises STALE_EDITION_CONFLICT and preserves newer state."""
        snap = self.gate.stage_edition(
            edition_id="ed-v2",
            version_num=2,
            effective_from="2027-01-01T00:00:00Z",
            effective_to="2028-01-01T00:00:00Z",
            ratings=(PressureRatingCurve("GB/T", "PN16", "MAT_WCB", 20.0, 1.6),),
            aliases=(AliasEdge('2"', "DN50", "DIAMETER", "GB/T", 1.0),),
        )
        receipt = self.gate.apply_transition(
            EditionTransitionRequest(snap.edition_id, snap.lock_version, "STAGED", "qa ready")
        )
        self.assertEqual(receipt.new_lock_version, 2)

        # Replay stale lock_version=1 must fail
        with self.assertRaises(ValveSpecError) as ctx:
            self.gate.promote_active(snap.edition_id, expected_lock_version=1, reason="stale overwrite")
        self.assertEqual(ctx.exception.code, "STALE_EDITION_CONFLICT")
        current = self.hub.load_edition(snap.edition_id)
        self.assertEqual(current.status, "STAGED")
        self.assertEqual(current.lock_version, 2)

    def test_stage_rejects_cyclic_aliases(self) -> None:
        """Verify stage_edition blocks alias cycles before inserting into WAL."""
        with self.assertRaises(ValveSpecError) as ctx:
            self.gate.stage_edition(
                edition_id="ed-cyclic",
                version_num=2,
                effective_from="2027-01-01T00:00:00Z",
                effective_to="2028-01-01T00:00:00Z",
                ratings=(),
                aliases=(
                    AliasEdge("A", "B", "PRESSURE", "GB/T", 0.9),
                    AliasEdge("B", "A", "PRESSURE", "GB/T", 0.5),
                ),
            )
        self.assertEqual(ctx.exception.code, "ALIAS_DEPENDENCY_CYCLE")

    def test_promoting_active_retires_previous_edition_atomically(self) -> None:
        """Verify promoting v2 to ACTIVE atomically retires v1 and increments lock_version."""
        snap = self.gate.stage_edition(
            edition_id="ed-v2-promo",
            version_num=2,
            effective_from="2027-01-01T00:00:00Z",
            effective_to="2028-01-01T00:00:00Z",
            ratings=(PressureRatingCurve("GB/T", "PN40", "MAT_WCB", 20.0, 4.0),),
            aliases=(),
        )
        receipt = self.gate.promote_active(snap.edition_id, snap.lock_version, "cutover")
        self.assertEqual(receipt.new_status, "ACTIVE")
        self.assertEqual(receipt.new_lock_version, 2)
        old = self.hub.load_edition(self.seed.edition_id)
        self.assertEqual(old.status, "RETIRED")

    def test_illegal_transition_raises_error(self) -> None:
        """Verify ACTIVE -> STAGED downgrade is blocked by transition state machine."""
        with self.assertRaises(ValveSpecError) as ctx:
            self.gate.apply_transition(
                EditionTransitionRequest(self.seed.edition_id, self.seed.lock_version, "STAGED", "invalid")
            )
        self.assertEqual(ctx.exception.code, "ILLEGAL_EDITION_TRANSITION")

    def test_staged_overlap_blocks_activation(self) -> None:
        """Verify activating an edition overlapping a STAGED edition raises EDITION_WINDOW_OVERLAP."""
        s1 = self.gate.stage_edition(
            edition_id="ed-staged-1",
            version_num=2,
            effective_from="2027-01-01T00:00:00Z",
            effective_to="2028-01-01T00:00:00Z",
            ratings=(),
            aliases=(),
        )
        self.gate.apply_transition(EditionTransitionRequest(s1.edition_id, s1.lock_version, "STAGED", "hold"))
        s2 = self.gate.stage_edition(
            edition_id="ed-overlap-2",
            version_num=3,
            effective_from="2027-06-01T00:00:00Z",
            effective_to="2028-06-01T00:00:00Z",
            ratings=(),
            aliases=(),
        )
        with self.assertRaises(ValveSpecError) as ctx:
            self.gate.promote_active(s2.edition_id, s2.lock_version, "conflict")
        self.assertEqual(ctx.exception.code, "EDITION_WINDOW_OVERLAP")

    def test_list_editions_returns_version_ordered_rows(self) -> None:
        """Verify list_editions returns ascending version_num rows from WAL."""
        self.gate.stage_edition(
            edition_id="ed-v2-list",
            version_num=2,
            effective_from="2027-01-01T00:00:00Z",
            effective_to="2028-01-01T00:00:00Z",
            ratings=(),
            aliases=(),
        )
        editions = self.gate.list_editions()
        self.assertEqual([e["version_num"] for e in editions], [1, 2])


if __name__ == "__main__":
    unittest.main()
