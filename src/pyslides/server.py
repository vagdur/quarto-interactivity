"""HTTP server: serves the rendered deck and the /pyslides/* API on one origin."""

from __future__ import annotations

import json
import sys
import threading
import traceback
from functools import partial
from http import HTTPStatus
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

from .registry import ActionNotFound, HandlerLoadError, Registry, bind_arguments
from .results import to_payload

API_PREFIX = "/pyslides/"

# matplotlib (and most user code) is not thread-safe: run one action at a time.
_CALL_LOCK = threading.Lock()


def call_action(registry: Registry, name: str, payload: dict[str, Any]) -> tuple[int, dict[str, Any]]:
    """Run an action and return (http_status, json_body)."""
    with _CALL_LOCK:
        try:
            func = registry.get(name)
        except ActionNotFound as e:
            return HTTPStatus.NOT_FOUND, {"error": str(e.args[0]), "traceback": ""}
        except HandlerLoadError as e:
            return HTTPStatus.INTERNAL_SERVER_ERROR, {"error": "Could not load handlers", "traceback": str(e)}
        except FileNotFoundError as e:
            return HTTPStatus.INTERNAL_SERVER_ERROR, {"error": str(e), "traceback": ""}
        args = dict(payload.get("args") or {})
        if "points" in payload:
            args["points"] = [tuple(p) for p in payload["points"]]
        try:
            result = func(**bind_arguments(func, args))
            return HTTPStatus.OK, to_payload(result)
        except Exception as e:  # report everything back to the slide
            tb = traceback.format_exc()
            print(tb, file=sys.stderr)
            return HTTPStatus.INTERNAL_SERVER_ERROR, {"error": f"{type(e).__name__}: {e}", "traceback": tb}


class Handler(SimpleHTTPRequestHandler):
    registry: Registry  # set by make_server

    # -- helpers ---------------------------------------------------------
    def _send_json(self, status: int, body: dict[str, Any]) -> None:
        data = json.dumps(body).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(data)

    def end_headers(self) -> None:
        # Always fetch fresh files so re-rendered decks show up on reload.
        if not self.path.startswith(API_PREFIX):
            self.send_header("Cache-Control", "no-store")
        super().end_headers()

    def log_message(self, format: str, *args: Any) -> None:  # quieter logs
        if self.path.startswith(API_PREFIX):
            super().log_message(format, *args)

    # -- routes ----------------------------------------------------------
    def do_GET(self) -> None:
        if self.path == API_PREFIX + "ping":
            try:
                actions = self.registry.actions()
                self._send_json(HTTPStatus.OK, {"ok": True, "actions": actions})
            except Exception as e:
                self._send_json(HTTPStatus.OK, {"ok": True, "actions": [], "load_error": str(e)})
            return
        super().do_GET()

    def do_POST(self) -> None:
        if not self.path.startswith(API_PREFIX):
            self._send_json(HTTPStatus.NOT_FOUND, {"error": "not found"})
            return
        length = int(self.headers.get("Content-Length") or 0)
        try:
            payload = json.loads(self.rfile.read(length) or b"{}")
        except json.JSONDecodeError as e:
            self._send_json(HTTPStatus.BAD_REQUEST, {"error": f"Bad JSON: {e}"})
            return
        route = self.path[len(API_PREFIX):]
        if route.startswith("call/"):
            status, body = call_action(self.registry, route[len("call/"):], payload)
            self._send_json(status, body)
        elif route == "reset":
            with _CALL_LOCK:
                self.registry.reset()
            self._send_json(HTTPStatus.OK, {"ok": True})
        else:
            self._send_json(HTTPStatus.NOT_FOUND, {"error": f"Unknown endpoint {self.path}"})


def make_server(root: str | Path, registry: Registry, host: str = "127.0.0.1", port: int = 8765) -> ThreadingHTTPServer:
    handler_cls = type("BoundHandler", (Handler,), {"registry": registry})
    return ThreadingHTTPServer((host, port), partial(handler_cls, directory=str(root)))
