"""WAL journal writer, overpressure ticket archiver, and edition replay auditor."""

from __future__ import annotations

import json
import uuid

from valve_spec_query.core.wal_vault import ValveSpecError, WalVault, utc_now_iso
from valve_spec_query.valve_beam_rewriter.contracts import RewriteTreeResult

from .contracts import JournalEntry


class RewriteJournalStore:
    """Persists rewrite trees and overpressure block tickets into SQLite WAL."""

    def __init__(self, vault: WalVault) -> None:
        self.vault = vault

    def append_record(
        self,
        result: RewriteTreeResult,
        operating_temp_c: float,
        operating_pressure_mpa: float,
        journal_id: str | None = None,
    ) -> JournalEntry:
        """Atomically record a rewrite tree and its overpressure intercept tickets."""
        jid = journal_id or f"jr-{uuid.uuid4().hex[:12]}"
        created_at = utc_now_iso()
        tree_json = json.dumps(result.to_dict(), ensure_ascii=False)
        with self.vault.connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            conn.execute(
                "INSERT INTO rewrite_journal "
                "(journal_id, raw_query, norm_query, edition_id, config_digest, "
                "operating_temp_c, operating_pressure_mpa, tree_hash, tree_json, blocked_count, "
                "rejected_count, source_standard_system, created_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    jid,
                    result.raw_query,
                    result.normalized_query,
                    result.edition_id,
                    result.config_digest,
                    operating_temp_c,
                    operating_pressure_mpa,
                    result.tree_hash,
                    tree_json,
                    len(result.blocked_tickets),
                    len(result.rejected_branches),
                    result.source_standard_system,
                    created_at,
                ),
            )
            for idx, ticket in enumerate(result.blocked_tickets):
                block_id = f"{jid}-blk-{idx + 1}"
                conn.execute(
                    "INSERT INTO overpressure_blocks "
                    "(block_id, journal_id, edition_id, candidate_spec, reason_code, "
                    "operating_mpa, allowable_mpa, margin_ratio, standard_system, "
                    "source_standard_system, derating_ratio, created_at) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (
                        block_id,
                        jid,
                        result.edition_id,
                        ticket.candidate_spec,
                        ticket.reason_code,
                        ticket.operating_pressure_mpa,
                        ticket.allowable_mpa,
                        ticket.margin_ratio,
                        ticket.standard_system,
                        ticket.source_standard_system,
                        ticket.derating_ratio,
                        created_at,
                    ),
                )
            conn.commit()
        return JournalEntry(
            journal_id=jid,
            raw_query=result.raw_query,
            norm_query=result.normalized_query,
            edition_id=result.edition_id,
            config_digest=result.config_digest,
            operating_temp_c=operating_temp_c,
            operating_pressure_mpa=operating_pressure_mpa,
            tree_hash=result.tree_hash,
            blocked_count=len(result.blocked_tickets),
            rejected_count=len(result.rejected_branches),
            source_standard_system=result.source_standard_system,
            created_at=created_at,
        )

    def fetch_entry(self, journal_id: str) -> tuple[JournalEntry, dict[str, object]]:
        """Load JournalEntry and stored tree JSON payload by journal_id."""
        row = self.vault.fetch_one(
            "SELECT * FROM rewrite_journal WHERE journal_id = ?",
            (journal_id,),
        )
        if row is None:
            raise ValveSpecError("JOURNAL_NOT_FOUND", f"Journal entry {journal_id} not found")
        entry = JournalEntry(
            journal_id=str(row["journal_id"]),
            raw_query=str(row["raw_query"]),
            norm_query=str(row["norm_query"]),
            edition_id=str(row["edition_id"]),
            config_digest=str(row["config_digest"]),
            operating_temp_c=float(row["operating_temp_c"]),
            operating_pressure_mpa=float(row["operating_pressure_mpa"]),
            tree_hash=str(row["tree_hash"]),
            blocked_count=int(row["blocked_count"]),
            rejected_count=int(row.get("rejected_count", 0)),
            source_standard_system=str(row.get("source_standard_system", "")),
            created_at=str(row["created_at"]),
        )
        return entry, json.loads(str(row["tree_json"]))

    def list_recent(self, limit: int = 20) -> list[JournalEntry]:
        """List recent journal records ordered newest-first."""
        rows = self.vault.fetch_all(
            "SELECT journal_id, raw_query, norm_query, edition_id, config_digest, "
            "operating_temp_c, operating_pressure_mpa, tree_hash, blocked_count, "
            "rejected_count, source_standard_system, created_at "
            "FROM rewrite_journal ORDER BY rowid DESC LIMIT ?",
            (max(1, limit),),
        )
        return [
            JournalEntry(
                journal_id=str(r["journal_id"]),
                raw_query=str(r["raw_query"]),
                norm_query=str(r["norm_query"]),
                edition_id=str(r["edition_id"]),
                config_digest=str(r["config_digest"]),
                operating_temp_c=float(r["operating_temp_c"]),
                operating_pressure_mpa=float(r["operating_pressure_mpa"]),
                tree_hash=str(r["tree_hash"]),
                blocked_count=int(r["blocked_count"]),
                rejected_count=int(r.get("rejected_count", 0)),
                source_standard_system=str(r.get("source_standard_system", "")),
                created_at=str(r["created_at"]),
            )
            for r in rows
        ]

    def list_blocks(self, journal_id: str | None = None) -> list[dict[str, object]]:
        """Query archived overpressure block tickets across all entries or one journal_id."""
        if journal_id is not None:
            return self.vault.fetch_all(
                "SELECT * FROM overpressure_blocks WHERE journal_id = ? ORDER BY block_id",
                (journal_id,),
            )
        return self.vault.fetch_all(
            "SELECT * FROM overpressure_blocks ORDER BY rowid DESC LIMIT 50",
        )
