"""Standard library ThreadingHTTPServer JSON API for boiler_inspect_rag."""

from __future__ import annotations

import argparse
import json
import os
import threading
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse

from boiler_inspect_rag.cli import BoilerInspectEngine
from boiler_inspect_rag.core import BoilerInspectError, ReleasePublishError, StaleRevisionError
from boiler_inspect_rag.regulation_release import (
    ReleaseBatchRequest,
    load_liquid_ammonia_fixture,
)

ROUTE_TABLE: tuple[dict[str, str], ...] = (
    {"method": "GET", "path": "/healthz", "summary": "Health and epoch config_hash status"},
    {"method": "GET", "path": "/routes", "summary": "Registered HTTP API routes"},
    {"method": "POST", "path": "/api/v1/boiler-rag/ask", "summary": "Multi-turn boiler/vessel RAG checklist"},
    {"method": "POST", "path": "/api/v1/boiler-rag/doc/supersede", "summary": "Supersede standard epoch with WAL lock"},
    {"method": "POST", "path": "/api/v1/boiler-rag/doc/rollback", "summary": "Rollback standard epoch to target revision"},
    {"method": "GET", "path": "/api/v1/boiler-rag/dossiers/recent", "summary": "Recent inspection checklist dossiers"},
    {"method": "POST", "path": "/api/v1/boiler-rag/release/validate", "summary": "Dry-run M8 batch publication gate"},
    {"method": "POST", "path": "/api/v1/boiler-rag/release/publish", "summary": "Publish M8 clause release batch atomically"},
    {"method": "POST", "path": "/api/v1/boiler-rag/release/search", "summary": "Version-bound keyword/semantic release search"},
    {"method": "GET", "path": "/api/v1/boiler-rag/release/versions", "summary": "List immutable release versions/generations"},
    {"method": "GET", "path": "/api/v1/boiler-rag/release/groups", "summary": "List co-required inspection clause groups"},
    {"method": "GET", "path": "/api/v1/boiler-rag/release/search", "summary": "Version-bound keyword/semantic release search (GET)"},
)

RELEASE_PUBLISH_PATHS = frozenset(
    {
        "/api/v1/boiler-rag/release/publish",
        "/api/v1/boiler-rag/release/batch",
        "/api/v1/boiler-rag/doc/release",
        "/api/v1/boiler-rag/doc/partial-revision",
    }
)


class BoilerRagHttpServer(ThreadingHTTPServer):
    """ThreadingHTTPServer holding a lock-guarded BoilerInspectEngine instance."""

    def __init__(self, server_address: tuple[str, int], engine: BoilerInspectEngine) -> None:
        self.engine = engine
        self.engine_lock = threading.RLock()
        super().__init__(server_address, BoilerRagRequestHandler)


