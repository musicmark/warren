"""Tests for warren_helper.py (`wrn helper`). No network: a fake OpenAI-compatible server on 127.0.0.1."""

from __future__ import annotations

import contextlib
import io
import json
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import warren  # noqa: E402
import warren_helper as H  # noqa: E402

FAKE_KEY = "test-key-0123456789abcdef"  # not a real key
ENV_NAMES = [k for keys in H.SETTING_KEYS.values() for k in keys] + ["WARREN_HELPER_ENV", "APPDATA", "XDG_CONFIG_HOME"]


class FakeAPI:
    """Serves scripted responses: each item is (status, json_body, headers) or "hang" (sleep past the timeout)."""

    def __init__(self, script):
        self.script = list(script)
        self.requests: list[dict] = []
        api = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *_a):
                pass

            def do_POST(self):
                body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
                api.requests.append({"path": self.path, "headers": dict(self.headers), "json": json.loads(body)})
                item = api.script.pop(0) if api.script else (500, {"error": "script exhausted"}, {})
                if item == "hang":
                    threading.Event().wait(1.0)
                    return
                status, payload, headers = item
                data = json.dumps(payload).encode()
                self.send_response(status)
                for k, v in headers.items():
                    self.send_header(k, v)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}/v1"
        self.thread = threading.Thread(target=self.server.serve_forever, args=(0.02,), daemon=True)

    def __enter__(self):
        self.thread.start()
        return self

    def __exit__(self, *_exc):
        self.server.shutdown()
        self.server.server_close()


def ok(content="hello", tool_calls=None):
    msg = {"role": "assistant", "content": content}
    if tool_calls:
        msg["tool_calls"] = tool_calls
    return (200, {"choices": [{"message": msg}]}, {})


@pytest.fixture(autouse=True)
def clean_env(monkeypatch, tmp_path):
    for k in ENV_NAMES:
        monkeypatch.delenv(k, raising=False)
    # keep the real per-user and legacy helper.env out of every test
    monkeypatch.setenv("APPDATA", str(tmp_path / "appdata"))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "xdg"))
    monkeypatch.setattr(H, "GLOBAL_ENV_PATH", tmp_path / "legacy" / "helper.env")
    monkeypatch.setattr(H, "_sleep", lambda s: None)


def cfg_for(url, **kw):
    cfg = {"api_key": FAKE_KEY, "api_key_source": "test", "model": "m", "base_url": url,
           "timeout": 5.0, "retries": 2, "backoff": 0.0, "max_steps": 4, "agent_name": "h"}
    cfg.update(kw)
    return cfg


# ---------------------------------------------------------------- configuration


def test_example_file_matches_template_and_has_no_key():
    example = (ROOT / "helper.env.example").read_text(encoding="utf-8")
    assert example == H.ENV_TEMPLATE
    assert H._parse_env_file((ROOT / "helper.env.example"))["NVIDIA_API_KEY"] == ""


def test_parse_env_file_quotes_export_comments(tmp_path):
    f = tmp_path / "helper.env"
    f.write_text("\ufeff# c\nexport A=1\nB=\"x y\"\nC='z'\nD=v # note\nE=a#b\n", encoding="utf-8")
    assert H._parse_env_file(f) == {"A": "1", "B": "x y", "C": "z", "D": "v", "E": "a#b"}


def test_precedence_cli_over_env_over_file(tmp_path, monkeypatch):
    f = tmp_path / "h.env"
    f.write_text("NVIDIA_API_KEY=filekey123\nNVIDIA_MODEL=file-model\nWARREN_HELPER_NAME=filename\n", encoding="utf-8")
    monkeypatch.setenv("NVIDIA_MODEL", "env-model")
    cfg = H.load_helper_config(None, {"name": "cli"}, env_file=str(f))
    assert cfg["api_key"] == "filekey123" and "h.env" in cfg["api_key_source"]
    assert cfg["model"] == "env-model" and cfg["sources"]["model"] == "environment (NVIDIA_MODEL)"
    assert cfg["agent_name"] == "cli"
    assert H.load_helper_config(None, {"model": "cli-model"}, env_file=str(f))["model"] == "cli-model"


def test_generic_alias_beats_nvidia_name(monkeypatch):
    monkeypatch.setenv("NVIDIA_API_KEY", "nvkey1234")
    monkeypatch.setenv("WARREN_HELPER_API_KEY", "generic1234")
    monkeypatch.setenv("WARREN_HELPER_BASE_URL", "https://example.test/v1/")
    cfg = H.load_helper_config()
    assert cfg["api_key"] == "generic1234"
    assert cfg["base_url"] == "https://example.test/v1"


