"""Dashboard / app HTTP handlers, served in-process on an ephemeral port (security headers: test_security.py)."""
from __future__ import annotations

import http.client
import json
import threading
import urllib.parse
from pathlib import Path

import pytest

from wrnlib import box, sibling, warren_module, wrn


class Client:
    def __init__(self, url: str) -> None:
        base, self.token = url.split("/?t=")
        self.port = int(base.rsplit(":", 1)[1])

    def req(self, method: str, path: str, body: bytes | None = None, headers: dict | None = None):
        c = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        try:
            c.request(method, path, body=body, headers=headers or {})
            r = c.getresponse()
            return r.status, r.read().decode("utf-8", "replace")
        finally:
            c.close()

    def get(self, path: str, token: str | None = None):
        sep = "&" if "?" in path else "?"
        return self.req("GET", f"{path}{sep}t={self.token if token is None else token}")

    def post(self, path: str, **form: str):
        form.setdefault("t", self.token)
        return self.req("POST", path, urllib.parse.urlencode(form).encode(),
                        {"Content-Type": "application/x-www-form-urlencoded"})


@pytest.fixture()
def dash(proj: Path):
    w = warren_module()
    srv, url = w._make_server(proj / ".warren", 0)
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    try:
        yield Client(url)
    finally:
        srv.shutdown()
        srv.server_close()


def test_server_binds_loopback_only(proj: Path) -> None:
    srv, url = warren_module()._make_server(proj / ".warren", 0)
    try:
        assert srv.server_address[0] == "127.0.0.1" and url.startswith("http://127.0.0.1:")
        assert len(url.split("/?t=")[1]) >= 16
    finally:
        srv.server_close()


def test_every_get_route_needs_the_token(dash: Client) -> None:
    for path in ("/", "/classic", "/api", "/api/state", "/api/activity", "/nope"):
        assert dash.get(path, token="wrong")[0] == 403, path
        assert dash.req("GET", path)[0] == 403, path


def test_get_routes(dash: Client, proj: Path) -> None:
    st, page = dash.get("/")
    assert st == 200 and "<title>Warren</title>" in page
    st, classic = dash.get("/classic")
    assert st == 200 and "<html" in classic
    st, body = dash.get("/api")
    data = json.loads(body)
    assert st == 200 and set(data["agents"]) == {"claude", "gemini", "codex"} and "agents:" in data["status"]
    assert dash.get("/missing")[0] == 404


def test_activity_route_clamps_n_and_filters(dash: Client, proj: Path) -> None:
    act = sibling("warren_activity")
    for i in range(3):
        act.append(proj / ".warren", {"ts": act._ts(), "agent": "codex" if i else "gemini", "tool": "shell",
                                      "source": "hook", "summary": f"cmd{i}"})
    for q in ("n=abc", "n=-5", "n=999999", "agent=codex", ""):
        st, body = dash.get(f"/api/activity?{q}")
        assert st == 200, q
        json.loads(body)
    recs = json.loads(dash.get("/api/activity?agent=codex")[1])["records"]
    assert {r["summary"] for r in recs} == {"cmd1", "cmd2"}
    assert len(json.loads(dash.get("/api/activity?n=1")[1])["records"]) == 1


def test_say_reaches_every_agent(dash: Client, proj: Path) -> None:
    st, _ = dash.post("/say", body="hello all")
    assert st == 200
    for a in ("claude", "gemini", "codex"):
        assert any(m["body"] == "hello all" and m["from"] == "user" for m in box(proj, a)), a


def test_post_validation(dash: Client) -> None:
    assert dash.post("/say", body="   ")[0] == 400
    assert dash.post("/say", body="x", t="wrong")[0] == 403
    assert dash.post("/elsewhere", body="x")[0] == 403
    assert dash.req("POST", "/say", b"", {"Content-Length": "abc"})[0] == 400
    big = urllib.parse.urlencode({"t": dash.token, "body": "x" * 100_001}).encode()
    assert dash.req("POST", "/say", big, {"Content-Type": "application/x-www-form-urlencoded"})[0] == 413


def test_app_send_read_and_state(dash: Client, proj: Path) -> None:
    wrn(proj, "send", "--from", "codex", "--to", "user", "--body", "need input")
    wrn(proj, "task", "add", "Ship it", "--from", "claude", "--priority", "high")
    st = json.loads(dash.get("/api/state")[1])
    assert st["inbox"] and st["tasks"][0]["title"] == "Ship it"
    assert dash.post("/api/send", to="nobody", body="x")[0] == 400
    assert dash.post("/api/send", to="gemini", body="just you")[0] == 200
    assert any(m["body"] == "just you" for m in box(proj, "gemini"))
    assert not any(m["body"] == "just you" for m in box(proj, "claude"))
    assert dash.post("/api/read")[0] == 200
    assert json.loads(dash.get("/api/state")[1])["inbox"] == []


def test_app_state_is_safe_on_an_empty_tunnel(tmp_path: Path) -> None:
    assert wrn(tmp_path, "setup").returncode == 0
    st = sibling("warren_app").state(tmp_path / ".warren")
    assert st["agents"] == [] and st["inbox"] == [] and json.dumps(st, ensure_ascii=False)
