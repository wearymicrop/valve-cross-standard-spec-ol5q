"""Standard library ThreadingHTTPServer with regex-table route dispatch map."""

from __future__ import annotations

import argparse
import json
import os
import re
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Callable

from valve_spec_query.cli import ValveSpecRuntime, run_degraded_scenario, run_demo_scenario
from valve_spec_query.core.wal_vault import ValveSpecError
from valve_spec_query.flange_canon_map.contracts import AliasEdge
from valve_spec_query.pressure_dict_hub.contracts import PressureRatingCurve

RouteHandler = Callable[[ValveSpecRuntime, dict[str, str], dict[str, Any]], tuple[int, dict[str, Any]]]


def _handle_healthz(runtime: ValveSpecRuntime, _params: dict[str, str], _body: dict[str, Any]) -> tuple[int, dict[str, Any]]:
    active = runtime.dict_hub.get_active_edition()
    return HTTPStatus.OK, {
        "status": "ok",
        "service": "valve_spec_query",
        "active_edition": active.edition_id,
        "dict_digest": active.dict_digest,
    }


def _handle_routes(_runtime: ValveSpecRuntime, _params: dict[str, str], _body: dict[str, Any]) -> tuple[int, dict[str, Any]]:
    routes = [
        {"method": method, "pattern": pattern.pattern}
        for method, pattern, _ in ROUTE_DISPATCH_TABLE
    ]
    return HTTPStatus.OK, {"routes": routes}


def _handle_lex(runtime: ValveSpecRuntime, _params: dict[str, str], body: dict[str, Any]) -> tuple[int, dict[str, Any]]:
    query = str(body.get("query", ""))
    report = runtime.lexer.parse_query(query)
    return HTTPStatus.OK, report.to_dict()


def _handle_canon_resolve(runtime: ValveSpecRuntime, _params: dict[str, str], body: dict[str, Any]) -> tuple[int, dict[str, Any]]:
    term = str(body.get("term", ""))
    return HTTPStatus.OK, runtime.canon.resolve(term).to_dict()


def _handle_rewrite(runtime: ValveSpecRuntime, _params: dict[str, str], body: dict[str, Any]) -> tuple[int, dict[str, Any]]:
    query = str(body.get("query", ""))
    temp_c = float(body.get("operating_temp_c", runtime.policy.default_operating_temp_c))
    op_mpa = float(body.get("operating_pressure_mpa", runtime.policy.default_operating_pressure_mpa))
    record = bool(body.get("record_journal", True))
    return HTTPStatus.OK, runtime.run_rewrite(query, temp_c, op_mpa, record_journal=record)


def _handle_editions_list(runtime: ValveSpecRuntime, _params: dict[str, str], _body: dict[str, Any]) -> tuple[int, dict[str, Any]]:
    return HTTPStatus.OK, {"editions": runtime.gate.list_editions()}


def _handle_edition_stage(runtime: ValveSpecRuntime, _params: dict[str, str], body: dict[str, Any]) -> tuple[int, dict[str, Any]]:
    ratings = [
        PressureRatingCurve(
            standard_code=str(r["standard_code"]),
            pressure_class=str(r["pressure_class"]),
            material_grade=str(r["material_grade"]),
            temp_c=float(r["temp_c"]),
            max_mpa=float(r["max_mpa"]),
        )
        for r in body.get("ratings", [])
    ]
    aliases = [
        AliasEdge(
            src_term=str(a["src_term"]),
            dst_term=str(a["dst_term"]),
            category=str(a.get("category", "PRESSURE")),
            standard_system=str(a.get("standard_system", "GB/T")),
            weight=float(a.get("weight", 1.0)),
        )
        for a in body.get("aliases", [])
    ]
    snap = runtime.gate.stage_edition(
        edition_id=str(body["edition_id"]),
        version_num=int(body["version_num"]),
        effective_from=str(body["effective_from"]),
        effective_to=str(body["effective_to"]),
        ratings=ratings,
        aliases=aliases,
        notes=str(body.get("notes", "")),
    )
    return HTTPStatus.CREATED, snap.to_dict()


def _handle_edition_promote(runtime: ValveSpecRuntime, params: dict[str, str], body: dict[str, Any]) -> tuple[int, dict[str, Any]]:
    receipt = runtime.gate.promote_active(
        edition_id=params["edition_id"],
        expected_lock_version=int(body["expected_lock_version"]),
        reason=str(body.get("reason", "")),
    )
    return HTTPStatus.OK, receipt.to_dict()


def _handle_journal_list(runtime: ValveSpecRuntime, _params: dict[str, str], _body: dict[str, Any]) -> tuple[int, dict[str, Any]]:
    entries = [e.to_dict() for e in runtime.journal.recent_entries(limit=25)]
    blocks = runtime.journal.list_overpressure_blocks()
    return HTTPStatus.OK, {"entries": entries, "overpressure_blocks": blocks}


def _handle_journal_replay(runtime: ValveSpecRuntime, params: dict[str, str], body: dict[str, Any]) -> tuple[int, dict[str, Any]]:
    target_ed = body.get("target_edition_id")
    audit = runtime.journal.replay(params["journal_id"], target_edition_id=target_ed)
    return HTTPStatus.OK, audit.to_dict()


