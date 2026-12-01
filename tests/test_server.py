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


# --- review round 2: framing, hidden files, payload validation, token, reload ---
def get(url, headers=None):
    req = urllib.request.Request(url, headers=headers or {})
    try:
        with urllib.request.urlopen(req) as r:
            return r.status, dict(r.headers), r.read()
    except urllib.error.HTTPError as e:
        return e.code, dict(e.headers), e.read()


def test_frame_and_sniffing_headers(server):
    base, _ = server
    for path in ("/deck.html", "/pyslides/ping"):
        _, headers, _ = get(base + path)
        assert headers["Content-Security-Policy"] == "frame-ancestors 'self'"
        assert headers["X-Frame-Options"] == "SAMEORIGIN"
        assert headers["X-Content-Type-Options"] == "nosniff"


@pytest.fixture
def private_files(server):
    base, handlers = server
    root = handlers.parent
    (root / ".env").write_text("SECRET=1")
    (root / ".git").mkdir()
    (root / ".git" / "config").write_text("token")
    (root / "__pycache__").mkdir()
    (root / "__pycache__" / "x.pyc").write_bytes(b"x")
    (root / "sub").mkdir()
    (root / "sub" / "data.csv").write_text("a,b")
    return base


@pytest.mark.parametrize("path", [
    "/", "/sub/", "/.env", "/.git/config", "/%2egit/config", "/handlers.py",
    "/HANDLERS.PY", "/__pycache__/x.pyc", "/sub/..%2fhandlers.py",
])
def test_private_files_and_listings_hidden(private_files, path):
    status, body = raw(private_files, "GET", path, {"Host": host_of(private_files)})
    assert status == 404
    assert b"SECRET" not in body and b"token" not in body and b"Directory listing" not in body


def test_ordinary_files_still_served(private_files):
    status, _, body = get(private_files + "/sub/data.csv")
    assert status == 200 and body == b"a,b"


@pytest.mark.parametrize("body", [
    b'{"args": "ab"}', b"[1]", b'{"points": 5}', b'{"points": [[1, "x"]]}',
    b'{"points": [[1, 2, 3]]}', b'{"points": [[true, 1]]}', b"\xff\xfe",
])
def test_malformed_payloads_get_400(server, body):
    base, _ = server
    status, data = raw(base, "POST", "/pyslides/call/add",
                       {"Host": host_of(base), "Content-Type": "application/json"}, body)
    assert status == 400 and b"error" in data


def test_bad_content_length(server):
    import socket

    base, _ = server
    port = int(host_of(base).split(":")[1])
    for value, expected in ((b"-1", b"400"), (b"abc", b"400"), (str(11 * 1024 * 1024).encode(), b"413")):
        s = socket.create_connection(("127.0.0.1", port))
        s.settimeout(5)  # the old server hung here
        s.sendall(b"POST /pyslides/call/add HTTP/1.1\r\nHost: " + host_of(base).encode()
                  + b"\r\nContent-Type: application/json\r\nContent-Length: " + value + b"\r\n\r\n")
        assert expected in s.recv(100)
        s.close()


@pytest.fixture
def token_server(tmp_path):
    handlers = tmp_path / "handlers.py"
    handlers.write_text(HANDLERS)
    (tmp_path / "deck.html").write_text("<html>deck</html>")
    srv = make_server(tmp_path, Registry(handlers), port=0, token="s3cret-token")
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    yield f"http://127.0.0.1:{srv.server_address[1]}"
    srv.shutdown()
    srv.server_close()
    state.clear()


def test_token_required(token_server):
    base = token_server
    assert get(base + "/deck.html")[0] == 403
    assert get(base + "/pyslides/ping")[0] == 403
    assert get(base + "/deck.html?pyslides-token=wrong")[0] == 403
    assert post(base + "/pyslides/call/add", {"args": {"a": 1}})[0] == 403


def test_token_in_url_sets_cookie_for_later_requests(token_server):
    base = token_server
    status, headers, body = get(base + "/deck.html?pyslides-token=s3cret-token")
    assert status == 200 and body == b"<html>deck</html>"
    cookie = headers["Set-Cookie"]
    assert "HttpOnly" in cookie and "SameSite=Strict" in cookie
    jar = cookie.split(";")[0]
    assert get(base + "/pyslides/ping", {"Cookie": jar})[0] == 200
    req = urllib.request.Request(base + "/pyslides/call/add", data=b'{"args": {"a": 1}}',
                                 headers={"Content-Type": "application/json", "Cookie": jar})
    with urllib.request.urlopen(req) as r:
        assert json.loads(r.read())["html"] == "<b>2</b>"


def test_non_loopback_requires_token(tmp_path):
    with pytest.raises(ValueError):
        make_server(tmp_path, Registry(None), host="0.0.0.0", port=0)


def test_cli_refuses_remote_without_flag(tmp_path, capsys):
    from pyslides.cli import main

    (tmp_path / "deck.html").write_text("x")
    with pytest.raises(SystemExit) as exc:
        main(["serve", str(tmp_path / "deck.html"), "--host", "0.0.0.0", "--no-browser"])
    assert "--allow-remote" in str(exc.value)


def test_no_reload_freezes_handlers(tmp_path):
    handlers = tmp_path / "handlers.py"
    handlers.write_text(HANDLERS)
    reg = Registry(handlers, reload=False)
    assert "add" in reg.actions()
    handlers.write_text("from pyslides import action\n@action\ndef other(): pass\n")
    os.utime(handlers, (time.time() + 5, time.time() + 5))
    assert "add" in reg.actions() and "other" not in reg.actions()
    reloading = Registry(handlers)
    assert reloading.actions() == ["other"]