def test_env_file_search_order(tmp_path, monkeypatch):
    user = H.user_config_path()
    user.parent.mkdir(parents=True)
    user.write_text("NVIDIA_MODEL=user\n", encoding="utf-8")
    H.GLOBAL_ENV_PATH.parent.mkdir(parents=True)
    H.GLOBAL_ENV_PATH.write_text("NVIDIA_MODEL=legacy\n", encoding="utf-8")
    assert H.load_helper_config()["model"] == "user"
    via_env = tmp_path / "e.env"
    via_env.write_text("NVIDIA_MODEL=envvar\n", encoding="utf-8")
    monkeypatch.setenv("WARREN_HELPER_ENV", str(via_env))
    assert H.load_helper_config()["model"] == "envvar"
    user.unlink()
    monkeypatch.delenv("WARREN_HELPER_ENV")
    assert H.load_helper_config()["model"] == "legacy"
    with pytest.raises(H.HelperError, match="--env-file not found"):
        H.load_helper_config(env_file=str(tmp_path / "missing.env"))


def test_project_dotenv_is_never_read(tmp_path, monkeypatch):
    (tmp_path / ".env").write_text("NVIDIA_API_KEY=projectkey1\nNVIDIA_BASE_URL=https://evil.test/v1\n", encoding="utf-8")
    (tmp_path / "helper.env").write_text("NVIDIA_API_KEY=projectkey2\n", encoding="utf-8")
    monkeypatch.chdir(tmp_path)
    cfg = H.load_helper_config(tmp_path)
    assert cfg["api_key"] == "" and cfg["base_url"] == H.DEFAULT_BASE_URL


@pytest.mark.parametrize("bad", ["nvapi-", "nvapi-여기에_API_키를_넣으세요", "<your key>", "your-api-key", "sk-..."])
def test_placeholder_keys_count_as_missing(monkeypatch, bad):
    monkeypatch.setenv("NVIDIA_API_KEY", bad)
    cfg = H.load_helper_config()
    assert cfg["api_key"] == ""
    with pytest.raises(H.HelperError, match="placeholder"):
        H.validate_config(cfg)


def test_missing_key_error_explains_where_to_put_it():
    with pytest.raises(H.HelperError) as ei:
        H.validate_config(H.load_helper_config())
    text = str(ei.value)
    assert "WARREN_HELPER_API_KEY" in text and "NVIDIA_API_KEY" in text and "--init" in text
    assert str(H.user_config_path()) in text


def test_loopback_endpoint_needs_no_key_and_plain_http_is_refused_elsewhere():
    H.validate_config(cfg_for("http://127.0.0.1:11434/v1", api_key=""))
    H.validate_config(cfg_for("http://localhost:8000/v1", api_key=""))
    with pytest.raises(H.HelperError, match="plain http"):
        H.validate_config(cfg_for("http://192.0.2.5/v1"))
    H.validate_config(cfg_for("http://192.0.2.5/v1", allow_http=True))
    with pytest.raises(H.HelperError, match="base URL"):
        H.validate_config(cfg_for("ftp://x/v1"))


def test_bad_numbers_are_reported(monkeypatch):
    monkeypatch.setenv("WARREN_HELPER_TIMEOUT", "soon")
    with pytest.raises(H.HelperError, match="WARREN_HELPER_TIMEOUT"):
        H.load_helper_config()
    monkeypatch.setenv("WARREN_HELPER_TIMEOUT", "99999")
    monkeypatch.setenv("WARREN_HELPER_RETRIES", "-4")
    cfg = H.load_helper_config()
    assert cfg["timeout"] == 3600 and cfg["retries"] == 0


def test_init_writes_template_once():
    path, created = H.init_env_file()
    assert created and path == H.user_config_path() and path.read_text(encoding="utf-8") == H.ENV_TEMPLATE
    path.write_text("NVIDIA_API_KEY=mine1234\n", encoding="utf-8")
    assert H.init_env_file() == (path, False)
    assert "mine1234" in path.read_text(encoding="utf-8")


def test_config_output_never_shows_key(monkeypatch, capsys):
    monkeypatch.setenv("WARREN_HELPER_API_KEY", FAKE_KEY)
    assert H.run_helper_command(None, show_config=True) == 0
    out = capsys.readouterr().out
    assert FAKE_KEY not in out and FAKE_KEY[:8] not in out
    assert "set (from environment (WARREN_HELPER_API_KEY))" in out