def _handle_demo(runtime: ValveSpecRuntime, _params: dict[str, str], _body: dict[str, Any]) -> tuple[int, dict[str, Any]]:
    return HTTPStatus.OK, run_demo_scenario(runtime)


def _handle_degraded(runtime: ValveSpecRuntime, _params: dict[str, str], _body: dict[str, Any]) -> tuple[int, dict[str, Any]]:
    return HTTPStatus.OK, run_degraded_scenario(runtime)


ROUTE_DISPATCH_TABLE: tuple[tuple[str, re.Pattern[str], RouteHandler], ...] = (
    ("GET", re.compile(r"^/healthz$"), _handle_healthz),
    ("GET", re.compile(r"^/routes$"), _handle_routes),
    ("POST", re.compile(r"^/api/lex$"), _handle_lex),
    ("POST", re.compile(r"^/api/canon/resolve$"), _handle_canon_resolve),
    ("POST", re.compile(r"^/api/rewrite$"), _handle_rewrite),
    ("GET", re.compile(r"^/api/editions$"), _handle_editions_list),
    ("POST", re.compile(r"^/api/editions$"), _handle_edition_stage),
    ("POST", re.compile(r"^/api/editions/(?P<edition_id>[A-Za-z0-9._-]+)/promote$"), _handle_edition_promote),
    ("GET", re.compile(r"^/api/journal$"), _handle_journal_list),
    ("POST", re.compile(r"^/api/journal/(?P<journal_id>[A-Za-z0-9._-]+)/replay$"), _handle_journal_replay),
    ("POST", re.compile(r"^/api/demo$"), _handle_demo),
    ("POST", re.compile(r"^/api/degraded$"), _handle_degraded),
)


class ValveApp:
    """Pure dispatch wrapper around ValveSpecRuntime for direct testing and HTTP serving."""

    def __init__(self, db_path: str | Path, policy_path: str | Path | None = None) -> None:
        self.runtime = ValveSpecRuntime(db_path=db_path, policy_path=policy_path)

    def dispatch(self, method: str, path: str, payload: dict[str, Any] | None = None) -> tuple[int, dict[str, Any]]:
        """Route (method, path, payload) through ROUTE_DISPATCH_TABLE."""
        clean_path = path.split("?", 1)[0]
        body = payload or {}
        for route_method, pattern, handler in ROUTE_DISPATCH_TABLE:
            if route_method != method.upper():
                continue
            match = pattern.match(clean_path)
            if match is not None:
                try:
                    return handler(self.runtime, match.groupdict(), body)
                except ValveSpecError as exc:
                    status = HTTPStatus.CONFLICT if "CONFLICT" in exc.code else HTTPStatus.BAD_REQUEST
                    return int(status), {"error": exc.code, "message": exc.message, "detail": exc.detail}
                except (KeyError, TypeError, ValueError) as exc:
                    return int(HTTPStatus.BAD_REQUEST), {"error": "INVALID_REQUEST", "message": str(exc)}
        return int(HTTPStatus.NOT_FOUND), {"error": "ROUTE_NOT_FOUND", "path": clean_path}


def create_app(db_path: str | Path, policy_path: str | Path | None = None) -> ValveApp:
    """Factory creating a ValveApp instance."""
    return ValveApp(db_path=db_path, policy_path=policy_path)


def make_http_server(
    host: str,
    port: int,
    app: ValveApp,
) -> ThreadingHTTPServer:
    """Build a ThreadingHTTPServer bound to (host, port) delegating to ValveApp."""

    class _Handler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: Any) -> None:
            return

        def _send_json(self, status_code: int, body: dict[str, Any]) -> None:
            raw = json.dumps(body, ensure_ascii=False).encode("utf-8")
            self.send_response(status_code)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def do_GET(self) -> None:
            status_code, data = app.dispatch("GET", self.path, {})
            self._send_json(status_code, data)

        def do_POST(self) -> None:
            length = int(self.headers.get("Content-Length", "0") or "0")
            raw_body = self.rfile.read(length) if length > 0 else b"{}"
            try:
                payload = json.loads(raw_body.decode("utf-8")) if raw_body.strip() else {}
            except json.JSONDecodeError as exc:
                self._send_json(int(HTTPStatus.BAD_REQUEST), {"error": "INVALID_JSON", "message": str(exc)})
                return
            status_code, data = app.dispatch("POST", self.path, payload)
            self._send_json(status_code, data)

    return ThreadingHTTPServer((host, port), _Handler)


def main(argv: list[str] | None = None) -> int:
    """Start the HTTP server."""
    parser = argparse.ArgumentParser(description="valve_spec_query HTTP server")
    parser.add_argument("--host", default=os.environ.get("VALVE_HOST", "127.0.0.1"))
    parser.add_argument("--port", type=int, default=int(os.environ.get("VALVE_PORT", "18401")))
    parser.add_argument("--db", default=os.environ.get("VALVE_DB_PATH", "/tmp/valve_spec.sqlite3"))
    parser.add_argument("--policy", default=os.environ.get("VALVE_POLICY_PATH", "configs/valve_policy.json"))
    args = parser.parse_args(argv)
    app = create_app(db_path=args.db, policy_path=args.policy)
    server = make_http_server(args.host, args.port, app)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.shutdown()
        server.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
