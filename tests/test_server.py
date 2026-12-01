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