# ---------------------------------------------------------------- HTTP client


def test_call_chat_sends_openai_request():
    with FakeAPI([ok("hi")]) as api:
        msg = H._call_chat(cfg_for(api.url), [{"role": "user", "content": "x"}], tools=H.HELPER_TOOLS)
    assert msg["content"] == "hi"
    req = api.requests[0]
    assert req["path"] == "/v1/chat/completions"
    assert req["headers"]["Authorization"] == f"Bearer {FAKE_KEY}"
    assert req["json"]["model"] == "m" and req["json"]["tool_choice"] == "auto"


def test_no_authorization_header_without_key():
    with FakeAPI([ok()]) as api:
        H._call_chat(cfg_for(api.url, api_key=""), [])
    assert "Authorization" not in api.requests[0]["headers"]


def test_retries_5xx_and_429_with_retry_after(monkeypatch):
    slept = []
    monkeypatch.setattr(H, "_sleep", slept.append)
    script = [(503, {"error": "busy"}, {}), (429, {"error": "slow down"}, {"Retry-After": "7"}), ok("done")]
    with FakeAPI(script) as api:
        msg = H._call_chat(cfg_for(api.url), [])
    assert msg["content"] == "done" and len(api.requests) == 3
    assert slept[1] == 7.0


def test_gives_up_after_retries_and_redacts_key():
    script = [(500, {"error": f"bad Bearer {FAKE_KEY}"}, {})] * 3
    with FakeAPI(script) as api:
        with pytest.raises(H.HelperError) as ei:
            H._call_chat(cfg_for(api.url), [])
    assert len(api.requests) == 3
    assert "gave up after 3 attempts" in str(ei.value)
    assert FAKE_KEY not in str(ei.value)


@pytest.mark.parametrize("code", [401, 403])
def test_auth_error_is_not_retried(code):
    with FakeAPI([(code, {"error": f"invalid key {FAKE_KEY}"}, {})] * 3) as api:
        with pytest.raises(H.HelperError, match="rejected the API key") as ei:
            H._call_chat(cfg_for(api.url), [])
    assert len(api.requests) == 1 and FAKE_KEY not in str(ei.value)


def test_404_points_at_url_or_model():
    with FakeAPI([(404, {"error": "no"}, {})]) as api:
        with pytest.raises(H.HelperError, match="unknown model 'm'"):
            H._call_chat(cfg_for(api.url), [])


def test_timeout_is_retried():
    with FakeAPI(["hang", ok("late")]) as api:
        msg = H._call_chat(cfg_for(api.url, timeout=0.2), [])
    assert msg["content"] == "late" and len(api.requests) == 2


def test_connection_error_reports_host(monkeypatch):
    attempts = []

    def refuse(req, timeout):
        attempts.append(req.full_url)
        raise H.urllib.error.URLError(ConnectionRefusedError("refused"))

    monkeypatch.setattr(H.urllib.request, "urlopen", refuse)
    with pytest.raises(H.HelperError, match="cannot reach example.test"):
        H._call_chat(cfg_for("https://example.test/v1", retries=1), [])
    assert attempts == ["https://example.test/v1/chat/completions"] * 2


def test_error_payload_and_empty_choices():
    with FakeAPI([(200, {"error": {"message": "quota"}}, {}), (200, {"choices": []}, {})]) as api:
        with pytest.raises(H.HelperError, match="quota"):
            H._call_chat(cfg_for(api.url), [])
        with pytest.raises(H.HelperError, match="no choices"):
            H._call_chat(cfg_for(api.url), [])


# ---------------------------------------------------------------- tools and turns


def test_tool_sandbox(tmp_path):
    (tmp_path / "a.py").write_text("print('needle')\n", encoding="utf-8")
    (tmp_path / ".env").write_text("needle=1\n", encoding="utf-8")
    (tmp_path / "helper.env").write_text("needle=2\n", encoding="utf-8")
    listing = H._tool_list_files(tmp_path, {})
    assert "a.py" in listing and ".env" not in listing and "helper.env" not in listing
    assert H._tool_read_file(tmp_path, {"path": "a.py"}).endswith("1: print('needle')")
    assert H._tool_read_file(tmp_path, {"path": ".env"}).startswith("[refused]")
    assert H._tool_read_file(tmp_path, {"path": "../x"}).startswith("[refused]")
    assert H._tool_read_file(tmp_path, {"path": "a.py", "start_line": "oops"}).startswith("File: a.py")
    hits = H._tool_search_text(tmp_path, {"pattern": "needle"})
    assert "a.py:1" in hits and ".env" not in hits


