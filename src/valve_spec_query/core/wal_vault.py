"""SQLite WAL persistence using sqlite3.Row dict-factory and policy digesting."""

from __future__ import annotations

import hashlib
import json
import sqlite3
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any


class ValveSpecError(Exception):
    """Domain error carrying an explicit machine-readable reason code."""

    def __init__(self, code: str, message: str, detail: dict[str, Any] | None = None) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.detail = detail or {}


def dict_row_factory(cursor: sqlite3.Cursor, row: tuple[Any, ...]) -> dict[str, Any]:
    """Build dict rows backed by sqlite3.Row column descriptors."""
    columns = [col[0] for col in cursor.description]
    # Leverage sqlite3.Row semantics for explicit column mapping
    return {col: row[idx] for idx, col in enumerate(columns)}


def canonical_sha256(payload: Any) -> str:
    """Compute a deterministic SHA-256 hex digest over JSON-serializable objects."""
    encoded = json.dumps(payload, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()


def utc_now_iso() -> str:
    """Return an ISO-8601 UTC timestamp string with trailing Z."""
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def parse_utc_iso(value: str) -> datetime:
    """Parse an ISO-8601 timestamp string into a timezone-aware UTC datetime."""
    cleaned = value.strip()
    if cleaned.endswith("Z"):
        cleaned = cleaned[:-1] + "+00:00"
    dt = datetime.fromisoformat(cleaned)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


@dataclass(frozen=True)
class ValvePolicy:
    """Runtime policy parameters governing rewriting, calibration, and safety gates."""

    code_version: str = "valve_spec_query-0.1.0"
    beam_width: int = 6
    max_rewrite_depth: int = 4
    length_penalty_alpha: float = 0.65
    ngram_block_size: int = 2
    calibration_temperature: float = 1.35
    ood_energy_threshold: float = -2.2
    min_confidence_threshold: float = 0.42
    safety_margin_min_ratio: float = 1.0
    default_operating_temp_c: float = 120.0
    default_operating_pressure_mpa: float = 1.6
    allow_cross_standard_downgrade: bool = False
    standard_priority: tuple[str, ...] = ("GB/T", "HG/T", "ASME", "API", "DIN")

    def digest(self) -> str:
        """Return SHA-256 digest of the active policy configuration."""
        return canonical_sha256(
            {
                "code_version": self.code_version,
                "beam_width": self.beam_width,
                "max_rewrite_depth": self.max_rewrite_depth,
                "length_penalty_alpha": self.length_penalty_alpha,
                "ngram_block_size": self.ngram_block_size,
                "calibration_temperature": self.calibration_temperature,
                "ood_energy_threshold": self.ood_energy_threshold,
                "min_confidence_threshold": self.min_confidence_threshold,
                "safety_margin_min_ratio": self.safety_margin_min_ratio,
                "default_operating_temp_c": self.default_operating_temp_c,
                "default_operating_pressure_mpa": self.default_operating_pressure_mpa,
                "allow_cross_standard_downgrade": self.allow_cross_standard_downgrade,
                "standard_priority": list(self.standard_priority),
            }
        )


def load_policy(policy_path: str | Path | None = None) -> ValvePolicy:
    """Load ValvePolicy from JSON file or return defaults when unspecified."""
    if policy_path is None:
        return ValvePolicy()
    path = Path(policy_path)
    if not path.is_file():
        return ValvePolicy()
    raw = json.loads(path.read_text(encoding="utf-8"))
    return ValvePolicy(
        code_version=str(raw.get("code_version", "valve_spec_query-0.1.0")),
        beam_width=int(raw.get("beam_width", 6)),
        max_rewrite_depth=int(raw.get("max_rewrite_depth", 4)),
        length_penalty_alpha=float(raw.get("length_penalty_alpha", 0.65)),
        ngram_block_size=int(raw.get("ngram_block_size", 2)),
        calibration_temperature=float(raw.get("calibration_temperature", 1.35)),
        ood_energy_threshold=float(raw.get("ood_energy_threshold", -2.2)),
        min_confidence_threshold=float(raw.get("min_confidence_threshold", 0.42)),
        safety_margin_min_ratio=float(raw.get("safety_margin_min_ratio", 1.0)),
        default_operating_temp_c=float(raw.get("default_operating_temp_c", 120.0)),
        default_operating_pressure_mpa=float(raw.get("default_operating_pressure_mpa", 1.6)),
        allow_cross_standard_downgrade=bool(raw.get("allow_cross_standard_downgrade", False)),
        standard_priority=tuple(raw.get("standard_priority", ["GB/T", "HG/T", "ASME", "API", "DIN"])),
    )


SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS dict_editions (
    edition_id TEXT PRIMARY KEY,
    namespace TEXT NOT NULL,
    version_num INTEGER NOT NULL,
    lock_version INTEGER NOT NULL DEFAULT 1,
    status TEXT NOT NULL,
    effective_from TEXT NOT NULL,
    effective_to TEXT NOT NULL,
    dict_digest TEXT NOT NULL,
    notes TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS pressure_ratings (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    edition_id TEXT NOT NULL,
    standard_code TEXT NOT NULL,
    pressure_class TEXT NOT NULL,
    material_grade TEXT NOT NULL,
    temp_c REAL NOT NULL,
    max_mpa REAL NOT NULL,
    FOREIGN KEY (edition_id) REFERENCES dict_editions(edition_id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS alias_rules (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    edition_id TEXT NOT NULL,
    src_term TEXT NOT NULL,
    dst_term TEXT NOT NULL,
    category TEXT NOT NULL,
    standard_system TEXT NOT NULL,
    weight REAL NOT NULL DEFAULT 1.0,
    FOREIGN KEY (edition_id) REFERENCES dict_editions(edition_id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS rewrite_cache (
    cache_key TEXT PRIMARY KEY,
    edition_id TEXT NOT NULL,
    config_digest TEXT NOT NULL,
    norm_query TEXT NOT NULL,
    payload_json TEXT NOT NULL,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS rewrite_journal (
    journal_id TEXT PRIMARY KEY,
    raw_query TEXT NOT NULL,
    norm_query TEXT NOT NULL,
    edition_id TEXT NOT NULL,
    config_digest TEXT NOT NULL,
    operating_temp_c REAL NOT NULL,
    operating_pressure_mpa REAL NOT NULL,
    tree_hash TEXT NOT NULL,
    tree_json TEXT NOT NULL,
    blocked_count INTEGER NOT NULL,
    rejected_count INTEGER NOT NULL DEFAULT 0,
    source_standard_system TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS overpressure_blocks (
    block_id TEXT PRIMARY KEY,
    journal_id TEXT NOT NULL,
    edition_id TEXT NOT NULL,
    candidate_spec TEXT NOT NULL,
    reason_code TEXT NOT NULL,
    operating_mpa REAL NOT NULL,
    allowable_mpa REAL NOT NULL,
    margin_ratio REAL NOT NULL,
    standard_system TEXT NOT NULL DEFAULT '',
    source_standard_system TEXT NOT NULL DEFAULT '',
    derating_ratio REAL,
    created_at TEXT NOT NULL,
    FOREIGN KEY (journal_id) REFERENCES rewrite_journal(journal_id) ON DELETE CASCADE
);
"""

# Columns added after initial release; migrate existing vaults on open so replay and
# interception keep the same standard-system attribution instead of losing records.
_MIGRATABLE_COLUMNS: tuple[tuple[str, str, str], ...] = (
    ("rewrite_journal", "rejected_count", "INTEGER NOT NULL DEFAULT 0"),
    ("rewrite_journal", "source_standard_system", "TEXT NOT NULL DEFAULT ''"),
    ("overpressure_blocks", "standard_system", "TEXT NOT NULL DEFAULT ''"),
    ("overpressure_blocks", "source_standard_system", "TEXT NOT NULL DEFAULT ''"),
    ("overpressure_blocks", "derating_ratio", "REAL"),
)


class WalVault:
    """SQLite WAL vault using sqlite3.Row dict-factory for edition & journal state."""

    def __init__(self, db_path: str | Path) -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init_schema()

    def connect(self) -> sqlite3.Connection:
        """Open a SQLite connection configured with WAL mode and dict row factory."""
        conn = sqlite3.connect(str(self.db_path), timeout=10.0)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA synchronous=NORMAL")
        conn.execute("PRAGMA foreign_keys=ON")
        return conn

    def _init_schema(self) -> None:
        with self.connect() as conn:
            conn.executescript(SCHEMA_SQL)
            self._migrate_schema(conn)

    def _migrate_schema(self, conn: sqlite3.Connection) -> None:
        """Add attribution columns to pre-existing vaults without dropping journal records."""
        for table, column, decl in _MIGRATABLE_COLUMNS:
            existing = {row[1] for row in conn.execute(f"PRAGMA table_info({table})").fetchall()}
            if existing and column not in existing:
                conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} {decl}")
        conn.commit()

    def fetch_all(self, sql: str, params: tuple[Any, ...] = ()) -> list[dict[str, Any]]:
        """Execute a read query and materialize sqlite3.Row entries as plain dicts."""
        with self.connect() as conn:
            cur = conn.execute(sql, params)
            return [dict(row) for row in cur.fetchall()]

    def fetch_one(self, sql: str, params: tuple[Any, ...] = ()) -> dict[str, Any] | None:
        """Execute a read query and return the first row as a dict or None."""
        with self.connect() as conn:
            cur = conn.execute(sql, params)
            row = cur.fetchone()
            return dict(row) if row is not None else None

    def execute_write(self, sql: str, params: tuple[Any, ...] = ()) -> int:
        """Execute a single write statement inside a transaction and return rowcount."""
        with self.connect() as conn:
            cur = conn.execute(sql, params)
            conn.commit()
            return cur.rowcount

    def compare_and_swap_edition(
        self,
        edition_id: str,
        expected_lock_version: int,
        new_status: str,
        notes: str = "",
    ) -> dict[str, Any]:
        """Atomically transition an edition status using optimistic locking."""
        now = utc_now_iso()
        with self.connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute(
                "SELECT * FROM dict_editions WHERE edition_id = ?",
                (edition_id,),
            ).fetchone()
            if row is None:
                conn.rollback()
                raise ValveSpecError("EDITION_NOT_FOUND", f"Edition {edition_id} does not exist")
            current = dict(row)
            if int(current["lock_version"]) != expected_lock_version:
                conn.rollback()
                raise ValveSpecError(
                    "STALE_EDITION_CONFLICT",
                    f"Optimistic lock mismatch for {edition_id}: expected {expected_lock_version}, actual {current['lock_version']}",
                    detail={
                        "edition_id": edition_id,
                        "expected_lock_version": expected_lock_version,
                        "actual_lock_version": int(current["lock_version"]),
                    },
                )
            if new_status == "ACTIVE":
                conn.execute(
                    "UPDATE dict_editions SET status = 'RETIRED', updated_at = ? "
                    "WHERE namespace = ? AND status = 'ACTIVE' AND edition_id != ?",
                    (now, current["namespace"], edition_id),
                )
            cur = conn.execute(
                "UPDATE dict_editions SET status = ?, lock_version = lock_version + 1, "
                "notes = CASE WHEN ? != '' THEN ? ELSE notes END, updated_at = ? "
                "WHERE edition_id = ? AND lock_version = ?",
                (new_status, notes, notes, now, edition_id, expected_lock_version),
            )
            if cur.rowcount != 1:
                conn.rollback()
                raise ValveSpecError("STALE_EDITION_CONFLICT", f"Concurrent update detected on {edition_id}")
            updated = conn.execute(
                "SELECT * FROM dict_editions WHERE edition_id = ?",
                (edition_id,),
            ).fetchone()
            conn.commit()
            return dict(updated)
