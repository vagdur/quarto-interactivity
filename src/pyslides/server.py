"""HTTP server: serves the rendered deck and the /pyslides/* API on one origin."""

from __future__ import annotations

import hmac
import json
import sys
import threading
import traceback
from functools import partial
from http import HTTPStatus
from http.cookies import CookieError, SimpleCookie
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path, PurePosixPath
from typing import Any
from urllib.parse import parse_qs, unquote, urlsplit

from .registry import ActionNotFound, HandlerLoadError, Registry, bind_arguments
from .results import to_payload

API_PREFIX = "/pyslides/"
MAX_BODY = 10 * 1024 * 1024  # 10 MB is far more than any click payload needs
TOKEN_PARAM = "pyslides-token"
TOKEN_COOKIE = "pyslides_token"

# matplotlib (and most user code) is not thread-safe: run one action at a time.
_CALL_LOCK = threading.Lock()


class BadPayload(ValueError):
    pass


def _parse_payload(payload: Any) -> dict[str, Any]:
    """Check the shape of a call payload and return keyword arguments."""
    if not isinstance(payload, dict):
        raise BadPayload("Request body must be a JSON object")
    args = payload.get("args") or {}
    if not isinstance(args, dict):
        raise BadPayload("'args' must be a JSON object")
    args = dict(args)
    if "points" in payload:
        points = payload["points"]
        if not isinstance(points, list) or not all(
            isinstance(p, list)
            and len(p) == 2
            and all(isinstance(v, (int, float)) and not isinstance(v, bool) for v in p)
            for p in points
        ):
            raise BadPayload("'points' must be a list of [x, y] number pairs")
        args["points"] = [tuple(p) for p in points]
    return args


def call_action(registry: Registry, name: str, payload: Any) -> tuple[int, dict[str, Any]]:
    """Run an action and return (http_status, json_body)."""
    try:
        args = _parse_payload(payload)
    except BadPayload as e:
        return HTTPStatus.BAD_REQUEST, {"error": str(e), "traceback": ""}
    with _CALL_LOCK:
        try:
            func = registry.get(name)
        except ActionNotFound as e:
            return HTTPStatus.NOT_FOUND, {"error": str(e.args[0]), "traceback": ""}
        except HandlerLoadError as e:
            return HTTPStatus.INTERNAL_SERVER_ERROR, {"error": "Could not load handlers", "traceback": str(e)}
        except FileNotFoundError as e:
            return HTTPStatus.INTERNAL_SERVER_ERROR, {"error": str(e), "traceback": ""}
        try:
            result = func(**bind_arguments(func, args))
            return HTTPStatus.OK, to_payload(result)
        except Exception as e:  # report everything back to the slide
            tb = traceback.format_exc()
            print(tb, file=sys.stderr)
            return HTTPStatus.INTERNAL_SERVER_ERROR, {"error": f"{type(e).__name__}: {e}", "traceback": tb}


def _is_hidden_path(url_path: str) -> bool:
    """Files the server must never hand out, even locally.

    Hidden files and folders (.git, .env, ...), Python sources and caches.
    """
    parts = PurePosixPath(unquote(url_path).replace("\\", "/")).parts
    for part in parts:
        if part.startswith(".") and part not in (".", "/"):
            return True
        if part == "__pycache__":
            return True
    name = parts[-1].lower() if parts else ""
    return name.endswith((".py", ".pyc", ".pyw"))


