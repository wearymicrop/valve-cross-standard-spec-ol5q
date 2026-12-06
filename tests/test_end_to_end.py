"""End-to-end integration tests covering WAL propagation, CLI, and ThreadingHTTPServer."""

from __future__ import annotations

import io
import json
import tempfile
import threading
import unittest
import urllib.request
from contextlib import redirect_stdout
from pathlib import Path

from valve_spec_query.cli import ValveSpecRuntime, main as cli_main
from valve_spec_query.server import create_app, make_http_server


class TestValveSpecEndToEnd(unittest.TestCase):
    """Verify full cross-module WAL propagation, CLI subcommands, and HTTP API lifecycle."""

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.db_path = Path(self.tmp.name) / "e2e.sqlite3"
        self.policy_path = Path(__file__).resolve().parents[1] / "configs" / "valve_policy.json"

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_wal_propagation_from_gate_to_journal_replay(self) -> None:
        """Verify edition promotion propagates through pressure_dict_hub, blocker, rewriter, and journal."""
        rt = ValveSpecRuntime(self.db_path, self.policy_path)
        res1 = rt.run_rewrite('＂ＤＮ５０＂ 闸阀 Class150 突面 WCB', 200.0, 1.35)
        self.assertGreaterEqual(len(res1["rewrite_tree"]["branches"]), 1)
        self.assertEqual(res1["rewrite_tree"]["blocked_tickets"], [])

        stage_snap = rt.gate.stage_edition(
            edition_id="ed-e2e-2",
            version_num=2,
            effective_from="2027-01-01T00:00:00Z",
            effective_to="2028-01-01T00:00:00Z",
            ratings=(),
            aliases=(),
        )
        receipt = rt.gate.promote_active(stage_snap.edition_id, stage_snap.lock_version, "e2e promotion")
        self.assertEqual(receipt.new_status, "ACTIVE")
        res2 = rt.run_rewrite('＂ＤＮ５０＂ 闸阀 Class150 突面 WCB', 200.0, 1.35)
        self.assertFalse(res2["rewrite_tree"]["cache_hit"])
        self.assertGreaterEqual(len(res2["rewrite_tree"]["blocked_tickets"]), 1)

    def test_cli_demo_and_degraded_commands_emit_valid_json(self) -> None:
        """Verify CLI demo and degraded subcommands output structured JSON payloads."""
        buf_demo = io.StringIO()
        with redirect_stdout(buf_demo):
            rc_demo = cli_main(["--db", str(self.db_path), "demo"])
        self.assertEqual(rc_demo, 0)
        demo_data = json.loads(buf_demo.getvalue())
        self.assertEqual(demo_data["scenario"], "demo")
        self.assertEqual(demo_data["replay_audit"]["drift_summary"], "EXACT_REPLAY_MATCH")

        buf_deg = io.StringIO()
        with redirect_stdout(buf_deg):
            rc_deg = cli_main(["--db", str(self.db_path), "degraded"])
        self.assertEqual(rc_deg, 0)
        deg_data = json.loads(buf_deg.getvalue())
        self.assertEqual(deg_data["stale_optimistic_lock"]["code"], "STALE_EDITION_CONFLICT")
        self.assertTrue(deg_data["ood_rejection"]["ood_rejected"])

    def test_cli_rewrite_and_replay_subcommands(self) -> None:
        """Verify CLI rewrite followed by CLI replay works against persisted WAL database."""
        buf_rw = io.StringIO()
        with redirect_stdout(buf_rw):
            rc = cli_main(
                ["--db", str(self.db_path), "rewrite", "--query", "DN50 闸阀 PN40 WCB", "--temp-c", "120", "--pressure-mpa", "1.6"]
            )
        self.assertEqual(rc, 0)
        rw_data = json.loads(buf_rw.getvalue())
        jid = rw_data["journal_entry"]["journal_id"]

        buf_rp = io.StringIO()
        with redirect_stdout(buf_rp):
            rc2 = cli_main(["--db", str(self.db_path), "replay", "--journal-id", jid])
        self.assertEqual(rc2, 0)
        rp_data = json.loads(buf_rp.getvalue())
        self.assertTrue(rp_data["hash_match"])

    def test_http_server_healthz_routes_and_api_workflow(self) -> None:
        """Verify ThreadingHTTPServer bound to 127.0.0.1:0 serves /healthz, /routes, and API endpoints."""
        app = create_app(self.db_path, self.policy_path)
        server = make_http_server("127.0.0.1", 0, app)
        port = server.server_address[1]
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            with urllib.request.urlopen(f"http://127.0.0.1:{port}/healthz", timeout=3) as resp:
                self.assertEqual(resp.status, 200)
                health = json.loads(resp.read().decode("utf-8"))
                self.assertEqual(health["status"], "ok")

            with urllib.request.urlopen(f"http://127.0.0.1:{port}/routes", timeout=3) as resp:
                routes = json.loads(resp.read().decode("utf-8"))
                self.assertGreaterEqual(len(routes["routes"]), 10)

            req = urllib.request.Request(
                f"http://127.0.0.1:{port}/api/rewrite",
                data=json.dumps({"query": '2" 闸阀 PN40 WCB', "operating_temp_c": 120.0, "operating_pressure_mpa": 1.6}).encode("utf-8"),
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with urllib.request.urlopen(req, timeout=3) as resp:
                self.assertEqual(resp.status, 200)
                rw = json.loads(resp.read().decode("utf-8"))
                self.assertGreaterEqual(len(rw["rewrite_tree"]["branches"]), 1)
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=2)

    def test_http_dispatch_handles_conflict_and_404(self) -> None:
        """Verify ValveApp.dispatch returns 409 on stale edition lock and 404 on unknown route."""
        app = create_app(self.db_path, self.policy_path)
        st_404, body_404 = app.dispatch("GET", "/nonexistent", {})
        self.assertEqual(st_404, 404)
        self.assertEqual(body_404["error"], "ROUTE_NOT_FOUND")

        app.runtime.gate.stage_edition(
            edition_id="ed-conflict-test",
            version_num=2,
            effective_from="2027-01-01T00:00:00Z",
            effective_to="2028-01-01T00:00:00Z",
            ratings=(),
            aliases=(),
        )
        st_409, body_409 = app.dispatch(
            "POST",
            "/api/editions/ed-conflict-test/promote",
            {"expected_lock_version": 99},
        )
        self.assertEqual(st_409, 409)
        self.assertEqual(body_409["error"], "STALE_EDITION_CONFLICT")

    def test_sample_data_queries_execute_cleanly(self) -> None:
        """Verify sample_data JSON files execute end-to-end without uncaught exceptions."""
        sample_path = Path(__file__).resolve().parents[1] / "sample_data" / "standard_queries.json"
        payload = json.loads(sample_path.read_text(encoding="utf-8"))
        rt = ValveSpecRuntime(self.db_path, self.policy_path)
        for item in payload["queries"]:
            out = rt.run_rewrite(item["raw_query"], item["operating_temp_c"], item["operating_pressure_mpa"])
            tree = out["rewrite_tree"]
            self.assertIn("tree_hash", tree)
            # Every branch carries standard-system attribution; nothing is dropped silently.
            for branch in tree["branches"]:
                self.assertTrue(branch["standard_system"])
                self.assertTrue(branch["source_standard_system"])
            accounted = len(tree["branches"]) + len(tree["blocked_tickets"]) + len(tree["rejected_branches"])
            self.assertGreaterEqual(accounted, 1)

    def test_degraded_sample_queries_execute_cleanly(self) -> None:
        """Verify sample_data degraded cases run through the strict isolation pipeline."""
        sample_path = Path(__file__).resolve().parents[1] / "sample_data" / "degraded_queries.json"
        payload = json.loads(sample_path.read_text(encoding="utf-8"))
        rt = ValveSpecRuntime(self.db_path, self.policy_path)
        for item in payload["degraded_cases"]:
            out = rt.run_rewrite(item["raw_query"], item["operating_temp_c"], item["operating_pressure_mpa"])
            tree = out["rewrite_tree"]
            self.assertIn("tree_hash", tree)
            # Unsafe/degraded inputs must be explicitly accounted, never silently dropped.
            if not tree["branches"]:
                self.assertTrue(tree["blocked_tickets"] or tree["rejected_branches"] or tree["ood_rejected"])


if __name__ == "__main__":
    unittest.main()
