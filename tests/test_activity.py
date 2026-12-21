"""warren_activity: hook payload parsing, redaction, the activity log, `wrn shell` and the watcher."""
from __future__ import annotations

import json
import os
import time
from pathlib import Path

import pytest

from wrnlib import git_repo, sibling, wrn


@pytest.fixture()
def act():
    return sibling("warren_activity")


@pytest.mark.parametrize("raw,tool", [
    ("Bash", "shell"), ("run_shell_command", "shell"), ("run_terminal_cmd", "shell"), ("SomethingCommand", "shell"),
    ("Edit", "edit"), ("MultiEdit", "edit"), ("apply_patch", "edit"), ("str_replace_editor", "edit"),
    ("Write", "write"), ("write_file", "write"), ("create_file", "write"),
    ("Read", "read"), ("view_file", "read"), ("Grep", "search"), ("Glob", "search"), ("codebase_search", "search"),
    ("mcp__github__create_issue", "mcp"), ("TodoWrite", "other"), ("WebFetch", "other"), ("", "other"), (None, "other"),
])
def test_norm_tool_groups_tool_names(act, raw, tool) -> None:
    assert act.norm_tool(raw) == tool


def test_parse_event_reads_each_agents_shape(act, tmp_path: Path) -> None:
    claude = act.parse_event({"hook_event_name": "PreToolUse", "session_id": "s", "cwd": str(tmp_path),
                              "tool_name": "Edit", "tool_input": {"file_path": "a.py"}, "tool_use_id": "t1"}, "claude", None)
    assert (claude["phase"], claude["tool"], claude["session"], claude["id"]) == ("pre", "edit", "s", "t1")
    agy = act.parse_event({"hookEventName": "PostToolUse", "conversationId": "c", "cwd": str(tmp_path),
                           "toolCall": {"name": "run_command", "args": {"CommandLine": "ls"}}}, "agy", None)
    assert (agy["phase"], agy["tool"], agy["session"]) == ("post", "shell", "c")
    copilot = act.parse_event({"sessionId": "p", "cwd": str(tmp_path), "toolName": "edit",
                               "toolArgs": json.dumps({"path": "b.py"})}, "copilot", "post")
    assert copilot["phase"] == "post" and copilot["input"] == {"path": "b.py"}  # JSON string decoded
    cursor = act.parse_event({"hook_event_name": "beforeShellExecution", "command": "make",
                              "workspace_roots": [str(tmp_path)]}, "cursor", None)
    assert cursor["tool"] == "shell" and cursor["input"] == {"command": "make"} and cursor["cwd"] == str(tmp_path)


def test_patch_and_list_inputs_name_their_files(act) -> None:
    patch = "*** Begin Patch\n*** Update File: a.py\n*** Move to: b.py\n*** Add File: c.py\n*** End Patch"
    assert sorted(act._raw_files({"command": patch})) == ["a.py", "b.py", "c.py"]
    assert act._raw_files({"paths": ["x", "y"], "files": [{"path": "z"}]}) == ["x", "y", "z"]
    assert act._raw_files({"file_path": "multi\nline"}) == []


@pytest.mark.parametrize("secret", [
    "sk-ant-api03-abcdefghijklmnop", "nvapi-abcdefghijkl", "ghp_abcdefghijklmnopqrst", "Bearer abcdefghijklmnop",
    "password=hunter2xyz", "api_key: abcdef123456",
    "-----BEGIN RSA PRIVATE KEY-----\nMIIabc\n-----END RSA PRIVATE KEY-----",
])
def test_redact_hides_secrets(act, secret: str) -> None:
    out = act.redact(f"run {secret} now")
    tail = secret.split()[-1].split("=")[-1].split(":")[-1].strip()
    assert tail[-6:] not in out and out.startswith("run "), out


def test_redact_keeps_ordinary_text(act) -> None:
    text = "pytest -q tests/test_x.py --maxfail=1"
    assert act.redact(text) == text


def test_exit_code_variants(act) -> None:
    assert act._exit_code({"exit_code": 3}) == 3
    assert act._exit_code({"exitCode": 0}) == 0
    assert act._exit_code({"success": False}) == 1
    assert act._exit_code({"exit": True}) is None  # bools are not exit codes
    assert act._exit_code("text") is None


def test_read_filters_skips_corrupt_lines_and_prunes(act, proj: Path) -> None:
    root = proj / ".warren"
    act.append(root, {"ts": "2020-01-01T00:00:00Z", "agent": "codex", "tool": "shell", "source": "hook", "summary": "old"})
    act.append(root, {"ts": act._ts(), "agent": "codex", "tool": "read", "source": "hook", "summary": "new"})
    act.append(root, {"ts": act._ts(), "agent": "x?", "tool": "edit", "source": "watch", "summary": "guess"})
    with open(root / "activity" / "codex.jsonl", "a", encoding="utf-8") as fh:
        fh.write("{broken\n[1, 2]\n")
    assert [r["summary"] for r in act.read(root, agent="codex")] == ["old", "new"]
    assert [r["summary"] for r in act.read(root, tool="read")] == ["new"]
    assert [r["summary"] for r in act.read(root, source="watch")] == ["guess"]
    assert [r["summary"] for r in act.read(root, agent="unknown")] == ["guess"]
    assert len(act.read(root, n=1)) == 1
    assert act.prune(root, 30) >= 1  # the 2020 record (and the broken lines) go
    assert "old" not in json.dumps(act.read(root))
    assert isinstance(act.fmt(act.read(root)[0]), str)