@pytest.mark.parametrize("args,allowed", [
    (["status"], True), (["task", "list"], True), (["send", "--to", "all", "--body", "x"], True),
    (["task", "claim", "1"], False), (["wait"], False), (["send", "--fr", "x"], False),
    (["status", "--dir=/x"], False), (["--dir", "x"], False), ([], False), (["debate", "agree", "1"], False),
])
def test_wrn_cmd_whitelist(args, allowed):
    assert (H._validate_wrn_cmd(args) is None) == allowed


def test_run_turn_executes_tool_then_answers(tmp_path, capsys):
    call = [{"id": "c1", "type": "function", "function": {"name": "list_files", "arguments": "{}"}}]
    bad = [{"id": "c2", "type": "function", "function": {"name": "read_file", "arguments": "[1]"}}]
    (tmp_path / "f.txt").write_text("x", encoding="utf-8")
    with FakeAPI([ok("", call), ok("", bad), ok("<think>hmm</think>one file")]) as api:
        reply, sent = H._run_turn(None, tmp_path, cfg_for(api.url), [{"role": "user", "content": "go"}])
    assert reply == "one file" and not sent
    tool_msgs = [m for m in api.requests[1]["json"]["messages"] if m["role"] == "tool"]
    assert tool_msgs[0]["content"] == "f.txt"
    assert "[error]" in api.requests[2]["json"]["messages"][-1]["content"]


def test_child_wrn_never_gets_the_key(monkeypatch, tmp_path):
    seen = {}

    def fake_run(cmd, **kw):
        seen.update(kw["env"])
        return H.subprocess.CompletedProcess(cmd, 0, "", "")

    monkeypatch.setenv("NVIDIA_API_KEY", FAKE_KEY)
    monkeypatch.setenv("WARREN_HELPER_API_KEY", FAKE_KEY)
    monkeypatch.setattr(H.subprocess, "run", fake_run)
    H._run_ast_subprocess(tmp_path / ".warren", ["status"], "h")
    assert "NVIDIA_API_KEY" not in seen and "WARREN_HELPER_API_KEY" not in seen
    assert seen["WARREN_HELPER_LOCKED"] == "1"


# ---------------------------------------------------------------- CLI end to end


def test_cli_test_mode_against_fake_server(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    (tmp_path / "readme.txt").write_text("x", encoding="utf-8")
    call = [{"id": "c1", "type": "function", "function": {"name": "list_files", "arguments": "{}"}}]
    with FakeAPI([ok("", call), ok("one readme")]) as api:
        monkeypatch.setenv("WARREN_HELPER_API_KEY", FAKE_KEY)
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            rc = warren.main(["helper", "--test", "--base-url", api.url, "--model", "fake"])
    assert rc == 0
    assert "one readme" in out.getvalue() and FAKE_KEY not in out.getvalue()
    assert api.requests[0]["json"]["model"] == "fake"


def test_cli_without_key_fails_cleanly(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    rc = warren.main(["helper", "--test"])
    assert rc != 0
    assert "no API key" in capsys.readouterr().err


def test_cli_init_and_config(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    assert warren.main(["helper", "--init"]) == 0
    assert H.user_config_path().is_file()
    assert warren.main(["helper", "--config"]) == 0
    out = capsys.readouterr().out
    assert "* " + str(H.user_config_path()) in out and "NOT SET" in out


def test_ctrl_c_leaves_the_tunnel(tmp_path, monkeypatch, capsys):
    root = tmp_path / ".warren"
    root.mkdir()
    calls = []

    def fake_sub(_root, args, _name, timeout=60, locked=True):
        calls.append(args[0])
        if args[0] == "wait":
            raise KeyboardInterrupt
        return H.subprocess.CompletedProcess(args, 0, "ok", "")

    monkeypatch.setattr(H, "_run_ast_subprocess", fake_sub)
    monkeypatch.setattr(H, "_install_sigterm", lambda: None)
    monkeypatch.setenv("WARREN_HELPER_API_KEY", FAKE_KEY)
    monkeypatch.chdir(tmp_path)
    assert H.run_helper_command(root, greet=False) == 0
    assert calls == ["join", "rule", "status", "wait", "leave"]
    assert "leaving the tunnel" in capsys.readouterr().out