class Handler(SimpleHTTPRequestHandler):
    registry: Registry  # set by make_server
    token: str | None = None  # set when the server is reachable from the network
    _set_token_cookie = False

    # -- helpers ---------------------------------------------------------
    def _send_json(self, status: int, body: dict[str, Any], extra_headers: dict[str, str] | None = None) -> None:
        data = json.dumps(body).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        for k, v in (extra_headers or {}).items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(data)

    def end_headers(self) -> None:
        # Always fetch fresh files so re-rendered decks show up on reload.
        if not self.path.startswith(API_PREFIX):
            self.send_header("Cache-Control", "no-store")
        # Only our own pages may frame the deck (Quarto's speaker view does);
        # stops other sites from embedding it and tricking you into clicks.
        self.send_header("Content-Security-Policy", "frame-ancestors 'self'")
        self.send_header("X-Frame-Options", "SAMEORIGIN")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        if getattr(self, "_set_token_cookie", False):
            self.send_header(
                "Set-Cookie", f"{TOKEN_COOKIE}={self.token}; Path=/; HttpOnly; SameSite=Strict"
            )
        super().end_headers()

    def log_message(self, format: str, *args: Any) -> None:  # quieter logs
        if self.path.startswith(API_PREFIX) or format.startswith("rejected"):
            super().log_message(format, *args)

    def list_directory(self, path):  # never reveal folder contents
        self.send_error(HTTPStatus.NOT_FOUND, "File not found")
        return None

    # -- request vetting ---------------------------------------------------
    # Any web page open in the presenter's browser can send requests to
    # 127.0.0.1. These checks stop such pages from calling actions or, via
    # DNS rebinding, reading the deck folder and action results.
    def _host_ok(self) -> bool:
        allowed = self.allowed_hosts(self.server.server_address[1])
        if allowed is None:  # bound to a wildcard address: can't enumerate names
            return True
        return (self.headers.get("Host") or "").lower() in allowed

    def _origin_ok(self) -> bool:
        origin = self.headers.get("Origin")
        if origin is None:  # non-browser clients (curl, tests) send none
            return True
        allowed = self.allowed_hosts(self.server.server_address[1])
        if allowed is None:
            return origin.lower() == f"http://{(self.headers.get('Host') or '').lower()}"
        return origin.lower() in {f"http://{h}" for h in allowed}

    def _token_ok(self) -> bool:
        """When reachable from the network, every request needs the access token.

        The token arrives once in the URL the CLI prints; the server then sets
        an HttpOnly cookie so the deck's own files and API calls carry it.
        """
        if self.token is None:
            return True
        query = parse_qs(urlsplit(self.path).query)
        for candidate in query.get(TOKEN_PARAM, []):
            if hmac.compare_digest(candidate, self.token):
                self._set_token_cookie = True
                return True
        try:
            cookie = SimpleCookie(self.headers.get("Cookie") or "")
        except CookieError:
            return False
        morsel = cookie.get(TOKEN_COOKIE)
        return morsel is not None and hmac.compare_digest(morsel.value, self.token)

    def _reject(self, status: int, message: str) -> None:
        self.log_message("rejected %s %s: %s", self.command, self.path, message)
        self._send_json(status, {"error": message})

    def _vet_read(self) -> bool:
        """Checks for GET/HEAD. Returns False (after replying) if refused."""
        if not self._host_ok():
            self._reject(HTTPStatus.FORBIDDEN, "Unexpected Host header")
            return False
        if not self._token_ok():
            self._reject(HTTPStatus.FORBIDDEN, "Missing or wrong access token")
            return False
        if _is_hidden_path(urlsplit(self.path).path):
            self.send_error(HTTPStatus.NOT_FOUND, "File not found")
            return False
        return True

    # -- routes ----------------------------------------------------------
    def do_HEAD(self) -> None:
        if self._vet_read():
            super().do_HEAD()

    def do_GET(self) -> None:
        if not self._vet_read():
            return
        if self.path == API_PREFIX + "ping":
            try:
                actions = self.registry.actions()
                self._send_json(HTTPStatus.OK, {"ok": True, "actions": actions})
            except Exception as e:
                self._send_json(HTTPStatus.OK, {"ok": True, "actions": [], "load_error": str(e)})
            return
        super().do_GET()

    def do_POST(self) -> None:
        if not self._host_ok():
            return self._reject(HTTPStatus.FORBIDDEN, "Unexpected Host header")
        if not self._token_ok():
            return self._reject(HTTPStatus.FORBIDDEN, "Missing or wrong access token")
        if not self._origin_ok():
            return self._reject(HTTPStatus.FORBIDDEN, "Cross-origin request refused")
        # Requiring JSON forces browsers to send a CORS preflight for
        # cross-site requests, which this server never approves.
        ctype = (self.headers.get("Content-Type") or "").split(";")[0].strip().lower()
        if ctype != "application/json":
            return self._reject(HTTPStatus.UNSUPPORTED_MEDIA_TYPE, "Content-Type must be application/json")
        if not self.path.startswith(API_PREFIX):
            self._send_json(HTTPStatus.NOT_FOUND, {"error": "not found"})
            return
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            length = -1
        if length < 0:
            self.close_connection = True
            return self._send_json(HTTPStatus.BAD_REQUEST, {"error": "Bad Content-Length"})
        if length > MAX_BODY:
            self.close_connection = True
            return self._send_json(HTTPStatus.REQUEST_ENTITY_TOO_LARGE, {"error": "Request body too large"})
        try:
            payload = json.loads(self.rfile.read(length) or b"{}")
        except (json.JSONDecodeError, UnicodeDecodeError) as e:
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


LOOPBACK_NAMES = ("127.0.0.1", "localhost", "[::1]")
LOOPBACK_BINDS = ("127.0.0.1", "localhost", "::1")
WILDCARD_HOSTS = ("", "0.0.0.0", "::")


def is_loopback(bind_host: str) -> bool:
    return bind_host in LOOPBACK_BINDS or bind_host.startswith("127.")


def _allowed_hosts_for(bind_host: str):
    """Return a function port -> set of acceptable Host headers (None = any)."""
    if bind_host in WILDCARD_HOSTS:
        return lambda port: None
    names = set(LOOPBACK_NAMES)
    names.add(f"[{bind_host}]" if ":" in bind_host else bind_host)
    return lambda port: {f"{n.lower()}:{port}" for n in names}


def make_server(
    root: str | Path,
    registry: Registry,
    host: str = "127.0.0.1",
    port: int = 8765,
    token: str | None = None,
) -> ThreadingHTTPServer:
    """Create the server. ``token`` is required when ``host`` is not loopback."""
    if not is_loopback(host) and not token:
        raise ValueError("An access token is required when serving on a non-loopback address")
    allowed = _allowed_hosts_for(host)
    handler_cls = type(
        "BoundHandler",
        (Handler,),
        {"registry": registry, "allowed_hosts": staticmethod(allowed), "token": token},
    )
    return ThreadingHTTPServer((host, port), partial(handler_cls, directory=str(root)))
