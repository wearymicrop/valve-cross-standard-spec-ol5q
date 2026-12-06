"""Unit tests for valve_beam_rewriter beam constraints and SHA-256 cache invalidation."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from valve_spec_query.core.wal_vault import ValvePolicy, WalVault
from valve_spec_query.dn_pn_lexer.service import DnPnLexerService
from valve_spec_query.flange_canon_map.contracts import AliasEdge
from valve_spec_query.flange_canon_map.service import FlangeCanonService
from valve_spec_query.overpressure_blocker.service import OverpressureBlockerService
from valve_spec_query.pressure_dict_hub.contracts import PressureRatingCurve
from valve_spec_query.pressure_dict_hub.service import PressureDictHubService
from valve_spec_query.valve_beam_rewriter.beam_decoder import (
    SlotCandidate,
    decode_spec_beam,
    is_valid_slot_transition,
    violates_ngram_block,
    wu_length_penalty,
)
from valve_spec_query.valve_beam_rewriter.service import ValveBeamRewriterService


class TestValveBeamRewriter(unittest.TestCase):
    """Verify beam length penalty, n-gram/slot guard, and SHA-256 config cache invalidation."""

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.vault = WalVault(Path(self.tmp.name) / "beam.sqlite3")
        self.lexer = DnPnLexerService()
        self.canon = FlangeCanonService()
        self.hub = PressureDictHubService(self.vault)
        self.hub.ensure_seed_edition(
            aliases=(
                AliasEdge('2"', "DN50", "DIAMETER", "GB/T", 1.0),
                AliasEdge("Class150", "PN20", "PRESSURE", "ASME", 0.96),
            )
        )
        self.policy = ValvePolicy(beam_width=6, length_penalty_alpha=0.65, ngram_block_size=2)
        self.blocker = OverpressureBlockerService(self.hub, self.policy)
        self.rewriter = ValveBeamRewriterService(self.vault, self.canon, self.hub, self.blocker, self.policy)

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_beam_blocks_ngram_repetition_and_illegal_slot_transitions(self) -> None:
        """Enforce legal slot grammar, non-empty branches, and n-gram repetition blocking."""
        self.assertFalse(is_valid_slot_transition("BOS", "FLANGE"))
        self.assertTrue(is_valid_slot_transition("DIAMETER", "PRESSURE"))
        self.assertTrue(violates_ngram_block(["DN50", "PN16", "DN50"], "PN16", ngram_size=2))
        self.assertGreater(wu_length_penalty(4, 0.65), wu_length_penalty(1, 0.65))

        layers = [
            [SlotCandidate("DIAMETER", "DN50", -0.05)],
            [SlotCandidate("PRESSURE", "PN20", -0.10), SlotCandidate("PRESSURE", "DN50", -0.02)],
            [SlotCandidate("BODY", "GATE_VALVE", -0.08)],
        ]
        decoded = decode_spec_beam(layers, beam_width=4, alpha=0.65, ngram_block_size=2, min_nonempty_tokens=2)
        self.assertTrue(decoded)
        for tokens, slots, _raw, _norm in decoded:
            self.assertGreaterEqual(len(tokens), 2)
            self.assertEqual(len(set(slots)), len(slots))

    def test_cache_invalidated_when_policy_or_edition_changes(self) -> None:
        """Changing upstream policy or active dictionary digest rejects stale cache."""
        lexed = self.lexer.parse_query('2" 闸阀 Class150 WCB')
        first = self.rewriter.rewrite(lexed, operating_temp_c=120.0, operating_pressure_mpa=1.2)
        self.assertFalse(first.cache_hit)
        second = self.rewriter.rewrite(lexed, operating_temp_c=120.0, operating_pressure_mpa=1.2)
        self.assertTrue(second.cache_hit)
        self.assertEqual(first.cache_key, second.cache_key)

        # Mutate upstream policy parameter -> config_digest & cache_key must invalidate
        updated_policy = ValvePolicy(beam_width=4, length_penalty_alpha=0.80)
        rewriter_v2 = ValveBeamRewriterService(
            self.vault, self.canon, self.hub, OverpressureBlockerService(self.hub, updated_policy), updated_policy
        )
        third = rewriter_v2.rewrite(lexed, operating_temp_c=120.0, operating_pressure_mpa=1.2)
        self.assertFalse(third.cache_hit)
        self.assertNotEqual(first.config_digest, third.config_digest)

    def test_edition_change_invalidates_cache_automatically(self) -> None:
        """Promoting a new dictionary edition produces a fresh config_digest and cache miss."""
        lexed = self.lexer.parse_query("DN50 闸阀 Class150 WCB")
        r1 = self.rewriter.rewrite(lexed, operating_temp_c=200.0, operating_pressure_mpa=1.35)
        self.assertFalse(r1.cache_hit)

        self.hub.register_edition(
            edition_id="ed-new-2026.2",
            namespace="valve_pressure_core",
            version_num=2,
            effective_from="2027-01-01T00:00:00Z",
            effective_to="2028-01-01T00:00:00Z",
            ratings=(PressureRatingCurve("ASME", "Class150", "MAT_WCB", 200.0, 1.25),),
            aliases=(AliasEdge("Class150", "PN20", "PRESSURE", "ASME", 0.96),),
            status="DRAFT",
        )
        self.vault.compare_and_swap_edition("ed-new-2026.2", 1, "ACTIVE", "switch")
        r2 = self.rewriter.rewrite(lexed, operating_temp_c=200.0, operating_pressure_mpa=1.35)
        self.assertFalse(r2.cache_hit)
        self.assertNotEqual(r1.dict_digest, r2.dict_digest)
        self.assertGreaterEqual(len(r2.blocked_tickets), 1)

    def test_overpressure_branches_move_to_blocked_tickets(self) -> None:
        """Verify unsafe rewrite branches are pruned into blocked_tickets instead of allowed branches."""
        lexed = self.lexer.parse_query("DN50 闸阀 PN16 WCB")
        res = self.rewriter.rewrite(lexed, operating_temp_c=350.0, operating_pressure_mpa=2.5)
        self.assertEqual(len(res.branches), 0)
        self.assertGreaterEqual(len(res.blocked_tickets), 1)
        self.assertEqual(res.blocked_tickets[0].reason_code, "OVERPRESSURE_BLOCK")

    def test_ood_query_short_circuits_with_ood_rejected(self) -> None:
        """Verify unstructured gibberish query sets ood_rejected=True and returns zero branches."""
        lexed = self.lexer.parse_query("FOO_BAR_NOISE ###")
        res = self.rewriter.rewrite(lexed, operating_temp_c=100.0, operating_pressure_mpa=1.0)
        self.assertTrue(res.ood_rejected)
        self.assertEqual(len(res.branches), 0)

    def test_purge_stale_cache_removes_old_config_entries(self) -> None:
        """Verify purge_stale_cache clears outdated digest rows from rewrite_cache."""
        lexed = self.lexer.parse_query("DN50 闸阀 PN40 WCB")
        res = self.rewriter.rewrite(lexed, operating_temp_c=120.0, operating_pressure_mpa=1.5)
        deleted = self.rewriter.purge_stale_cache("different-digest-hex")
        self.assertGreaterEqual(deleted, 1)
        recomputed = self.rewriter.rewrite(lexed, operating_temp_c=120.0, operating_pressure_mpa=1.5)
        self.assertFalse(recomputed.cache_hit)
        self.assertEqual(recomputed.tree_hash, res.tree_hash)

    def test_cross_standard_downgrade_blocked_by_default_with_reason(self) -> None:
        """A safe cross-standard substitute is intercepted (not silently dropped) when policy forbids it."""
        # Alias PN16 -> Class150 (ASME) produces a cross-standard candidate. Using the seed
        # PN16 curve in a separate WB, the source PN16 curve is GB/T, candidate ASME Class150.
        self.hub.register_edition(
            edition_id="ed-xstd",
            namespace="valve_pressure_core",
            version_num=2,
            effective_from="2027-01-01T00:00:00Z",
            effective_to="2028-01-01T00:00:00Z",
            ratings=(
                PressureRatingCurve("GB/T", "PN16", "MAT_WCB", 350.0, 1.05),
                PressureRatingCurve("ASME", "Class150", "MAT_WCB", 350.0, 0.84),
            ),
            aliases=(AliasEdge("PN16", "Class150", "PRESSURE", "ASME", 0.9),),
            status="DRAFT",
        )
        self.vault.compare_and_swap_edition("ed-xstd", 1, "ACTIVE", "switch")
        lexed = self.lexer.parse_query("DN50 闸阀 PN16 WCB")
        res = self.rewriter.rewrite(lexed, operating_temp_c=350.0, operating_pressure_mpa=0.8)
        # PN16 branch (GB/T) allowed and attributed.
        gb = [b for b in res.branches if b.pressure_class == "PN16"]
        self.assertEqual(len(gb), 1)
        self.assertEqual(gb[0].standard_system, "GB/T")
        self.assertEqual(gb[0].source_standard_system, "GB/T")
        self.assertFalse(gb[0].cross_standard_downgrade)
        # Class150 (ASME) branch is safe for 0.8 MPa but intercepted with explicit reason.
        rejected = [r for r in res.rejected_branches if r.reason_code == "CROSS_STANDARD_DOWNGRADE_BLOCKED"]
        self.assertEqual(len(rejected), 1)
        self.assertEqual(rejected[0].standard_system, "ASME")
        self.assertEqual(rejected[0].source_standard_system, "GB/T")
        self.assertEqual(len([b for b in res.branches if b.pressure_class == "Class150"]), 0)

    def test_cross_standard_downgrade_allowed_marks_source_and_derating(self) -> None:
        """When policy permits it, a cross-standard branch is retained but flagged as derated."""
        self.hub.register_edition(
            edition_id="ed-xstd-allow",
            namespace="valve_pressure_core",
            version_num=2,
            effective_from="2027-01-01T00:00:00Z",
            effective_to="2028-01-01T00:00:00Z",
            ratings=(
                PressureRatingCurve("GB/T", "PN16", "MAT_WCB", 350.0, 1.05),
                PressureRatingCurve("ASME", "Class150", "MAT_WCB", 350.0, 0.84),
            ),
            aliases=(AliasEdge("PN16", "Class150", "PRESSURE", "ASME", 0.9),),
            status="DRAFT",
        )
        self.vault.compare_and_swap_edition("ed-xstd-allow", 1, "ACTIVE", "switch")
        policy = ValvePolicy(allow_cross_standard_downgrade=True)
        blocker = OverpressureBlockerService(self.hub, policy)
        rewriter = ValveBeamRewriterService(self.vault, self.canon, self.hub, blocker, policy)
        res = rewriter.rewrite(self.lexer.parse_query("DN50 闸阀 PN16 WCB"), 350.0, 0.8)
        downgraded = [b for b in res.branches if b.cross_standard_downgrade]
        self.assertEqual(len(downgraded), 1)
        self.assertEqual(downgraded[0].safety_status, "ALLOWED_DOWNGRADED")
        self.assertEqual(downgraded[0].standard_system, "ASME")
        self.assertEqual(downgraded[0].source_standard_system, "GB/T")
        self.assertIsNotNone(downgraded[0].derating_ratio)
        self.assertLess(downgraded[0].derating_ratio, 1.0)  # type: ignore[operator]

    def test_branch_ordering_uses_standard_priority_before_score(self) -> None:
        """Branches sort by system priority first, then by normalized score within a tier."""
        self.hub.register_edition(
            edition_id="ed-order",
            namespace="valve_pressure_core",
            version_num=2,
            effective_from="2027-01-01T00:00:00Z",
            effective_to="2028-01-01T00:00:00Z",
            ratings=(
                PressureRatingCurve("GB/T", "PN16", "MAT_WCB", 120.0, 1.5),
                PressureRatingCurve("ASME", "Class150", "MAT_WCB", 120.0, 1.68),
            ),
            aliases=(AliasEdge("PN16", "Class150", "PRESSURE", "ASME", 0.9),),
            status="DRAFT",
        )
        self.vault.compare_and_swap_edition("ed-order", 1, "ACTIVE", "switch")
        policy = ValvePolicy(
            allow_cross_standard_downgrade=True,
            standard_priority=("ASME", "GB/T", "HG/T", "API", "DIN"),
        )
        blocker = OverpressureBlockerService(self.hub, policy)
        rewriter = ValveBeamRewriterService(self.vault, self.canon, self.hub, blocker, policy)
        res = rewriter.rewrite(self.lexer.parse_query("DN50 闸阀 PN16 WCB"), 120.0, 1.2)
        systems = [b.standard_system for b in res.branches]
        self.assertEqual(systems, ["ASME", "GB/T"])

    def test_calibration_rejection_is_recorded_not_silently_dropped(self) -> None:
        """Branches failing the calibration gate appear in rejected_branches with attribution."""
        policy = ValvePolicy(min_confidence_threshold=0.99)
        blocker = OverpressureBlockerService(self.hub, policy)
        rewriter = ValveBeamRewriterService(self.vault, self.canon, self.hub, blocker, policy)
        res = rewriter.rewrite(self.lexer.parse_query("DN50 闸阀 PN16 WCB"), 120.0, 0.5)
        self.assertEqual(len(res.branches), 0)
        self.assertGreaterEqual(len(res.rejected_branches), 1)
        self.assertEqual(res.rejected_branches[0].reason_code, "LOW_CONFIDENCE_REJECTED")
        self.assertEqual(res.rejected_branches[0].standard_system, "GB/T")
        self.assertEqual(res.rejected_branches[0].source_standard_system, "GB/T")


if __name__ == "__main__":
    unittest.main()
