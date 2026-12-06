"""Unit tests for spec_rewrite_journal WAL persistence and deterministic replay."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from valve_spec_query.core.wal_vault import ValvePolicy, ValveSpecError, WalVault
from valve_spec_query.dict_edition_gate.service import DictEditionGateService
from valve_spec_query.dn_pn_lexer.service import DnPnLexerService
from valve_spec_query.flange_canon_map.contracts import AliasEdge
from valve_spec_query.flange_canon_map.service import FlangeCanonService
from valve_spec_query.overpressure_blocker.service import OverpressureBlockerService
from valve_spec_query.pressure_dict_hub.contracts import PressureRatingCurve
from valve_spec_query.pressure_dict_hub.service import PressureDictHubService
from valve_spec_query.spec_rewrite_journal.service import SpecRewriteJournalService
from valve_spec_query.valve_beam_rewriter.service import ValveBeamRewriterService


class TestSpecRewriteJournal(unittest.TestCase):
    """Verify WAL rewrite journaling, block ticket archival, and cross-edition replay."""

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.vault = WalVault(Path(self.tmp.name) / "journal.sqlite3")
        self.lexer = DnPnLexerService()
        self.canon = FlangeCanonService()
        self.hub = PressureDictHubService(self.vault)
        self.hub.ensure_seed_edition(
            aliases=(AliasEdge("Class150", "PN20", "PRESSURE", "ASME", 0.96),)
        )
        self.policy = ValvePolicy()
        self.blocker = OverpressureBlockerService(self.hub, self.policy)
        self.rewriter = ValveBeamRewriterService(self.vault, self.canon, self.hub, self.blocker, self.policy)
        self.gate = DictEditionGateService(self.vault, self.hub, self.canon)
        self.journal = SpecRewriteJournalService(self.vault, self.lexer, self.rewriter)

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_record_and_exact_replay_against_original_edition(self) -> None:
        """Verify recorded rewrite tree replays deterministically with EXACT_REPLAY_MATCH."""
        lexed = self.lexer.parse_query("DN50 闸阀 Class150 WCB")
        tree = self.rewriter.rewrite(lexed, operating_temp_c=180.0, operating_pressure_mpa=1.3)
        entry = self.journal.record(tree, operating_temp_c=180.0, operating_pressure_mpa=1.3, journal_id="jr-exact-1")
        audit = self.journal.replay(entry.journal_id)
        self.assertTrue(audit.hash_match)
        self.assertEqual(audit.drift_summary, "EXACT_REPLAY_MATCH")

    def test_replay_against_newer_stricter_edition_detects_drift(self) -> None:
        """Verify replaying a v1 entry under stricter v2 edition surfaces drift and new blocks."""
        lexed = self.lexer.parse_query("DN50 闸阀 Class150 WCB")
        tree = self.rewriter.rewrite(lexed, operating_temp_c=200.0, operating_pressure_mpa=1.35)
        entry = self.journal.record(tree, operating_temp_c=200.0, operating_pressure_mpa=1.35, journal_id="jr-drift-1")

        v2 = self.gate.stage_edition(
            edition_id="ed-v2-strict",
            version_num=2,
            effective_from="2027-01-01T00:00:00Z",
            effective_to="2028-01-01T00:00:00Z",
            ratings=(PressureRatingCurve("ASME", "Class150", "MAT_WCB", 200.0, 1.20),),
            aliases=(AliasEdge("Class150", "PN20", "PRESSURE", "ASME", 0.96),),
        )
        self.gate.promote_active(v2.edition_id, v2.lock_version, "stricter derating")
        audit = self.journal.replay(entry.journal_id, target_edition_id=v2.edition_id)
        self.assertFalse(audit.hash_match)
        self.assertIn("EDITION_DRIFT", audit.drift_summary)
        self.assertGreater(audit.replayed_blocked_count, audit.recorded_blocked_count)

    def test_overpressure_blocks_persisted_in_wal_table(self) -> None:
        """Verify overpressure block tickets are written to overpressure_blocks and queryable."""
        lexed = self.lexer.parse_query("DN50 闸阀 PN16 WCB")
        tree = self.rewriter.rewrite(lexed, operating_temp_c=350.0, operating_pressure_mpa=2.5)
        entry = self.journal.record(tree, operating_temp_c=350.0, operating_pressure_mpa=2.5, journal_id="jr-blk-1")
        self.assertGreaterEqual(entry.blocked_count, 1)
        blocks = self.journal.list_overpressure_blocks(entry.journal_id)
        self.assertEqual(len(blocks), entry.blocked_count)
        self.assertEqual(blocks[0]["reason_code"], "OVERPRESSURE_BLOCK")

    def test_recent_entries_ordered_newest_first(self) -> None:
        """Verify recent_entries returns newest appended entries first."""
        lexed = self.lexer.parse_query("DN50 闸阀 PN40 WCB")
        t1 = self.rewriter.rewrite(lexed, operating_temp_c=100.0, operating_pressure_mpa=1.0)
        t2 = self.rewriter.rewrite(lexed, operating_temp_c=110.0, operating_pressure_mpa=1.0)
        self.journal.record(t1, 100.0, 1.0, journal_id="jr-ord-1")
        self.journal.record(t2, 110.0, 1.0, journal_id="jr-ord-2")
        recent = self.journal.recent_entries(limit=5)
        self.assertEqual([e.journal_id for e in recent[:2]], ["jr-ord-2", "jr-ord-1"])

    def test_missing_journal_id_raises_error(self) -> None:
        """Verify replaying an unknown journal_id raises JOURNAL_NOT_FOUND."""
        with self.assertRaises(ValveSpecError) as ctx:
            self.journal.replay("jr-does-not-exist")
        self.assertEqual(ctx.exception.code, "JOURNAL_NOT_FOUND")

    def test_list_overpressure_blocks_all_entries(self) -> None:
        """Verify listing blocks without journal_id filter returns recent block records."""
        lexed = self.lexer.parse_query("DN80 闸阀 PN16 WCB")
        tree = self.rewriter.rewrite(lexed, operating_temp_c=350.0, operating_pressure_mpa=2.4)
        self.journal.record(tree, 350.0, 2.4, journal_id="jr-blk-all")
        all_blocks = self.journal.list_overpressure_blocks()
        self.assertTrue(any(b["journal_id"] == "jr-blk-all" for b in all_blocks))

    def test_journal_persists_standard_system_attribution_and_rejections(self) -> None:
        """Rewrite, block, and replay share standard-system attribution without losing records."""
        lexed = self.lexer.parse_query("DN50 闸阀 Class150 WCB")
        tree = self.rewriter.rewrite(lexed, operating_temp_c=250.0, operating_pressure_mpa=1.15)
        self.assertEqual(tree.source_standard_system, "ASME")
        entry = self.journal.record(tree, operating_temp_c=250.0, operating_pressure_mpa=1.15, journal_id="jr-attr")
        self.assertEqual(entry.source_standard_system, "ASME")
        self.assertEqual(entry.rejected_count, 0)

        # Overpressure ticket carries the owning system and its source.
        lexed_op = self.lexer.parse_query("DN50 闸阀 PN16 WCB")
        tree_op = self.rewriter.rewrite(lexed_op, operating_temp_c=350.0, operating_pressure_mpa=2.5)
        entry_op = self.journal.record(tree_op, 350.0, 2.5, journal_id="jr-attr-op")
        blocks = self.journal.list_overpressure_blocks("jr-attr-op")
        self.assertEqual(len(blocks), entry_op.blocked_count)
        self.assertEqual(blocks[0]["standard_system"], "GB/T")
        self.assertEqual(blocks[0]["source_standard_system"], "GB/T")

        audit = self.journal.replay("jr-attr")
        self.assertEqual(audit.recorded_source_standard_system, "ASME")
        self.assertEqual(audit.replayed_source_standard_system, "ASME")


if __name__ == "__main__":
    unittest.main()
