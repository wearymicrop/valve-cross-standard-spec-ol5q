"""Unit tests for pressure_dict_hub interpolation and UTC window arbitration."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from valve_spec_query.core.wal_vault import ValveSpecError, WalVault
from valve_spec_query.flange_canon_map.contracts import AliasEdge
from valve_spec_query.pressure_dict_hub.contracts import PressureRatingCurve
from valve_spec_query.pressure_dict_hub.service import PressureDictHubService


class TestPressureDictHub(unittest.TestCase):
    """Verify rating curve interpolation, SHA-256 digests, and half-open UTC overlap checks."""

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.vault = WalVault(Path(self.tmp.name) / "dict.sqlite3")
        self.hub = PressureDictHubService(self.vault)
        self.seed = self.hub.ensure_seed_edition(
            aliases=(AliasEdge('2"', "DN50", "DIAMETER", "GB/T", 1.0),)
        )

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_overlapping_active_windows_flagged(self) -> None:
        """Detect overlapping [effective_from, effective_to) intervals across editions."""
        self.hub.register_edition(
            edition_id="ed-overlap-2",
            namespace="valve_pressure_core",
            version_num=2,
            effective_from="2026-06-01T00:00:00Z",
            effective_to="2027-06-01T00:00:00Z",
            ratings=(PressureRatingCurve("GB/T", "PN16", "MAT_WCB", 20.0, 1.6),),
            aliases=(),
            status="STAGED",
        )
        conflicts = self.hub.check_window_conflicts("valve_pressure_core")
        self.assertEqual(len(conflicts), 1)
        self.assertEqual(conflicts[0].reason_code, "EDITION_WINDOW_OVERLAP")
        self.assertEqual(conflicts[0].overlap_start, "2026-06-01T00:00:00Z")
        self.assertEqual(conflicts[0].overlap_end, "2027-01-01T00:00:00Z")

    def test_adjacent_half_open_windows_have_zero_overlap(self) -> None:
        """Touching boundary 2027-01-01T00:00:00Z on [from, to) must not conflict."""
        self.hub.register_edition(
            edition_id="ed-adjacent-2",
            namespace="valve_pressure_core",
            version_num=2,
            effective_from="2027-01-01T00:00:00Z",
            effective_to="2028-01-01T00:00:00Z",
            ratings=(PressureRatingCurve("GB/T", "PN16", "MAT_WCB", 20.0, 1.6),),
            aliases=(),
            status="STAGED",
        )
        self.assertEqual(self.hub.check_window_conflicts("valve_pressure_core"), [])

    def test_as_of_utc_boundary_membership(self) -> None:
        """Verify half-open [start, end) includes start and excludes end timestamp."""
        active = self.hub.get_active_edition(as_of_utc="2026-01-01T00:00:00Z")
        self.assertEqual(active.edition_id, self.seed.edition_id)
        with self.assertRaises(ValveSpecError) as ctx:
            self.hub.get_active_edition(as_of_utc="2027-01-01T00:00:00Z")
        self.assertEqual(ctx.exception.code, "NO_EFFECTIVE_EDITION_AT_TIME")

    def test_piecewise_linear_temperature_derating(self) -> None:
        """Verify interpolated allowable MPa decreases monotonically with temperature."""
        mpa_20 = self.hub.lookup_allowable_mpa(self.seed.edition_id, "PN16", "MAT_WCB", 20.0)
        mpa_185 = self.hub.lookup_allowable_mpa(self.seed.edition_id, "PN16", "MAT_WCB", 185.0)
        mpa_350 = self.hub.lookup_allowable_mpa(self.seed.edition_id, "PN16", "MAT_WCB", 350.0)
        self.assertIsNotNone(mpa_20)
        self.assertIsNotNone(mpa_185)
        self.assertIsNotNone(mpa_350)
        self.assertGreater(mpa_20, mpa_185)  # type: ignore[arg-type]
        self.assertGreater(mpa_185, mpa_350)  # type: ignore[arg-type]

    def test_rejects_inverted_window_and_duplicate_id(self) -> None:
        """Verify invalid window [t, t) and duplicate edition_id raise explicit errors."""
        with self.assertRaises(ValveSpecError) as ctx_win:
            self.hub.register_edition(
                edition_id="ed-bad-win",
                namespace="valve_pressure_core",
                version_num=3,
                effective_from="2026-05-01T00:00:00Z",
                effective_to="2026-05-01T00:00:00Z",
                ratings=(),
                aliases=(),
            )
        self.assertEqual(ctx_win.exception.code, "INVALID_EFFECTIVE_WINDOW")
        with self.assertRaises(ValveSpecError) as ctx_dup:
            self.hub.register_edition(
                edition_id=self.seed.edition_id,
                namespace="valve_pressure_core",
                version_num=4,
                effective_from="2028-01-01T00:00:00Z",
                effective_to="2029-01-01T00:00:00Z",
                ratings=(),
                aliases=(),
            )
        self.assertEqual(ctx_dup.exception.code, "DUPLICATE_EDITION_ID")

    def test_edition_digest_changes_on_rating_mutation(self) -> None:
        """Verify edition SHA-256 digest changes deterministically when rating values change."""
        ed2 = self.hub.register_edition(
            edition_id="ed-digest-2",
            namespace="valve_pressure_core",
            version_num=2,
            effective_from="2027-01-01T00:00:00Z",
            effective_to="2028-01-01T00:00:00Z",
            ratings=(PressureRatingCurve("GB/T", "PN16", "MAT_WCB", 20.0, 1.55),),
            aliases=(AliasEdge('2"', "DN50", "DIAMETER", "GB/T", 1.0),),
        )
        self.assertNotEqual(self.seed.dict_digest, ed2.dict_digest)

    def test_missing_system_material_triple_returns_none_without_borrowing(self) -> None:
        """An absent (system, class, material) triple must not borrow another system's curve."""
        # ASME Class150 WCB exists; a GB/T PN20 lookup must NOT fall back to it.
        self.assertIsNone(
            self.hub.lookup_allowable_mpa(
                self.seed.edition_id, "PN20", "MAT_WCB", 200.0, standard_code="GB/T"
            )
        )
        # Known ASME pair still resolves.
        self.assertIsNotNone(
            self.hub.lookup_allowable_mpa(
                self.seed.edition_id, "Class150", "MAT_WCB", 200.0, standard_code="ASME"
            )
        )

    def test_missing_alloy_does_not_fall_back_to_wcb(self) -> None:
        """A class/system present only for WCB must not silently serve an unknown alloy."""
        self.assertIsNone(
            self.hub.lookup_allowable_mpa(
                self.seed.edition_id, "PN16", "MAT_WCB_XXX", 120.0, standard_code="GB/T"
            )
        )

    def test_standard_code_inferred_from_pressure_designation(self) -> None:
        """Omitting standard_code infers the system from PN/Class designation."""
        # PN16 resolves under inferred GB/T; Class300 under inferred ASME.
        self.assertIsNotNone(
            self.hub.lookup_allowable_mpa(self.seed.edition_id, "PN16", "MAT_WCB", 120.0)
        )
        self.assertIsNotNone(
            self.hub.lookup_allowable_mpa(self.seed.edition_id, "Class300", "MAT_A105", 200.0)
        )


if __name__ == "__main__":
    unittest.main()
