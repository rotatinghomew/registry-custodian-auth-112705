"""Tiny read-only HTTP surface over the decision engine.

The service only reads the delivered fixture files (plus an optional local
workspace overlay).  It never contacts a vault, never signs anything and never
writes to the feeds directory or to the workspace.
"""

from __future__ import annotations

import json
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from .engine import Decision, Engine, EngineError
from .model import FixtureError


def _int_param(params: dict[str, list[str]], name: str) -> int | None:
    values = params.get(name)
    if not values:
        return None
    try:
        return int(values[0])
    except (TypeError, ValueError) as exc:
        raise EngineError(f"query parameter {name!r} must be an integer") from exc


def _decision(decision: Decision) -> dict:
    return decision.as_dict()


class Api:
    """Pure request router; separated from HTTP so it is easy to test.

    The HTTP surface stays strictly read-only.  New rotations, personnel
    changes and receipts are recorded through the CLI workspace, which keeps
    the network surface free of state-changing endpoints during a drill.
    """

    def __init__(self, feeds: str | Path, workspace: str | Path | None = None):
        self.feeds = Path(feeds)
        self.workspace = Path(workspace) if workspace else None

    def engine(self, params: dict[str, list[str]]) -> Engine:
        now = _int_param(params, "at")
        if self.workspace is None:
            return Engine.from_directory(self.feeds, now=now)
        from .session import WorkspaceSession

        return WorkspaceSession(self.feeds, workspace=self.workspace, now=now).engine()

    def handle(self, path: str, params: dict[str, list[str]]) -> tuple[int, dict]:
        try:
            engine = self.engine(params)
            now = _int_param(params, "at")
            parts = [part for part in path.split("/") if part]

            if parts == ["health"]:
                return HTTPStatus.OK, {
                    "status": "ok",
                    "fixtures": str(self.feeds),
                    "now": engine.now,
                }
            if parts == ["partitions"]:
                return HTTPStatus.OK, {
                    "at": engine.now,
                    "partitions": [_decision(d) for d in engine.partitions(at=now)],
                }
            if len(parts) == 2 and parts[0] == "partitions":
                return HTTPStatus.OK, _decision(
                    engine.partition_status(parts[1], at=now)
                )
            if len(parts) == 3 and parts[0] == "partitions" and parts[2] == "readiness":
                to_group = (params.get("target") or [None])[0]
                return HTTPStatus.OK, _decision(
                    engine.rotation_readiness(parts[1], to_group=to_group, at=now)
                )
            if parts == ["requests"]:
                return HTTPStatus.OK, {
                    "at": engine.now,
                    "requests": [
                        _decision(engine.request_status(row.id, at=now))
                        for row in sorted(engine.fixtures.issuance, key=lambda r: r.id)
                    ],
                }
            if len(parts) == 2 and parts[0] == "requests":
                return HTTPStatus.OK, _decision(
                    engine.request_status(parts[1], at=now)
                )
            if parts == ["credentials"]:
                return HTTPStatus.OK, engine.credentials(at=now)
            if len(parts) == 2 and parts[0] == "credentials":
                return HTTPStatus.OK, engine.credential(parts[1], at=now)
            if parts == ["holders"]:
                partition = (params.get("partition") or [None])[0]
                return HTTPStatus.OK, engine.holders(partition=partition, at=now)
            if parts == ["destruction"]:
                return HTTPStatus.OK, {
                    "at": engine.now,
                    "destructions": [_decision(d) for d in engine.destruction_requests(at=now)],
                }
            if len(parts) == 2 and parts[0] == "destruction":
                return HTTPStatus.OK, _decision(
                    engine.destruction_status(parts[1], at=now)
                )
            if parts == ["review"]:
                return HTTPStatus.OK, engine.review_queue(at=now)
            return HTTPStatus.NOT_FOUND, {"error": "not found", "path": path}
        except (EngineError, FixtureError) as exc:
            return HTTPStatus.BAD_REQUEST, {"error": str(exc)}
        except KeyError as exc:
            return HTTPStatus.NOT_FOUND, {"error": f"unknown identifier: {exc}"}


def make_handler(feeds: str | Path, workspace: str | Path | None = None):
    api = Api(feeds, workspace=workspace)

    class Handler(BaseHTTPRequestHandler):
        server_version = "EscrowAdmin/1.0"

        def do_GET(self) -> None:  # noqa: N802 - http.server naming
            parsed = urlparse(self.path)
            params = parse_qs(parsed.query)
            status, payload = api.handle(parsed.path, params)
            body = json.dumps(payload, ensure_ascii=False, indent=2).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, fmt: str, *args) -> None:
            return

    return Handler


def serve(
    feeds: str | Path,
    host: str = "127.0.0.1",
    port: int = 8787,
    workspace: str | Path | None = None,
) -> None:
    Handler = make_handler(feeds, workspace=workspace)
    server = ThreadingHTTPServer((host, port), Handler)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser(description="Read-only escrow rotation drill API")
    parser.add_argument("--feeds", default="feeds")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8787)
    parser.add_argument(
        "--workspace",
        default=None,
        help="optional local workspace overlay (read through, never written here)",
    )
    args = parser.parse_args()
    serve(args.feeds, args.host, args.port, workspace=args.workspace)
