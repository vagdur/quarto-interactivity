import json
import os
import threading
import time
import urllib.error
import urllib.request

import pytest

from pyslides.registry import Registry, bind_arguments, state
from pyslides.server import make_server

HANDLERS = '''
from pyslides import action, state

@action
def add(a: int, b: int = 1):
    return f"<b>{a + b}</b>"

@action
def remember(points):
    state["n"] = len(points)
    return None

@action
def recall():
    return str(state.get("n"))

@action
def boom():
    raise ValueError("nope")
'''


@pytest.fixture
def server(tmp_path):
    handlers = tmp_path / "handlers.py"
    handlers.write_text(HANDLERS)
    (tmp_path / "deck.html").write_text("<html>deck</html>")
    srv = make_server(tmp_path, Registry(handlers), port=0)
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    base = f"http://127.0.0.1:{srv.server_address[1]}"
    yield base, handlers
    srv.shutdown()
    srv.server_close()
    state.clear()


def post(url, body):
    req = urllib.request.Request(url, data=json.dumps(body).encode(), headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req) as r:
            return r.status, json.loads(r.read())
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read())


def test_static_and_ping(server):
    base, _ = server
    with urllib.request.urlopen(base + "/deck.html") as r:
        assert r.read() == b"<html>deck</html>"
    with urllib.request.urlopen(base + "/pyslides/ping") as r:
        body = json.loads(r.read())
    assert body["ok"] and body["actions"] == ["add", "boom", "recall", "remember"]


def test_call_with_coercion_and_unknown_args(server):
    base, _ = server
    status, body = post(base + "/pyslides/call/add", {"args": {"a": "2", "b": 3.0, "ignored": 1}})
    assert status == 200 and body == {"kind": "html", "html": "<b>5</b>"}


def test_points_and_state_and_reset(server):
    base, _ = server
    assert post(base + "/pyslides/call/remember", {"points": [[1, 2], [3, 4]]}) == (200, {"kind": "none"})
    assert post(base + "/pyslides/call/recall", {})[1]["html"] == "2"
    post(base + "/pyslides/reset", {})
    assert post(base + "/pyslides/call/recall", {})[1]["html"] == "None"


def test_errors(server):
    base, _ = server
    status, body = post(base + "/pyslides/call/boom", {})
    assert status == 500 and "ValueError: nope" in body["error"] and "Traceback" in body["traceback"]
    status, body = post(base + "/pyslides/call/missing", {})
    assert status == 404 and "add" in body["error"]


def test_hot_reload_and_load_error(server):
    base, handlers = server
    post(base + "/pyslides/call/recall", {})  # load once
    handlers.write_text(HANDLERS.replace("a + b", "a * b"))
    os.utime(handlers, (time.time() + 5, time.time() + 5))  # ensure mtime changes
    assert post(base + "/pyslides/call/add", {"args": {"a": 2, "b": 3}})[1]["html"] == "<b>6</b>"

    handlers.write_text("def broken(:")
    os.utime(handlers, (time.time() + 10, time.time() + 10))
    status, body = post(base + "/pyslides/call/add", {"args": {"a": 2}})
    assert status == 500 and "SyntaxError" in body["traceback"]
    # still reported on subsequent calls, not "no such action"
    status, body = post(base + "/pyslides/call/add", {"args": {"a": 2}})
    assert status == 500 and "SyntaxError" in body["traceback"]


def test_bind_arguments_var_kwargs():
    def f(x: float, **rest):
        return x, rest

    assert bind_arguments(f, {"x": "1.5", "y": "z"}) == {"x": 1.5, "y": "z"}


# --- request vetting (protection against web pages in the presenter's browser) ---
def raw(base, method, path, headers, body=b""):
    """Send a request with exact headers (urllib would add its own Host)."""
    import http.client
    from urllib.parse import urlparse

    u = urlparse(base)
    conn = http.client.HTTPConnection(u.hostname, u.port)
    conn.putrequest(method, path, skip_host=True, skip_accept_encoding=True)
    for k, v in headers.items():
        conn.putheader(k, v)
    conn.putheader("Content-Length", str(len(body)))
    conn.endheaders(body)
    resp = conn.getresponse()
    data = resp.read()
    conn.close()
    return resp.status, data


def host_of(base):
    return base.removeprefix("http://")


def test_same_origin_browser_request_allowed(server):
    base, _ = server
    for name in ("127.0.0.1", "localhost"):
        port = host_of(base).split(":")[1]
        h = f"{name}:{port}"
        status, data = raw(base, "POST", "/pyslides/call/add",
                           {"Host": h, "Origin": f"http://{h}", "Content-Type": "application/json"},
                           b'{"args": {"a": 1}}')
        assert status == 200 and b"<b>2</b>" in data


def test_text_plain_post_rejected(server):
    """A cross-site 'simple' request (no preflight) must not run an action."""
    base, _ = server
    status, _ = raw(base, "POST", "/pyslides/call/remember",
                    {"Host": host_of(base), "Content-Type": "text/plain"}, b'{"points": [[1, 2]]}')
    assert status == 415
    assert "n" not in state


def test_foreign_origin_rejected(server):
    base, _ = server
    status, _ = raw(base, "POST", "/pyslides/call/remember",
                    {"Host": host_of(base), "Origin": "https://evil.example",
                     "Content-Type": "application/json"}, b'{"points": [[1, 2]]}')
    assert status == 403
    assert "n" not in state


@pytest.mark.parametrize("path", ["/deck.html", "/handlers.py", "/pyslides/ping"])
def test_dns_rebinding_host_rejected(server, path):
    base, _ = server
    port = host_of(base).split(":")[1]
    status, data = raw(base, "GET", path, {"Host": f"evil.example:{port}"})
    assert status == 403 and b"deck" not in data and b"action" not in data


def test_rebinding_post_rejected(server):
    base, _ = server
    port = host_of(base).split(":")[1]
    h = f"evil.example:{port}"
    status, _ = raw(base, "POST", "/pyslides/call/remember",
                    {"Host": h, "Origin": f"http://{h}", "Content-Type": "application/json"},
                    b'{"points": [[1, 2]]}')
    assert status == 403
    assert "n" not in state


def test_preflight_not_approved(server):
    base, _ = server
    status, _ = raw(base, "OPTIONS", "/pyslides/call/add",
                    {"Host": host_of(base), "Origin": "https://evil.example",
                     "Access-Control-Request-Method": "POST"})
    assert status >= 400