class BoilerRagRequestHandler(BaseHTTPRequestHandler):
    """JSON HTTP request handler for inspection RAG and standard epoch APIs."""

    server: BoilerRagHttpServer

    def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
        return

    def _send_json(self, status: int, payload: Any) -> None:
        raw = json.dumps(payload, ensure_ascii=False, indent=2).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def _read_json_body(self) -> dict[str, Any]:
        length_hdr = self.headers.get("Content-Length", "0")
        try:
            length = int(length_hdr)
        except ValueError as exc:
            raise BoilerInspectError("ERR_INVALID_CONTENT_LENGTH", "Invalid Content-Length header") from exc
        if length <= 0 or length > 2_000_000:
            raise BoilerInspectError("ERR_INVALID_BODY_SIZE", "Request body must be non-empty JSON")
        raw = self.rfile.read(length)
        try:
            parsed = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise BoilerInspectError("ERR_INVALID_JSON", f"Malformed JSON payload: {exc}") from exc
        if not isinstance(parsed, dict):
            raise BoilerInspectError("ERR_INVALID_JSON", "JSON payload must be an object")
        return parsed

    def do_GET(self) -> None:  # noqa: N802
        try:
            self._route_get()
        except ReleasePublishError as exc:
            self._send_json(HTTPStatus.UNPROCESSABLE_ENTITY, exc.to_dict())
        except BoilerInspectError as exc:
            self._send_json(HTTPStatus.BAD_REQUEST, exc.to_dict())

    def _route_get(self) -> None:
        parsed = urlparse(self.path)
        path = parsed.path
        if path == "/healthz":
            with self.server.engine_lock:
                self._send_json(HTTPStatus.OK, self.server.engine.health_state())
            return
        if path == "/routes":
            self._send_json(HTTPStatus.OK, {"routes": list(ROUTE_TABLE)})
            return
        if path == "/api/v1/boiler-rag/dossiers/recent":
            qs = parse_qs(parsed.query)
            limit_raw = qs.get("limit", ["20"])[0]
            try:
                limit = max(1, min(200, int(limit_raw)))
            except ValueError:
                limit = 20
            with self.server.engine_lock:
                items = self.server.engine.recent_dossiers(limit=limit)
            self._send_json(HTTPStatus.OK, {"count": len(items), "dossiers": items})
            return
        if path == "/api/v1/boiler-rag/release/versions":
            qs = parse_qs(parsed.query)
            family = qs.get("family", [None])[0]
            with self.server.engine_lock:
                service = self.server.engine.get_release_service()
                versions = [v.to_dict() for v in service.list_versions(family=family)]
                payload = {
                    "active_generation": service.active_generation,
                    "active_config_hash": service.active_config_hash,
                    "active_release_id": service.active_release_id,
                    "versions": versions,
                }
            self._send_json(HTTPStatus.OK, payload)
            return
        if path == "/api/v1/boiler-rag/release/groups":
            with self.server.engine_lock:
                service = self.server.engine.get_release_service()
                groups = [g.to_dict() for g in service.list_groups()]
            self._send_json(HTTPStatus.OK, {"count": len(groups), "groups": groups})
            return
        if path == "/api/v1/boiler-rag/release/search":
            qs = parse_qs(parsed.query)
            query = qs.get("query", [""])[0].strip()
            if not query:
                raise BoilerInspectError("ERR_MISSING_QUERY", "Query parameter 'query' is required")
            mode = qs.get("mode", ["hybrid"])[0]
            family = qs.get("family", [None])[0]
            try:
                top_k = max(1, min(50, int(qs.get("top_k", ["5"])[0])))
            except ValueError:
                top_k = 5
            release_id = qs.get("release_id", [None])[0]
            with self.server.engine_lock:
                resp = self.server.engine.get_release_service().search(
                    query, mode=mode, family=family, top_k=top_k, release_id=release_id
                )
            self._send_json(HTTPStatus.OK, resp.to_dict())
            return
        if path == "/api/v1/boiler-rag/release/clauses":
            qs = parse_qs(parsed.query)
            family = qs.get("family", [None])[0]
            with self.server.engine_lock:
                service = self.server.engine.get_release_service()
                clauses = [c.to_dict() for c in service.active_clauses() if family is None or c.family == family or c.standard_id.startswith(f"{family}-")]
            self._send_json(HTTPStatus.OK, {"count": len(clauses), "clauses": clauses})
            return
        self._send_json(HTTPStatus.NOT_FOUND, {"error_code": "ERR_NOT_FOUND", "path": path})

    def do_POST(self) -> None:  # noqa: N802
        path = urlparse(self.path).path
        try:
            body = self._read_json_body()
            with self.server.engine_lock:
                if path == "/api/v1/boiler-rag/ask":
                    query = str(body.get("query", "")).strip()
                    if not query:
                        raise BoilerInspectError("ERR_MISSING_QUERY", "Field 'query' is required")
                    inspector_id = str(body.get("inspector_id", "INSP-3108"))
                    trades = body.get("certified_trades", ["BOILER_PERIODIC"])
                    if not isinstance(trades, list):
                        raise BoilerInspectError("ERR_INVALID_TRADES", "'certified_trades' must be a list")
                    history = body.get("history", [])
                    if not isinstance(history, list):
                        raise BoilerInspectError("ERR_INVALID_HISTORY", "'history' must be a list")
                    result = self.server.engine.ask(
                        inspector_id=inspector_id,
                        certified_trades=[str(t) for t in trades],
                        query=query,
                        history=[str(h) for h in history],
                        session_id=str(body.get("session_id", "SES-HTTP")),
                        as_of_date=str(body.get("as_of_date", "2026-12-01")),
                        credential_status=str(body.get("credential_status", "ACTIVE")),
                        valid_until=str(body.get("valid_until", "2028-12-31")),
                        max_security_tier=str(body.get("max_security_tier", "INTERNAL_TECH")),
                    )
                    self._send_json(HTTPStatus.OK, result)
                    return

                if path == "/api/v1/boiler-rag/doc/supersede":
                    for req_field in ("old_standard_id", "new_standard_id", "expected_revision"):
                        if req_field not in body:
                            raise BoilerInspectError("ERR_MISSING_FIELD", f"Field '{req_field}' is required")
                    mut = self.server.engine.supersede_doc(
                        old_standard_id=str(body["old_standard_id"]),
                        new_standard_id=str(body["new_standard_id"]),
                        expected_revision=int(body["expected_revision"]),
                        effective_from=str(body.get("effective_from", "2026-01-01")),
                        reason=str(body.get("reason", "REGULATION_SUPERSEDED")),
                    )
                    self._send_json(HTTPStatus.OK, mut.to_dict())
                    return

                if path == "/api/v1/boiler-rag/doc/rollback":
                    for req_field in ("target_revision", "expected_revision"):
                        if req_field not in body:
                            raise BoilerInspectError("ERR_MISSING_FIELD", f"Field '{req_field}' is required")
                    mut = self.server.engine.rollback_doc(
                        target_revision=int(body["target_revision"]),
                        expected_revision=int(body["expected_revision"]),
                        reason=str(body.get("reason", "ROLLBACK_TO_PRIOR_EPOCH")),
                    )
                    self._send_json(HTTPStatus.OK, mut.to_dict())
                    return

                if path == "/api/v1/boiler-rag/release/validate":
                    request = _coerce_release_request(body)
                    report = self.server.engine.get_release_service().validate_batch(request)
                    self._send_json(HTTPStatus.OK, report.to_dict())
                    return

                if path in RELEASE_PUBLISH_PATHS:
                    request = _coerce_release_request(body)
                    strict = bool(body.get("strict", False)) if isinstance(body, dict) else False
                    result = self.server.engine.get_release_service().publish_batch(request, strict=strict)
                    self._send_json(HTTPStatus.OK, result.to_dict())
                    return

                if path == "/api/v1/boiler-rag/release/search":
                    query = str(body.get("query", "")).strip()
                    if not query:
                        raise BoilerInspectError("ERR_MISSING_QUERY", "Field 'query' is required")
                    resp = self.server.engine.get_release_service().search(
                        query,
                        mode=str(body.get("mode", "hybrid")),
                        family=body.get("family"),
                        top_k=int(body.get("top_k", 5)),
                        release_id=body.get("release_id"),
                    )
                    self._send_json(HTTPStatus.OK, resp.to_dict())
                    return

                self._send_json(HTTPStatus.NOT_FOUND, {"error_code": "ERR_NOT_FOUND", "path": path})
        except ReleasePublishError as exc:
            self._send_json(HTTPStatus.UNPROCESSABLE_ENTITY, exc.to_dict())
        except StaleRevisionError as exc:
            self._send_json(HTTPStatus.CONFLICT, exc.to_dict())
        except BoilerInspectError as exc:
            self._send_json(HTTPStatus.BAD_REQUEST, exc.to_dict())


