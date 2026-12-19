import json
import os
import threading
import urllib.error
import urllib.request

import pytest

from claudedive import config, ipc


@pytest.fixture(autouse=True)
def data_dir(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "DATA_DIR", tmp_path)
    return tmp_path


@pytest.fixture
def server():
    calls = []

    def record(name):
        def h(payload):
            calls.append((name, payload))
            if name == "status":
                return {"stop": False, "user_active": True}
            if name == "confirm":
                return {"allowed": True}
            if name == "annotate":
                return {"ok": True, "id": 7}
            return {"ok": True}
        return h

    def boom(payload):
        raise RuntimeError("handler bug")

    handlers = {n: record(n) for n in ipc.ENDPOINTS}
    handlers["boom"] = boom
    srv = ipc.ControlServer(handlers)
    srv.start()
    srv.calls = calls
    yield srv
    srv.stop()


def _raw_post(port, name, body=b"{}", token=None):
    headers = {"Content-Type": "application/json"}
    if token is not None:
        headers["Authorization"] = f"Bearer {token}"
    req = urllib.request.Request(f"http://127.0.0.1:{port}/{name}", data=body, headers=headers, method="POST")
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open(req, timeout=5) as r:
            return r.status, json.loads(r.read())
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read() or b"{}")


def test_runtime_file(server, data_dir):
    info = json.loads((data_dir / "runtime.json").read_text())
    assert info["port"] == server.port
    assert info["pid"] == os.getpid()
    assert info["token"] == server.token
    assert len(server.token) >= 43  # 32 random bytes, urlsafe base64


def test_binds_localhost_only(server):
    assert server._httpd.server_address[0] == "127.0.0.1"


def test_client_round_trip(server):
    c = ipc.AppClient.connect()
    assert c.connected
    assert c.call("pointer", {"x": 1, "y": 2, "action": "move"}) == {"ok": True}
    assert c.call("annotate", {"shape": "box"})["id"] == 7
    assert c.call("status", {}) == {"stop": False, "user_active": True}
    assert c.call("confirm", {"summary": "x", "x": None, "y": None}) == {"allowed": True}
    assert server.calls[0] == ("pointer", {"x": 1, "y": 2, "action": "move"})


def test_rejects_missing_and_wrong_token(server):
    assert _raw_post(server.port, "status")[0] == 401
    assert _raw_post(server.port, "status", token="wrong")[0] == 401
    assert _raw_post(server.port, "status", token=server.token[:-1])[0] == 401
    assert server.calls == []  # rejected requests never reach a handler
    assert _raw_post(server.port, "status", token=server.token) == (200, {"stop": False, "user_active": True})


def test_bad_requests(server):
    assert _raw_post(server.port, "nope", token=server.token)[0] == 404
    assert _raw_post(server.port, "status", body=b"[1,2]", token=server.token)[0] == 400
    assert _raw_post(server.port, "status", body=b"{bad", token=server.token)[0] == 400
    assert _raw_post(server.port, "boom", token=server.token)[0] == 500
    # still serving after a handler crash
    assert _raw_post(server.port, "clear", token=server.token)[0] == 200


def test_stop_removes_runtime(data_dir):
    srv = ipc.ControlServer({"status": lambda p: {"stop": False, "user_active": False}})
    srv.start()
    assert (data_dir / "runtime.json").exists()
    srv.stop()
    assert not (data_dir / "runtime.json").exists()


def test_not_connected_degrades():
    c = ipc.AppClient.connect()
    assert not c.connected
    for name in ("pointer", "caption", "clear", "state"):
        assert c.call(name, {})["ok"] is True
    assert c.call("annotate", {})["ok"] is True
    assert c.call("status", {}) == {"stop": False, "user_active": False}
    assert c.call("confirm", {"summary": "x"}) == {"allowed": False}


def test_stale_runtime_degrades(data_dir):
    srv = ipc.ControlServer({"status": lambda p: {"stop": True, "user_active": False}})
    srv.start()
    info = (data_dir / "runtime.json").read_text()
    srv.stop()
    (data_dir / "runtime.json").write_text(info)  # app crashed and left the file behind
    c = ipc.AppClient.connect()
    assert c.connected
    assert c.call("status", {}) == {"stop": False, "user_active": False}
    assert c.call("confirm", {"summary": "x"}) == {"allowed": False}
    assert not c.connected


def test_blocking_confirm_does_not_block_status(data_dir):
    gate = threading.Event()

    def confirm(p):
        gate.wait(5)
        return {"allowed": True}

    srv = ipc.ControlServer({"confirm": confirm, "status": lambda p: {"stop": True, "user_active": False}})
    srv.start()
    try:
        c = ipc.AppClient.connect()
        out = {}
        t = threading.Thread(target=lambda: out.update(c.call("confirm", {"summary": "s"}, timeout=10)))
        t.start()
        assert c.call("status", {}, timeout=2)["stop"] is True
        gate.set()
        t.join(5)
        assert out == {"allowed": True}
    finally:
        srv.stop()
