"""Command-line interface for valve_spec_query rewriting, edition gating, and replay."""

from __future__ import annotations

import argparse
import json
import os
import tempfile
from pathlib import Path
from typing import Any

from valve_spec_query.core.wal_vault import ValvePolicy, ValveSpecError, WalVault, load_policy
from valve_spec_query.dict_edition_gate.service import DictEditionGateService
from valve_spec_query.dn_pn_lexer.service import DnPnLexerService
from valve_spec_query.flange_canon_map.contracts import AliasEdge
from valve_spec_query.flange_canon_map.service import FlangeCanonService
from valve_spec_query.overpressure_blocker.service import OverpressureBlockerService
from valve_spec_query.pressure_dict_hub.contracts import PressureRatingCurve
from valve_spec_query.pressure_dict_hub.service import PressureDictHubService
from valve_spec_query.spec_rewrite_journal.service import SpecRewriteJournalService
from valve_spec_query.valve_beam_rewriter.service import ValveBeamRewriterService


class ValveSpecRuntime:
    """Wired runtime bundle connecting the seven valve specification subpackages."""

    def __init__(self, db_path: str | Path, policy_path: str | Path | None = None) -> None:
        self.policy: ValvePolicy = load_policy(policy_path)
        self.vault = WalVault(db_path)
        self.lexer = DnPnLexerService()
        self.canon = FlangeCanonService()
        self.dict_hub = PressureDictHubService(self.vault)
        self.dict_hub.ensure_seed_edition(
            aliases=(
                AliasEdge('2"', "DN50", "DIAMETER", "GB/T", 1.0),
                AliasEdge("Class150", "PN20", "PRESSURE", "ASME", 0.96),
                AliasEdge("Class300", "PN50", "PRESSURE", "ASME", 0.96),
                AliasEdge("突面", "FLANGE_RF", "FLANGE", "HG/T", 1.0),
            )
        )
        self.blocker = OverpressureBlockerService(self.dict_hub, self.policy)
        self.rewriter = ValveBeamRewriterService(
            vault=self.vault,
            canon_service=self.canon,
            dict_hub=self.dict_hub,
            blocker=self.blocker,
            policy=self.policy,
        )
        self.gate = DictEditionGateService(self.vault, self.dict_hub, self.canon)
        self.journal = SpecRewriteJournalService(self.vault, self.lexer, self.rewriter)

    def run_rewrite(
        self,
        query: str,
        operating_temp_c: float,
        operating_pressure_mpa: float,
        record_journal: bool = True,
    ) -> dict[str, Any]:
        """Execute lexing, beam rewrite, safety blocking, and optional WAL journaling."""
        lexed = self.lexer.parse_query(query)
        tree = self.rewriter.rewrite(
            lexer_report=lexed,
            operating_temp_c=operating_temp_c,
            operating_pressure_mpa=operating_pressure_mpa,
        )
        entry_dict = None
        if record_journal:
            entry = self.journal.record(
                result=tree,
                operating_temp_c=operating_temp_c,
                operating_pressure_mpa=operating_pressure_mpa,
            )
            entry_dict = entry.to_dict()
        return {
            "lexer": lexed.to_dict(),
            "rewrite_tree": tree.to_dict(),
            "journal_entry": entry_dict,
        }


def run_demo_scenario(runtime: ValveSpecRuntime) -> dict[str, Any]:
    """Execute standard rewrite + edition switch + cache invalidation + replay flow."""
    res_v1 = runtime.run_rewrite('＂ＤＮ５０＂ 闸阀 Class150 突面 WCB', 200.0, 1.25)
    stage = runtime.gate.stage_edition(
        edition_id="ed-gb-asme-2026.2",
        version_num=2,
        effective_from="2027-01-01T00:00:00Z",
        effective_to="2028-01-01T00:00:00Z",
        ratings=(
            PressureRatingCurve("ASME", "Class150", "MAT_WCB", 20.0, 1.90),
            PressureRatingCurve("ASME", "Class150", "MAT_WCB", 200.0, 1.38),
            PressureRatingCurve("ASME", "PN20", "MAT_WCB", 200.0, 1.38),
            PressureRatingCurve("GB/T", "PN16", "MAT_WCB", 200.0, 1.35),
        ),
        aliases=(
            AliasEdge('2"', "DN50", "DIAMETER", "GB/T", 1.0),
            AliasEdge("Class150", "PN20", "PRESSURE", "ASME", 0.96),
            AliasEdge("突面", "FLANGE_RF", "FLANGE", "HG/T", 1.0),
        ),
        notes="Updated Class150 high-temperature derating edition",
    )
    promo = runtime.gate.promote_active(stage.edition_id, stage.lock_version, "Scheduled 2026.2 rollout")
    res_v2 = runtime.run_rewrite('＂ＤＮ５０＂ 闸阀 Class150 突面 WCB', 200.0, 1.45)
    replay = runtime.journal.replay(res_v1["journal_entry"]["journal_id"])
    return {
        "scenario": "demo",
        "v1_rewrite": res_v1["rewrite_tree"],
        "promotion": promo.to_dict(),
        "v2_overpressure_check": res_v2["rewrite_tree"],
        "replay_audit": replay.to_dict(),
    }