def _coerce_release_request(body: dict[str, Any]) -> ReleaseBatchRequest:
    """Normalize release API bodies: fixture batch shortcuts, wrapped requests, or raw requests."""
    if not isinstance(body, dict):
        raise BoilerInspectError("ERR_INVALID_JSON", "Release payload must be a JSON object")
    if body.get("batch_key"):
        fixture = load_liquid_ammonia_fixture()
        key = str(body["batch_key"])
        batches = fixture.get("batches", {})
        if key not in batches:
            raise BoilerInspectError(
                "ERR_UNKNOWN_RELEASE_BATCH",
                f"Unknown fixture batch '{key}'",
                {"known_batch_keys": sorted(batches)},
            )
        payload = dict(batches[key])
        if "expected_generation" in body:
            payload["expected_generation"] = body["expected_generation"]
        return ReleaseBatchRequest.from_dict(payload)
    raw = body.get("request", body)
    return ReleaseBatchRequest.from_dict(raw if isinstance(raw, dict) else body)


def create_http_server(
    host: str = "127.0.0.1",
    port: int = 8000,
    db_path: str | Path | None = None,
) -> BoilerRagHttpServer:
    """Create a configured ThreadingHTTPServer bound to the given address."""
    engine = BoilerInspectEngine(db_path=db_path)
    return BoilerRagHttpServer((host, port), engine)


def main() -> None:
    parser = argparse.ArgumentParser(description="Run boiler_inspect_rag HTTP server")
    parser.add_argument("--host", default="0.0.0.0")
    parser.add_argument("--port", type=int, default=int(os.environ.get("PORT", "8000")))
    parser.add_argument("--db-path", default=None)
    args = parser.parse_args()

    httpd = create_http_server(host=args.host, port=args.port, db_path=args.db_path)
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        httpd.engine.close()
        httpd.server_close()


if __name__ == "__main__":
    main()