def test_activity_cli_json_and_agent_filter(proj: Path) -> None:
    assert wrn(proj, "activity", "--json").returncode == 0
    wrn(proj, "hook", "--kind", "codex", input_text=json.dumps(
        {"hook_event_name": "PostToolUse", "cwd": str(proj), "tool_name": "Bash", "tool_input": {"command": "ls"}}))
    recs = [json.loads(line) for line in wrn(proj, "activity", "--json").stdout.splitlines()]
    assert recs and recs[0]["agent"] == "codex" and recs[0]["tool"] == "shell"
    assert "ls" not in wrn(proj, "activity", "--agent", "gemini").stdout


def test_api_and_status_lines(act, proj: Path) -> None:
    root = proj / ".warren"
    act.append(root, {"ts": act._ts(), "agent": "claude", "tool": "edit", "source": "hook", "phase": "post",
                      "files": ["a.py"], "summary": "a.py"})
    data = act.api(root)
    assert isinstance(data, dict) and json.dumps(data)
    assert any("a.py" in json.dumps(v) for v in data.values())
    assert all(isinstance(x, str) for x in act.status_lines(root))


# ── wrn shell ────────────────────────────────────────────────────────────────

SHELL = "cmd" if os.name == "nt" else "sh"


def test_shell_runs_file_in_cwd_without_tunnel(tmp_path: Path) -> None:
    work = tmp_path / "work"
    work.mkdir()
    script = tmp_path / ("s.cmd" if os.name == "nt" else "s.sh")
    script.write_text("@echo off\r\ncd\r\n" if os.name == "nt" else "pwd\n", encoding="utf-8")
    r = wrn(tmp_path, "shell", "--shell", SHELL, "--file", str(script), "--cwd", str(work))
    assert r.returncode == 0, r.stderr
    assert Path(r.stdout.strip()).resolve() == work.resolve()
    assert not (tmp_path / ".warren").exists()  # no tunnel: nothing recorded, nothing created
    assert wrn(tmp_path, "shell", "--file", str(tmp_path / "missing.sh")).returncode == 2


def test_shell_passes_exit_code_and_agent_env(proj: Path) -> None:
    script = "echo %WARREN_AGENT%\r\nexit /b 7\r\n" if os.name == "nt" else 'echo "$WARREN_AGENT"\nexit 7\n'
    r = wrn(proj, "shell", "--for", "gemini", "--shell", SHELL, input_text=script)
    assert r.returncode == 7 and "gemini" in r.stdout


# ── watcher ──────────────────────────────────────────────────────────────────

def test_watch_start_status_stop(proj: Path) -> None:
    git_repo(proj)
    assert "stopped" in wrn(proj, "watch", "status").stdout
    assert wrn(proj, "watch", "stop").stdout.strip().endswith("not running")
    try:
        r = wrn(proj, "watch", "start")
        assert r.returncode == 0 and ("started" in r.stdout or "starting" in r.stdout), r.stdout + r.stderr
        deadline = time.time() + 10
        while "running" not in wrn(proj, "watch", "status").stdout and time.time() < deadline:
            time.sleep(0.1)
        assert "running" in wrn(proj, "watch", "status").stdout
        assert "already running" in wrn(proj, "watch", "start").stdout
    finally:
        wrn(proj, "watch", "stop")
    deadline = time.time() + 10
    while "running" in wrn(proj, "watch", "status").stdout and time.time() < deadline:
        time.sleep(0.1)
    assert "stopped" in wrn(proj, "watch", "status").stdout


def test_join_does_not_start_watcher_when_disabled(act, proj: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    started: list[Path] = []
    monkeypatch.setattr(act, "spawn_watch", lambda root: started.append(root) or True)
    monkeypatch.delenv("WARREN_NO_WATCH")
    (proj / ".warren" / "config.json").write_text(json.dumps({"watch": False}), encoding="utf-8")
    assert wrn(proj, "join", "kiro", "--kind", "kiro").returncode == 0
    assert started == []


def test_snapshot_diff_sees_new_changed_and_deleted_files(act, tmp_path: Path) -> None:
    (tmp_path / "a.txt").write_text("1", encoding="utf-8")
    (tmp_path / "gone.txt").write_text("1", encoding="utf-8")
    (tmp_path / "node_modules").mkdir()
    (tmp_path / "node_modules" / "x.js").write_text("1", encoding="utf-8")
    before, _ = act._snapshot(tmp_path)
    assert "node_modules/x.js" not in before
    time.sleep(0.05)
    (tmp_path / "a.txt").write_text("22", encoding="utf-8")
    (tmp_path / "gone.txt").unlink()
    (tmp_path / "new.txt").write_text("1", encoding="utf-8")
    after, _ = act._snapshot(tmp_path)
    assert sorted(act._diff(before, after, tmp_path, False)) == ["a.txt", "gone.txt", "new.txt"]