def run_degraded_scenario(runtime: ValveSpecRuntime) -> dict[str, Any]:
    """Execute degraded edge-case scenarios: cyclic alias, stale lock, OOD query, overpressure."""
    cycle_diags = runtime.canon.inspect_cycles(
        (
            AliasEdge("PN20", "Class150", "PRESSURE", "ASME", 0.9),
            AliasEdge("Class150", "150LB", "PRESSURE", "ASME", 0.8),
            AliasEdge("150LB", "PN20", "PRESSURE", "ASME", 0.5),
        )
    )
    stale_error: dict[str, Any] = {}
    try:
        runtime.gate.promote_active("ed-gb-asme-2026.1", expected_lock_version=999, reason="stale test")
    except ValveSpecError as exc:
        stale_error = {"code": exc.code, "message": exc.message}

    ood_res = runtime.run_rewrite("UNKNOWN_NOISE_999 $$$", 100.0, 1.0)
    overpressure_res = runtime.run_rewrite("DN50 闸阀 PN16 WCB", 350.0, 2.8)
    return {
        "scenario": "degraded",
        "cycle_detection": [c.to_dict() for c in cycle_diags],
        "stale_optimistic_lock": stale_error,
        "ood_rejection": ood_res["rewrite_tree"],
        "overpressure_block": overpressure_res["rewrite_tree"],
    }


def build_parser() -> argparse.ArgumentParser:
    """Create CLI argument parser with demo, degraded, rewrite, and replay subcommands."""
    parser = argparse.ArgumentParser(prog="valve-spec-query", description="Valve spec rewrite and edition gate CLI")
    parser.add_argument("--db", default=os.environ.get("VALVE_DB_PATH", ""), help="SQLite WAL path")
    parser.add_argument("--policy", default=os.environ.get("VALVE_POLICY_PATH", ""), help="Policy JSON path")
    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("demo", help="Run standard valve rewrite and edition promotion demo")
    sub.add_parser("degraded", help="Run degraded dirty-input and lock-conflict demo")

    rw = sub.add_parser("rewrite", help="Rewrite a valve specification query")
    rw.add_argument("--query", required=True)
    rw.add_argument("--temp-c", type=float, default=120.0)
    rw.add_argument("--pressure-mpa", type=float, default=1.6)

    rp = sub.add_parser("replay", help="Replay a recorded journal entry")
    rp.add_argument("--journal-id", required=True)
    rp.add_argument("--edition-id", default=None)

    return parser


def main(argv: list[str] | None = None) -> int:
    """CLI entrypoint printing structured JSON to stdout."""
    parser = build_parser()
    args = parser.parse_args(argv)
    policy_path = args.policy or None
    if args.db:
        runtime = ValveSpecRuntime(args.db, policy_path=policy_path)
        return _dispatch_cli(args, runtime)
    with tempfile.TemporaryDirectory() as tmpdir:
        runtime = ValveSpecRuntime(Path(tmpdir) / "cli_vault.sqlite3", policy_path=policy_path)
        return _dispatch_cli(args, runtime)


def _dispatch_cli(args: argparse.Namespace, runtime: ValveSpecRuntime) -> int:
    if args.command == "demo":
        out = run_demo_scenario(runtime)
    elif args.command == "degraded":
        out = run_degraded_scenario(runtime)
    elif args.command == "rewrite":
        out = runtime.run_rewrite(args.query, args.temp_c, args.pressure_mpa)
    elif args.command == "replay":
        out = runtime.journal.replay(args.journal_id, target_edition_id=args.edition_id).to_dict()
    else:
        raise SystemExit(2)
    print(json.dumps(out, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
