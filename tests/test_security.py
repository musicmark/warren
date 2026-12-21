"""Security regression tests (task #3): dashboard, MCP, git argument injection, hook-install, redaction."""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
SCRIPT = ROOT / "warren.py"
CLEAN_ENV = {
    **{k: v for k, v in os.environ.items() if not k.startswith(("AST_", "WARREN_", "CLAUDE_CODE_SESSION_ID", "ANTIGRAVITY_"))},
    "PYTHONUTF8": "1",
    "WARREN_NO_WATCH": "1",
}


def wrn(cwd: Path, *args: str, input_text: str | None = None, timeout: float = 15,
        env: dict | None = None) -> subprocess.CompletedProcess[str]:
    return subprocess.run([sys.executable, str(SCRIPT), *args], cwd=cwd, input=input_text,
                          capture_output=True, text=True, encoding="utf-8", errors="replace",
                          check=False, timeout=timeout, env={**CLEAN_ENV, **(env or {})})


@pytest.fixture()
def proj(tmp_path: Path) -> Path:
    assert wrn(tmp_path, "setup").returncode == 0
    for name in ("claude", "gemini"):
        assert wrn(tmp_path, "join", name, "--kind", name).returncode == 0
    return tmp_path


def box(proj: Path, agent: str) -> list[dict]:
    return [json.loads(p.read_text(encoding="utf-8")) for p in sorted((proj / ".warren" / "mail" / agent).glob("*.json"))]

def test_dashboard_security_headers_origin_and_host(proj: Path) -> None:
    import http.client
    import urllib.parse
    srv = subprocess.Popen([sys.executable, str(SCRIPT), "serve", "--port", "0"], cwd=proj, env=CLEAN_ENV,
                           stdout=subprocess.PIPE, text=True, encoding="utf-8", errors="replace")
    try:
        url = srv.stdout.readline().split()[2]
        base, token = url.split("/?t=")
        port = int(base.rsplit(":", 1)[1])

        def req(method: str, path: str, body: bytes | None = None, headers: dict | None = None):
            c = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
            c.request(method, path, body=body, headers=headers or {})
            r = c.getresponse()
            return r.status, dict(r.getheaders()), r.read().decode("utf-8", "replace")

        st, h, page = req("GET", f"/?t={token}")
        assert st == 200 and h["X-Content-Type-Options"] == "nosniff" and "frame-ancestors 'none'" in h["Content-Security-Policy"]
        nonce = h["Content-Security-Policy"].split("'nonce-")[1].split("'")[0]
        assert f'<script nonce="{nonce}">' in page and "<script>" not in page
        assert req("GET", f"/api?t={token}", headers={"Host": "evil.example:80"})[0] == 403  # DNS rebinding
        assert req("GET", "/api?t=%ED%95%9C")[0] == 403  # non-ASCII token: 403, not a crash
        form = urllib.parse.urlencode({"t": token, "body": "csrf"}).encode()
        ctype = {"Content-Type": "application/x-www-form-urlencoded"}
        assert req("POST", "/say", form, {**ctype, "Origin": "https://evil.example"})[0] == 403
        assert req("POST", "/say", form, {**ctype, "Origin": f"http://127.0.0.1:{port}"})[0] == 200
        assert not any(m["body"] == "csrf" for m in box(proj, "claude")[:-1]) and box(proj, "claude")[-1]["body"] == "csrf"
    finally:
        srv.kill()


def test_mcp_refuses_dangerous_commands_and_bad_input(proj: Path) -> None:
    reqs = [[1, ["shell"]], [2, ["helper"]], [3, ["hook-install"]], [4, "status"],
            [5, ["say", "--body", "as user"]], [6, ["send", "--from", "user", "--to", "claude", "--body", "x"]]]
    lines = ["[1,2]", "not json"] + [json.dumps({"jsonrpc": "2.0", "id": i, "method": "tools/call",
                                                 "params": {"name": "warren", "arguments": {"args": a}}}) for i, a in reqs]
    r = wrn(proj, "mcp", input_text="\n".join(lines) + "\n")
    out = {o["id"]: o["result"] for o in map(json.loads, r.stdout.splitlines())}
    assert sorted(out) == [1, 2, 3, 4, 5, 6] and all(v["isError"] for v in out.values())
    assert not any(m["from"] == "user" for m in box(proj, "claude"))


def test_option_like_git_refs_are_rejected(proj: Path) -> None:
    r = wrn(proj, "review", "request", "--from", "claude", "--to", "gemini", "--commit=--output=x", "--body", "b")
    assert r.returncode != 0 and "invalid --commit" in r.stdout + r.stderr


def test_hook_install_never_clobbers_unparseable_or_foreign_files(tmp_path: Path) -> None:
    settings = tmp_path / "settings.json"
    original = '{\n  // a JSONC comment\n  "theme": "dark"\n}\n'
    settings.write_text(original, encoding="utf-8")
    r = wrn(tmp_path, "hook-install", "--settings", str(settings))
    assert r.returncode != 0 and "untouched" in r.stdout + r.stderr and "Traceback" not in r.stderr
    assert settings.read_text(encoding="utf-8") == original and not (tmp_path / "settings.json.bak-warren").exists()
    settings.write_text('{"hooks": []}', encoding="utf-8")
    assert wrn(tmp_path, "hook-install", "--settings", str(settings)).returncode != 0
    bom = tmp_path / "bom.json"
    bom.write_bytes(b'\xef\xbb\xbf{"theme": "auto"}')
    assert wrn(tmp_path, "hook-install", "--settings", str(bom)).returncode == 0
    assert json.loads(bom.read_text(encoding="utf-8"))["theme"] == "auto"
    foreign = tmp_path / "mine.json"
    foreign.write_text('{"not": "warren"}', encoding="utf-8")
    assert wrn(tmp_path, "hook-install", "--kind", "kiro", "--remove", "--settings", str(foreign)).returncode == 0
    assert foreign.exists()


def test_redaction_happens_before_clipping() -> None:
    import importlib.util
    spec = importlib.util.spec_from_file_location("warren_act_sec", SCRIPT.parent / "warren_activity.py")
    act = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(act)
    key = "sk-ant-api03-" + "Z" * 40
    cmd = "x" * (act.SUMMARY_MAX - 12) + " " + key  # clipping first would keep "sk-ant-api" and miss the pattern
    s = act._summary("shell", "Bash", {"command": cmd}, [])
    assert "sk-ant" not in s
