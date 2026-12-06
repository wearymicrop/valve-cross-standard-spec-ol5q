"""Service facade for WAL journaling and deterministic edition replay auditing."""

from __future__ import annotations

from valve_spec_query.core.wal_vault import WalVault
from valve_spec_query.dn_pn_lexer.service import DnPnLexerService
from valve_spec_query.valve_beam_rewriter.contracts import RewriteTreeResult
from valve_spec_query.valve_beam_rewriter.service import ValveBeamRewriterService

from .contracts import JournalEntry, ReplayAuditResult
from .replay_auditor import RewriteJournalStore


class SpecRewriteJournalService:
    """Service recording rewrite outcomes and auditing deterministic edition replay."""

    def __init__(
        self,
        vault: WalVault,
        lexer: DnPnLexerService,
        rewriter: ValveBeamRewriterService,
    ) -> None:
        self._store = RewriteJournalStore(vault)
        self._lexer = lexer
        self._rewriter = rewriter

    def record(
        self,
        result: RewriteTreeResult,
        operating_temp_c: float,
        operating_pressure_mpa: float,
        journal_id: str | None = None,
    ) -> JournalEntry:
        """Persist a rewrite tree and its overpressure intercept tickets to WAL."""
        return self._store.append_record(
            result=result,
            operating_temp_c=operating_temp_c,
            operating_pressure_mpa=operating_pressure_mpa,
            journal_id=journal_id,
        )

    def replay(self, journal_id: str, target_edition_id: str | None = None) -> ReplayAuditResult:
        """Replay a stored query against its original or target dictionary edition."""
        entry, _ = self._store.fetch_entry(journal_id)
        replay_edition = target_edition_id or entry.edition_id
        lexed = self._lexer.parse_query(entry.raw_query)
        replayed = self._rewriter.rewrite(
            lexer_report=lexed,
            operating_temp_c=entry.operating_temp_c,
            operating_pressure_mpa=entry.operating_pressure_mpa,
            edition_id=replay_edition,
            use_cache=False,
        )
        matched = replayed.tree_hash == entry.tree_hash
        if matched:
            summary = "EXACT_REPLAY_MATCH"
        elif replay_edition != entry.edition_id:
            summary = f"EDITION_DRIFT_{entry.edition_id}_TO_{replay_edition}"
        else:
            summary = "CONFIG_OR_POLICY_DRIFT"
        return ReplayAuditResult(
            journal_id=entry.journal_id,
            recorded_edition_id=entry.edition_id,
            replay_edition_id=replay_edition,
            recorded_tree_hash=entry.tree_hash,
            replayed_tree_hash=replayed.tree_hash,
            hash_match=matched,
            recorded_blocked_count=entry.blocked_count,
            replayed_blocked_count=len(replayed.blocked_tickets),
            recorded_rejected_count=entry.rejected_count,
            replayed_rejected_count=len(replayed.rejected_branches),
            recorded_source_standard_system=entry.source_standard_system,
            replayed_source_standard_system=replayed.source_standard_system,
            drift_summary=summary,
        )

    def recent_entries(self, limit: int = 20) -> list[JournalEntry]:
        """List recent journal records."""
        return self._store.list_recent(limit=limit)

    def list_overpressure_blocks(self, journal_id: str | None = None) -> list[dict[str, object]]:
        """List persisted overpressure intercept records."""
        return self._store.list_blocks(journal_id=journal_id)
