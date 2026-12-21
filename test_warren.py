"""Tests for Warren (wrn, formerly ast). Run: python3 -m pytest -q test_warren.py"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parent / "warren.py"


CLEAN_ENV = {
    **{k: v for k, v in os.environ.items() if not k.startswith(("AST_", "WARREN_", "CLAUDE_CODE_SESSION_ID", "ANTIGRAVITY_"))},
    "PYTHONUTF8": "1",
    "WARREN_NO_WATCH": "1",  # `join` would otherwise start a background file watcher per test project
    "WARREN_LANG": "ko",  # the older assertions check Korean output; language tests pass WARREN_LANG themselves
}


def wrn(cwd: Path, *args: str, input_text: str | None = None, timeout: float = 15,
        env: dict | None = None) -> subprocess.CompletedProcess[str]:
    return subprocess.run([sys.executable, str(SCRIPT), *args], cwd=cwd, input=input_text,
                          capture_output=True, text=True, encoding="utf-8", errors="replace",
                          check=False, timeout=timeout, env={**CLEAN_ENV, **(env or {})})


@pytest.fixture()
def proj(tmp_path: Path) -> Path:
    assert wrn(tmp_path, "setup").returncode == 0
    for name, kind in (("claude", "claude"), ("gemini", "gemini"), ("codex", "codex")):
        assert wrn(tmp_path, "join", name, "--kind", kind, "--role", f"{name} role").returncode == 0
    return tmp_path


def box(proj: Path, agent: str) -> list[dict]:
    return [json.loads(p.read_text(encoding="utf-8")) for p in sorted((proj / ".warren" / "mail" / agent).glob("*.json"))]


def test_no_tunnel_and_unregistered_are_rejected(tmp_path: Path, proj: Path) -> None:
    other = tmp_path / "elsewhere"
    other.mkdir()
    assert wrn(Path("/"), "status").returncode == 2
    r = wrn(proj, "send", "--from", "nobody", "--to", "claude", "--body", "x")
    assert r.returncode == 2 and "not registered" in r.stderr
    assert wrn(proj, "join", "../evil").returncode == 2  # name becomes a path: validated


def test_join_notifies_others_and_subdir_discovery(proj: Path) -> None:
    sub = proj / "a" / "b"
    sub.mkdir(parents=True)
    assert "claude" in wrn(sub, "agents").stdout
    assert any("codex(codex) 합류" in m["body"] for m in box(proj, "claude"))


def test_send_to_many_and_all_wait_reads_all_unread_in_order(proj: Path) -> None:
    for m in ("first", "second"):
        assert wrn(proj, "send", "--from", "claude", "--to", "all", "--body", m).returncode == 0
    r = wrn(proj, "wait", "--for", "gemini", "--timeout", "2")
    assert r.returncode == 0 and r.stdout.index("first") < r.stdout.index("second")
    assert wrn(proj, "wait", "--for", "gemini", "--timeout", "0.3").returncode == 124  # all read now
    assert wrn(proj, "send", "--from", "gemini", "--to", "claude,codex", "--body", "hey").returncode == 0
    assert "hey" in wrn(proj, "wait", "--for", "codex", "--timeout", "2").stdout
    assert wrn(proj, "send", "--from", "codex", "--to", "user", "--body", "질문 있어요").returncode == 0
    assert "질문 있어요" in wrn(proj, "wait", "--for", "user", "--timeout", "2").stdout
    assert "질문 있어요" in (proj / ".warren" / "transcript.md").read_text(encoding="utf-8")


def test_wait_wakes_on_concurrent_send(proj: Path) -> None:
    wrn(proj, "wait", "--for", "claude", "--timeout", "0.2")  # drain join notices
    threading.Timer(0.5, lambda: wrn(proj, "send", "--from", "gemini", "--to", "claude", "--body", "late")).start()
    r = wrn(proj, "wait", "--for", "claude", "--timeout", "5")
    assert r.returncode == 0 and "late" in r.stdout


def test_rule2_pings_watched_agent_then_aborts(proj: Path) -> None:
    wrn(proj, "wait", "--for", "claude", "--timeout", "0.2")
    r = wrn(proj, "wait", "--for", "claude", "--watch", "gemini", "--heartbeat-sec", "0.4", "--poll", "0.05")
    assert r.returncode == 125
    assert box(proj, "gemini")[-1]["kind"] == "ping"
    assert wrn(proj, "wait", "--for", "claude", "--rule2").returncode == 2  # needs --watch


def test_say_and_floor_queue_one_speaker_at_a_time(proj: Path) -> None:
    for a in ("claude", "gemini", "codex"):
        wrn(proj, "wait", "--for", a, "--timeout", "0.2")
    assert wrn(proj, "say", "다들 의견 줘").returncode == 0
    for a in ("claude", "gemini", "codex"):
        assert "[user] user" in wrn(proj, "wait", "--for", a, "--timeout", "2").stdout

    procs = {a: subprocess.Popen([sys.executable, str(SCRIPT), "floor", "request", "--for", a, "--timeout", "10"],
                                 cwd=proj, env=CLEAN_ENV, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                 text=True, encoding="utf-8", errors="replace")
             for a in ("claude", "gemini", "codex")}
    time.sleep(0.8)
    queue = json.loads((proj / ".warren" / "floor.json").read_text(encoding="utf-8"))["queue"]
    assert sorted(queue) == ["claude", "codex", "gemini"]
    head, second, third = queue
    assert procs[head].wait(timeout=5) == 0
    assert procs[second].poll() is None and procs[third].poll() is None
    wrn(proj, "send", "--from", head, "--to", "all", "--body", f"{head} 의견")
    wrn(proj, "floor", "done", "--for", head)
    out, _ = procs[second].communicate(timeout=5)
    assert procs[second].returncode == 0 and f"{head} 의견" in out  # sees earlier speech when granted
    assert procs[third].poll() is None
    wrn(proj, "say", "새 주제")  # reset kicks the waiting one out of the queue
    assert procs[third].wait(timeout=5) == 3


def test_task_board_claim_is_exclusive_and_notifies(proj: Path) -> None:
    assert wrn(proj, "task", "add", "API 만들기", "--from", "claude", "--body", "POST /x").returncode == 0
    assert any(m["kind"] == "task" for m in box(proj, "gemini"))
    results = []
    ts = [threading.Thread(target=lambda a=a: results.append(wrn(proj, "task", "claim", "1", "--for", a).returncode))
          for a in ("gemini", "codex")]
    [t.start() for t in ts]
    [t.join() for t in ts]
    assert sorted(results) == [0, 3]
    owner = json.loads((proj / ".warren" / "tasks" / "1.json").read_text(encoding="utf-8"))["owner"]
    assert wrn(proj, "task", "update", "1", "--from", owner, "--status", "done", "--note", "끝").returncode == 0
    assert "done" in wrn(proj, "task", "list", "--status", "done").stdout
    assert "끝" in wrn(proj, "task", "show", "1").stdout
    assert any("끝" in m["body"] for m in box(proj, "claude"))
    assert wrn(proj, "task", "claim", "1", "--for", "claude").returncode == 3


def test_forum_ask_answer_resolve(proj: Path) -> None:
    assert wrn(proj, "ask", "DB 뭐 씀?", "--from", "gemini", "--body", "sqlite vs pg").returncode == 0
    assert any(m["kind"] == "question" for m in box(proj, "codex"))
    assert wrn(proj, "answer", "1", "--from", "claude", "--body", "sqlite").returncode == 0
    assert any(m["kind"] == "answer" and "sqlite" in m["body"] for m in box(proj, "gemini"))
    assert "open" in wrn(proj, "forum", "--open").stdout
    assert wrn(proj, "resolve", "1", "--from", "gemini", "--accept", "2").returncode == 2
    assert wrn(proj, "resolve", "1", "--from", "gemini", "--accept", "1").returncode == 0
    assert "채택" in wrn(proj, "thread", "1").stdout
    assert wrn(proj, "forum", "--open").stdout == ""


def test_file_locks_all_or_nothing_and_leave_cleans_up(proj: Path) -> None:
    assert wrn(proj, "lock", "add", "src/a.py", "src/b.py", "--for", "claude").returncode == 0
    r = wrn(proj / ".warren", "lock", "add", "../src/c.py", "../src/a.py", "--for", "gemini")  # same file, other cwd
    assert r.returncode == 3 and "src/a.py (claude)" in r.stderr
    assert "src/c.py" not in wrn(proj, "lock", "list").stdout
    assert wrn(proj, "lock", "release", "src/a.py", "--for", "gemini").returncode == 3
    wrn(proj, "task", "add", "t", "--from", "gemini", "--assign", "claude")
    assert wrn(proj, "leave", "--for", "claude").returncode == 0
    assert wrn(proj, "lock", "list").stdout == ""
    assert json.loads((proj / ".warren" / "tasks" / "1.json").read_text(encoding="utf-8"))["status"] == "open"
    assert "claude" not in wrn(proj, "agents").stdout


def test_progress_permanent_and_filtered(proj: Path) -> None:
    def prog(a: str, task: str, body: str) -> None:
        assert wrn(proj, "progress", "--from", a, "--task", task, "--body", body).returncode == 0
    prog("claude", "R1", "one")
    prog("codex", "R2", "two")
    assert "two" in wrn(proj, "progress-log", "--from", "codex").stdout
    assert "one" not in wrn(proj, "progress-log", "--from", "codex").stdout
    assert not box(proj, "gemini") or all(m["kind"] != "progress" for m in box(proj, "gemini"))


def test_setup_imports_cgt_history_and_rule_personalises(tmp_path: Path) -> None:
    (tmp_path / ".cgt" / "inbox").mkdir(parents=True)
    (tmp_path / ".cgt" / "PROGRESS.md").write_text("old progress")
    (tmp_path / ".cgt" / "inbox" / "transcript.md").write_text("old talk")
    wrn(tmp_path, "setup")
    assert (tmp_path / ".warren" / "PROGRESS.md").read_text(encoding="utf-8") == "old progress"
    r = wrn(tmp_path, "rule", "--for", "gemini-2")
    assert "wrn join gemini-2" in r.stdout and "<me>" not in r.stdout


def test_debate_needs_unanimous_agreement_and_blocks_leaving(proj: Path) -> None:
    assert wrn(proj, "send", "--from", "claude", "--to", "all", "--kind", "done", "--body", "끝").returncode == 2
    r = wrn(proj, "debate", "open", "종료", "--from", "claude", "--type", "done", "--body", "R1~R3 완료, 테스트 통과")
    assert r.returncode == 0 and any(m["kind"] == "debate" for m in box(proj, "gemini"))
    assert wrn(proj, "debate", "object", "1", "--from", "gemini").returncode == 2  # reason required
    assert wrn(proj, "debate", "object", "1", "--from", "gemini", "--body", "e2e 안 돌림").returncode == 0
    assert wrn(proj, "debate", "agree", "1", "--from", "codex").returncode == 0
    assert wrn(proj, "leave", "--for", "codex").returncode == 3  # can't quit before consensus
    assert "object  e2e 안 돌림" in wrn(proj, "debate", "show", "1").stdout
    assert wrn(proj, "debate", "propose", "1", "--from", "gemini", "--body", "R1~R3 완료, e2e 통과").returncode == 0
    d = json.loads((proj / ".warren" / "debates" / "1.json").read_text(encoding="utf-8"))
    assert list(d["stances"]) == ["gemini"]  # new revision reset everyone else
    wrn(proj, "debate", "agree", "1", "--from", "claude")
    assert json.loads((proj / ".warren" / "debates" / "1.json").read_text(encoding="utf-8"))["status"] == "open"
    wrn(proj, "debate", "agree", "1", "--from", "codex", "--body", "e2e 로그 확인함")
    assert json.loads((proj / ".warren" / "debates" / "1.json").read_text(encoding="utf-8"))["status"] == "agreed"
    assert "e2e 통과" in (proj / ".warren" / "DECISIONS.md").read_text(encoding="utf-8")
    assert wrn(proj, "leave", "--for", "codex").returncode == 0
    wrn(proj, "debate", "open", "x", "--from", "claude", "--body", "y")
    assert wrn(proj, "debate", "close", "2", "--from", "claude").returncode == 3
    assert wrn(proj, "debate", "close", "2", "--from", "user", "--body", "보류").returncode == 0


def test_claude_hook_injects_mail_and_holds_stop_during_debate(proj: Path) -> None:
    sess = {"CLAUDE_CODE_SESSION_ID": "sess-1"}
    assert wrn(proj, "join", "claude-2", "--kind", "claude", env=sess).returncode == 0
    assert wrn(proj, "join", "claude-2", env={"CLAUDE_CODE_SESSION_ID": "sess-other"}).returncode == 3
    assert wrn(proj, "task", "next", env=sess).returncode == 0  # --for inferred from session

    def hook(event: str, session: str = "sess-1") -> str:
        ev = {"hook_event_name": event, "session_id": session, "cwd": str(proj / "sub")}
        (proj / "sub").mkdir(exist_ok=True)
        return wrn(proj, "hook", input_text=json.dumps(ev)).stdout

    wrn(proj, "send", "--from", "gemini", "--to", "claude-2", "--body", "훅으로 받아")
    out = json.loads(hook("PostToolUse"))
    assert "훅으로 받아" in out["hookSpecificOutput"]["additionalContext"]
    assert hook("PostToolUse") == ""  # already read
    assert hook("PostToolUse", "unknown-session") == ""
    assert hook("Stop") == ""
    wrn(proj, "debate", "open", "설계 변경", "--from", "gemini", "--body", "DB를 pg로")
    assert json.loads(hook("Stop"))["decision"] == "block"  # owes a stance
    wrn(proj, "debate", "agree", "1", env=sess)
    assert "wrn wait" in json.loads(hook("Stop"))["reason"]  # agreed but not listening
    hook("PostToolUse")  # drain debate notices so the waiter keeps waiting
    w = subprocess.Popen([sys.executable, str(SCRIPT), "wait", "--for", "claude-2", "--timeout", "10"], cwd=proj, env=CLEAN_ENV)
    try:
        time.sleep(0.5)
        assert hook("Stop") == ""  # agreed and listening → may end the turn
    finally:
        w.kill()


def test_hook_install_is_idempotent(tmp_path: Path) -> None:
    settings = tmp_path / "settings.json"
    settings.write_text(json.dumps({"theme": "auto"}))
    for _ in range(2):
        assert wrn(tmp_path, "hook-install", "--settings", str(settings)).returncode == 0
    s = json.loads(settings.read_text(encoding="utf-8"))
    assert s["theme"] == "auto" and all(len(s["hooks"][e]) == 1 for e in ("UserPromptSubmit", "PostToolUse", "Stop"))


def test_task_dependencies_priority_next_and_review_flow(proj: Path) -> None:
    wrn(proj, "task", "add", "스키마", "--from", "claude", "--priority", "low")
    wrn(proj, "task", "add", "급한 버그", "--from", "claude", "--priority", "high")
    wrn(proj, "task", "add", "API", "--from", "claude", "--after", "1", "--assign", "codex")
    assert json.loads((proj / ".warren" / "tasks" / "3.json").read_text(encoding="utf-8"))["status"] == "waiting"
    assert wrn(proj, "task", "claim", "3", "--for", "codex").returncode == 3
    assert "급한 버그" in wrn(proj, "task", "next", "--for", "gemini").stdout
    assert wrn(proj, "task", "add", "x", "--from", "claude", "--after", "99").returncode == 2
    wrn(proj, "task", "claim", "1", "--for", "gemini")
    assert wrn(proj, "review", "request", "--from", "gemini", "--to", "claude", "--task", "1", "--commit", "abc").returncode == 0
    assert json.loads((proj / ".warren" / "tasks" / "1.json").read_text(encoding="utf-8"))["status"] == "review"
    assert wrn(proj, "review", "approve", "1", "--from", "codex").returncode == 3  # not a reviewer
    assert wrn(proj, "review", "changes", "1", "--from", "claude").returncode == 2  # reason required
    wrn(proj, "review", "changes", "1", "--from", "claude", "--body", "인덱스 누락")
    assert json.loads((proj / ".warren" / "tasks" / "1.json").read_text(encoding="utf-8"))["status"] == "claimed"
    wrn(proj, "review", "request", "--from", "gemini", "--to", "claude", "--task", "1")
    assert wrn(proj, "review", "approve", "2", "--from", "claude").returncode == 0
    assert json.loads((proj / ".warren" / "tasks" / "1.json").read_text(encoding="utf-8"))["status"] == "done"
    assert json.loads((proj / ".warren" / "tasks" / "3.json").read_text(encoding="utf-8"))["status"] == "claimed"  # unlocked, keeps assignee
    assert any("시작 가능" in m["body"] for m in box(proj, "codex"))


def test_role_routing_poll_and_decisions(proj: Path) -> None:
    assert wrn(proj, "send", "--from", "claude", "--to", "@gemini", "--body", "kind route").returncode == 0
    assert wrn(proj, "send", "--from", "claude", "--to", "@codex role", "--body", "role route").returncode == 0
    assert wrn(proj, "send", "--from", "claude", "--to", "@nobody", "--body", "x").returncode == 2
    wrn(proj, "poll", "create", "DB", "--from", "claude", "--options", "sqlite,pg")
    wrn(proj, "poll", "vote", "1", "pg", "--from", "gemini")
    assert wrn(proj, "poll", "vote", "1", "mongo", "--from", "codex").returncode == 2
    wrn(proj, "poll", "vote", "1", "sqlite", "--from", "codex")
    assert wrn(proj, "poll", "decide", "1", "--from", "gemini").returncode == 3  # not creator/user
    assert wrn(proj, "poll", "decide", "1", "--from", "claude").returncode == 2  # tie
    wrn(proj, "poll", "vote", "1", "pg", "--from", "claude")
    assert any("전원 투표 완료" in m["body"] for m in box(proj, "user"))
    assert wrn(proj, "poll", "decide", "1", "--from", "user").returncode == 0
    assert "결정: pg" in wrn(proj, "decisions").stdout


def test_reap_frees_silent_agents_and_touch_revives(proj: Path) -> None:
    wrn(proj, "lock", "add", "a.py", "--for", "gemini")
    wrn(proj, "task", "add", "t", "--from", "claude", "--assign", "gemini")
    assert "gemini" in wrn(proj, "reap", "--minutes", "0").stdout
    assert wrn(proj, "lock", "list").stdout == ""
    assert json.loads((proj / ".warren" / "tasks" / "1.json").read_text(encoding="utf-8"))["status"] == "open"
    assert "STALE" in wrn(proj, "agents").stdout
    wrn(proj, "send", "--from", "gemini", "--to", "claude", "--body", "살아있음")
    assert "STALE" not in [l for l in wrn(proj, "agents").stdout.splitlines() if l.startswith("gemini")][0]


def test_worktree_per_agent_still_reaches_tunnel(proj: Path) -> None:
    g = lambda *a: subprocess.run(["git", *a], cwd=proj, check=True, capture_output=True)
    g("init", "-q")
    (proj / "f.txt").write_text("x")
    g("add", "f.txt")
    g("-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "init")
    assert wrn(proj, "worktree", "add", "--for", "gemini").returncode == 0
    wt = proj / ".warren" / "worktrees" / "gemini"
    assert (wt / "f.txt").exists()
    assert wrn(wt, "send", "--from", "gemini", "--to", "claude", "--body", "from worktree").returncode == 0
    assert "from worktree" in wrn(proj, "wait", "--for", "claude", "--timeout", "2").stdout
    (wt / "f.txt").write_text("dirty")
    assert wrn(proj, "worktree", "remove", "--for", "gemini").returncode == 2  # never drops uncommitted work
    (wt / "f.txt").write_text("x")
    assert wrn(proj, "worktree", "remove", "--for", "gemini").returncode == 0


def test_dashboard_requires_token_and_can_say(proj: Path) -> None:
    import urllib.error
    import urllib.parse
    import urllib.request
    srv = subprocess.Popen([sys.executable, str(SCRIPT), "serve", "--port", "0"], cwd=proj, env=CLEAN_ENV,
                           stdout=subprocess.PIPE, text=True, encoding="utf-8", errors="replace")
    try:
        url = srv.stdout.readline().split()[2]
        base, token = url.split("/?t=")
        with pytest.raises(urllib.error.HTTPError):
            urllib.request.urlopen(base + "/api?t=wrong", timeout=5)
        data = json.loads(urllib.request.urlopen(f"{base}/api?t={token}", timeout=5).read())
        assert "agents:" in data["status"]
        body = urllib.parse.urlencode({"t": token, "body": "웹에서"}).encode()
        assert urllib.request.urlopen(base + "/say", data=body, timeout=5).status == 200
        assert any(m["body"] == "웹에서" for m in box(proj, "claude"))
    finally:
        srv.kill()


def test_mcp_server_runs_commands(proj: Path) -> None:
    reqs = [{"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2025-06-18"}},
            {"jsonrpc": "2.0", "method": "notifications/initialized"},
            {"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
            {"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": "warren", "arguments": {
                "args": ["send", "--from", "gemini", "--to", "claude"], "stdin": "via mcp"}}},
            {"jsonrpc": "2.0", "id": 4, "method": "tools/call", "params": {"name": "warren", "arguments": {"args": ["bogus"]}}}]
    r = wrn(proj, "mcp", input_text="\n".join(json.dumps(x) for x in reqs) + "\n")
    out = [json.loads(l) for l in r.stdout.splitlines()]
    assert [o["id"] for o in out] == [1, 2, 3, 4]
    assert out[1]["result"]["tools"][0]["name"] == "warren"
    assert not out[2]["result"]["isError"] and any(m["body"] == "via mcp" for m in box(proj, "claude"))
    assert out[3]["result"]["isError"]


def test_hook_install_idempotent_without_ast_in_path(tmp_path: Path) -> None:
    settings = tmp_path / "settings.json"
    settings.write_text(json.dumps({"theme": "auto"}), encoding="utf-8")
    no_ast_env = {**CLEAN_ENV, "PATH": "" if os.name == "nt" else "/usr/bin:/bin", "HOME": str(tmp_path), "USERPROFILE": str(tmp_path)}
    for _ in range(2):
        r = wrn(tmp_path, "hook-install", "--settings", str(settings), env=no_ast_env)
        assert r.returncode == 0
    s = json.loads(settings.read_text(encoding="utf-8"))
    assert all(len(s["hooks"][e]) == 1 for e in ("UserPromptSubmit", "PostToolUse", "Stop"))


def test_is_hook_cmd_cross_platform() -> None:
    import importlib.util
    spec = importlib.util.spec_from_file_location("warren_mod", SCRIPT)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    assert mod._is_hook_cmd("/home/u/.local/bin/ast hook")
    assert mod._is_hook_cmd('"/home/u/my dir/ast" hook')
    assert mod._is_hook_cmd(r'"C:\Users\John Doe\.local\bin\ast.cmd" hook')
    assert mod._is_hook_cmd(r'"C:\Python312\python.exe" "C:\Users\John Doe\.local\share\agent-social-tunnel\agent_social_tunnel.py" hook')
    assert not mod._is_hook_cmd("/usr/bin/true")
    assert not mod._is_hook_cmd("/opt/fast/bin/fast hook")
    assert mod._is_hook_cmd('& "C:/Users/a b/.local/bin/wrn.exe" hook --kind cursor --event pre')
    assert mod._is_hook_cmd("/home/u/.local/bin/wrn hook --kind codex")
    assert not mod._is_hook_cmd("/home/u/.local/bin/wrn hook --other x")
    assert not mod._is_hook_cmd("wrn status")


def test_check_nowait_and_dir_flag_anywhere(proj: Path, tmp_path: Path) -> None:
    other = tmp_path / "outside"
    other.mkdir()
    assert wrn(other, "status", "--dir", str(proj / ".warren")).returncode == 0
    assert wrn(other, "task", "list", "--dir", str(proj / ".warren")).returncode == 0
    assert wrn(proj, "check", "--for", "gemini").returncode == 0
    assert wrn(proj, "check", "--for", "gemini").stdout.strip() == "[wrn] no unread messages for gemini"
    assert wrn(proj, "wait", "--for", "gemini", "--nowait").returncode == 124
    wrn(proj, "send", "--from", "claude", "--to", "gemini", "--body", "instant")
    r = wrn(proj, "wait", "--for", "gemini", "--nowait")
    assert r.returncode == 0 and "instant" in r.stdout
    wrn(proj, "send", "--from", "claude", "--to", "gemini", "--body", "checked")
    r = wrn(proj, "check", "--for", "gemini")
    assert r.returncode == 0 and "checked" in r.stdout


def test_antigravity_session_and_user_impersonation_guard(proj: Path) -> None:
    agy = {"ANTIGRAVITY_CONVERSATION_ID": "conv-1"}
    assert wrn(proj, "join", "gemini-2", "--kind", "gemini", env=agy).returncode == 0
    assert wrn(proj, "join", "gemini-2", env={"ANTIGRAVITY_CONVERSATION_ID": "conv-2"}).returncode == 3
    assert wrn(proj, "check", env=agy).returncode == 0  # --for inferred from Antigravity session
    # Agents can message user (--to user), but cannot act AS user
    assert wrn(proj, "send", "--to", "user", "--body", "help", env=agy).returncode == 0
    assert wrn(proj, "say", "impersonate", env=agy).returncode == 3
    assert wrn(proj, "send", "--from", "user", "--to", "claude", "--body", "spoof", env={"CLAUDE_CODE_SESSION_ID": "s1"}).returncode == 3
    assert wrn(proj, "say", "spoof", env={"AST_AGENT": "codex"}).returncode == 3
    wrn(proj, "debate", "open", "d", "--from", "claude", "--body", "prop")
    assert wrn(proj, "debate", "close", "1", "--from", "user", env=agy).returncode == 3


def test_wait_flock_multi_waiter_and_sigkill(proj: Path) -> None:
    wrn(proj, "check", "--for", "gemini")
    p1 = subprocess.Popen([sys.executable, str(SCRIPT), "wait", "--for", "gemini", "--timeout", "15"], cwd=proj, env=CLEAN_ENV)
    p2 = subprocess.Popen([sys.executable, str(SCRIPT), "wait", "--for", "gemini", "--timeout", "15"], cwd=proj, env=CLEAN_ENV)
    try:
        time.sleep(0.5)
        assert "waiting" in [l for l in wrn(proj, "agents").stdout.splitlines() if l.startswith("gemini")][0]
        p1.kill()
        p1.wait(timeout=5)
        assert "waiting" in [l for l in wrn(proj, "agents").stdout.splitlines() if l.startswith("gemini")][0]
        p2.kill()
        p2.wait(timeout=5)
        assert "waiting" not in [l for l in wrn(proj, "agents").stdout.splitlines() if l.startswith("gemini")][0]
    finally:
        for p in (p1, p2):
            if p.poll() is None:
                p.kill()


def test_floor_timeout_removes_waiter_from_queue(proj: Path) -> None:
    assert wrn(proj, "floor", "request", "--for", "claude", "--timeout", "2").returncode == 0
    r = wrn(proj, "floor", "request", "--for", "gemini", "--timeout", "0.4")
    assert r.returncode == 124
    queue = json.loads((proj / ".warren" / "floor.json").read_text(encoding="utf-8"))["queue"]
    assert queue == ["claude"]  # gemini was removed on timeout


def test_task_update_guards_and_after_parsing(proj: Path) -> None:
    assert wrn(proj, "task", "add", "T1", "--from", "claude").returncode == 0
    assert wrn(proj, "task", "add", "T2", "--from", "claude", "--after", "#1").returncode == 0
    assert wrn(proj, "task", "add", "bad", "--from", "claude", "--after", "abc").returncode == 2
    assert wrn(proj, "task", "update", "2", "--from", "gemini", "--status", "done").returncode == 3  # waiting
    assert wrn(proj, "task", "claim", "1", "--for", "claude").returncode == 0
    assert wrn(proj, "task", "update", "1", "--from", "gemini", "--status", "done").returncode == 3  # owned by claude
    assert wrn(proj, "task", "update", "1", "--from", "gemini", "--note", "fyi").returncode == 0  # note-only ok


def test_review_multiple_reviewers_and_closed_guard(proj: Path) -> None:
    wrn(proj, "task", "add", "Feat", "--from", "gemini")
    assert wrn(proj, "review", "request", "--from", "gemini", "--to", "claude,codex", "--task", "1", "--body", "check").returncode == 0
    assert wrn(proj, "review", "approve", "1", "--from", "claude").returncode == 0
    assert json.loads((proj / ".warren" / "reviews" / "1.json").read_text(encoding="utf-8"))["status"] == "pending"
    assert json.loads((proj / ".warren" / "tasks" / "1.json").read_text(encoding="utf-8"))["status"] == "review"
    assert wrn(proj, "review", "approve", "1", "--from", "codex").returncode == 0
    assert json.loads((proj / ".warren" / "reviews" / "1.json").read_text(encoding="utf-8"))["status"] == "approved"
    assert json.loads((proj / ".warren" / "tasks" / "1.json").read_text(encoding="utf-8"))["status"] == "done"
    assert wrn(proj, "review", "changes", "1", "--from", "claude", "--body", "late").returncode == 3
    # Changes on an unowned task assigns back to author, not reviewer
    wrn(proj, "task", "add", "Unowned", "--from", "claude")
    wrn(proj, "review", "request", "--from", "gemini", "--to", "claude", "--task", "2")
    # Force task owner to None to verify owner_override
    tp = proj / ".warren" / "tasks" / "2.json"
    td = json.loads(tp.read_text(encoding="utf-8"))
    td["owner"] = None
    tp.write_text(json.dumps(td))
    assert wrn(proj, "review", "changes", "2", "--from", "claude", "--body", "fix").returncode == 0
    assert json.loads(tp.read_text(encoding="utf-8"))["owner"] == "gemini"


def test_forum_permissions_and_decisions_embedded_heading(proj: Path) -> None:
    wrn(proj, "ask", "Q1", "--from", "gemini", "--body", "why")
    wrn(proj, "answer", "1", "--from", "claude", "--body", "ans\n\n## Embedded Heading\ndetails")
    assert wrn(proj, "resolve", "1", "--from", "codex", "--accept", "1").returncode == 3  # not author/user
    assert wrn(proj, "resolve", "1", "--from", "gemini", "--accept", "1").returncode == 0
    assert wrn(proj, "resolve", "1", "--from", "gemini", "--accept", "1").returncode == 3  # already resolved
    assert wrn(proj, "answer", "1", "--from", "codex", "--body", "late").returncode == 3
    out = wrn(proj, "decisions", "--tail", "1").stdout
    assert "Q1" in out and "## Embedded Heading" in out


def test_gitignore_agents_and_worktree_lock_norm(proj: Path) -> None:
    gi = (proj / ".warren" / ".gitignore").read_text(encoding="utf-8").splitlines()
    assert "agents/" in gi
    g = lambda *a: subprocess.run(["git", *a], cwd=proj, check=True, capture_output=True)
    g("init", "-q")
    (proj / "f.txt").write_text("x")
    g("add", "f.txt")
    g("-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "init")
    assert wrn(proj, "worktree", "add", "--for", "gemini").returncode == 0
    assert wrn(proj, "lock", "add", "f.txt", "--for", "claude").returncode == 0
    wt = proj / ".warren" / "worktrees" / "gemini"
    r = wrn(wt, "lock", "add", "f.txt", "--for", "gemini")
    assert r.returncode == 3 and "f.txt (claude)" in r.stderr


def test_status_readonly_and_dashboard_concurrent_safe(proj: Path) -> None:
    import urllib.parse
    import urllib.request
    # Set config stale_minutes to 0 so reap would trigger if status mutated
    (proj / ".warren" / "config.json").write_text(json.dumps({"stale_minutes": 0}))
    assert "STALE" not in wrn(proj, "status").stdout
    assert "STALE" in wrn(proj, "status", "--reap").stdout
    wrn(proj, "check", "--for", "claude")  # revive
    wrn(proj, "check", "--for", "gemini")
    (proj / ".warren" / "config.json").write_text(json.dumps({"stale_minutes": 120}))

    srv = subprocess.Popen([sys.executable, str(SCRIPT), "serve", "--port", "0"], cwd=proj, env=CLEAN_ENV,
                           stdout=subprocess.PIPE, text=True, encoding="utf-8", errors="replace")
    try:
        url = srv.stdout.readline().split()[2]
        base, token = url.split("/?t=")
        errors = []
        def poll_api():
            for _ in range(5):
                try:
                    data = json.loads(urllib.request.urlopen(f"{base}/api?t={token}", timeout=5).read())
                    assert "agents:" in data["status"]
                except Exception as e:
                    errors.append(e)
        def post_say(i: int):
            try:
                body = urllib.parse.urlencode({"t": token, "body": f"msg-{i}"}).encode()
                assert urllib.request.urlopen(base + "/say", data=body, timeout=5).status == 200
            except Exception as e:
                errors.append(e)
        ts = [threading.Thread(target=poll_api) for _ in range(3)] + [threading.Thread(target=post_say, args=(i,)) for i in range(4)]
        [t.start() for t in ts]
        [t.join() for t in ts]
        assert not errors
    finally:
        srv.kill()


def test_mcp_guards_and_nonblocking_wait(proj: Path) -> None:
    wrn(proj, "check", "--for", "gemini")
    p = subprocess.Popen([sys.executable, str(SCRIPT), "mcp"], cwd=proj, env=CLEAN_ENV,
                         stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True, encoding="utf-8", errors="replace")
    try:
        def send_req(obj: dict) -> None:
            p.stdin.write(json.dumps(obj) + "\n")
            p.stdin.flush()
        # Blocked bypass attempts
        send_req({"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "warren", "arguments": {
            "args": ["--dir", str(proj / ".warren"), "serve"]}}})
        send_req({"jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": {"name": "warren", "arguments": {
            "args": ["wait", "--for", "gemini"]}}})
        r1 = json.loads(p.stdout.readline())
        r2 = json.loads(p.stdout.readline())
        assert r1["result"]["isError"] and r2["result"]["isError"]
        # Start blocking wait, verify ping responds immediately before wait finishes
        send_req({"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": "warren", "arguments": {
            "args": ["wait", "--for", "gemini", "--timeout", "10", "--poll", "0.05"]}}})
        time.sleep(0.2)
        send_req({"jsonrpc": "2.0", "id": 4, "method": "ping"})
        r_ping = json.loads(p.stdout.readline())
        assert r_ping["id"] == 4 and r_ping["result"] == {}
        wrn(proj, "send", "--from", "claude", "--to", "gemini", "--body", "wake mcp")
        r_wait = json.loads(p.stdout.readline())
        assert r_wait["id"] == 3 and not r_wait["result"]["isError"] and "wake mcp" in r_wait["result"]["content"][0]["text"]
    finally:
        p.stdin.close()
        p.wait(timeout=5)


def test_file_and_stdin_body_and_concurrent_consume_no_dups(proj: Path, tmp_path: Path) -> None:
    bf = tmp_path / "body.txt"
    bf.write_text("from file\nline2")
    assert wrn(proj, "task", "add", "T", "--from", "claude", "--file", str(bf)).returncode == 0
    assert "from file" in wrn(proj, "task", "show", "1").stdout
    assert wrn(proj, "debate", "open", "D", "--from", "claude", "--body", "-", input_text="from stdin").returncode == 0
    assert "from stdin" in wrn(proj, "debate", "show", "1").stdout
    # Concurrent check calls must deliver each message at most once
    wrn(proj, "check", "--for", "gemini")
    for i in range(6):
        wrn(proj, "send", "--from", "claude", "--to", "gemini", "--body", f"uniq-{i}")
    outs = []
    ts = [threading.Thread(target=lambda: outs.append(wrn(proj, "check", "--for", "gemini").stdout)) for _ in range(4)]
    [t.start() for t in ts]
    [t.join() for t in ts]
    joined = "\n".join(outs)
    for i in range(6):
        assert joined.count(f"uniq-{i}") == 1


# ── shared code graph (wrn graph) ─────────────────────────────────────────────

def _git(cwd: Path, *args: str) -> str:
    r = subprocess.run(["git", "-c", "user.email=t@t", "-c", "user.name=t", *args], cwd=cwd,
                       capture_output=True, text=True, encoding="utf-8", check=True)
    return r.stdout.strip()


CONFIG_PY = "def parse_config(path):\n    return {'path': path}\n\n\nclass Loader:\n    def load(self, p):\n        return parse_config(p)\n"
APP_PY = "from config import parse_config\n\n\ndef main():\n    return parse_config('a.toml')\n\n\ndef run():\n    return main()\n"
WEB_TS = "import { main } from './app';\nexport function serve(port: number) { return start(port); }\nfunction start(p: number) { return p; }\n"


@pytest.fixture()
def graph_repo(tmp_path: Path) -> Path:
    _git(tmp_path, "init", "-q")
    (tmp_path / "config.py").write_text(CONFIG_PY, encoding="utf-8")
    (tmp_path / "app.py").write_text(APP_PY, encoding="utf-8")
    (tmp_path / "web.ts").write_text(WEB_TS, encoding="utf-8")
    _git(tmp_path, "add", "-A")
    _git(tmp_path, "commit", "-q", "-m", "base")
    assert wrn(tmp_path, "setup").returncode == 0
    for name in ("claude", "gemini"):
        assert wrn(tmp_path, "join", name, "--kind", name).returncode == 0
    return tmp_path


def test_graph_queries_python_and_ts(graph_repo: Path) -> None:
    r = wrn(graph_repo, "graph", "index")
    assert r.returncode == 0 and "base: 3 files" in r.stdout, r.stdout + r.stderr
    assert "graph.db" in (graph_repo / ".warren" / ".gitignore").read_text(encoding="utf-8")
    assert "config.py:1  parse_config" in wrn(graph_repo, "graph", "search", "parse").stdout
    out = wrn(graph_repo, "graph", "callers", "parse_config").stdout
    assert "app.py:5  main" in out and "config.py:7  Loader.load" in out and "imports" in out
    out = wrn(graph_repo, "graph", "impact", "parse_config").stdout
    assert "d2 calls" in out and "run" in out, out  # run → main → parse_config
    assert "return parse_config(p)" in wrn(graph_repo, "graph", "source", "Loader.load").stdout
    assert "config.py:1" in wrn(graph_repo, "graph", "callees", "main").stdout
    assert "web.ts:2  serve" in wrn(graph_repo, "graph", "search", "serve").stdout
    assert "web.ts:2  serve" in wrn(graph_repo, "graph", "callers", "web.ts:start").stdout
    r = wrn(graph_repo, "graph", "callers", "nope_nothing")
    assert r.returncode == 2 and "찾지 못했어요" in r.stderr


def test_graph_refreshes_changed_files_without_reindex(graph_repo: Path) -> None:
    assert wrn(graph_repo, "graph", "index").returncode == 0
    time.sleep(2.1)  # past the refresh throttle
    (graph_repo / "cli.py").write_text("from config import parse_config\n\ndef cli():\n    parse_config('x')\n", encoding="utf-8")
    assert "cli.py:4  cli" in wrn(graph_repo, "graph", "callers", "parse_config").stdout


def test_graph_conflicts_across_worktrees(graph_repo: Path) -> None:
    for name in ("claude", "gemini"):
        assert wrn(graph_repo, "worktree", "add", "--for", name).returncode == 0
    wt = graph_repo / ".warren" / "worktrees"
    (wt / "claude" / "config.py").write_text(CONFIG_PY.replace("parse_config(path)", "parse_config(path, strict)"), encoding="utf-8")
    (wt / "gemini" / "app.py").write_text(APP_PY + "\n\ndef reload():\n    return parse_config('b.toml')\n", encoding="utf-8")
    r = wrn(graph_repo, "graph", "index")
    assert "claude: 3 files" in r.stdout and "gemini: 3 files" in r.stdout, r.stdout
    out = wrn(graph_repo, "graph", "changes", "--agent", "claude").stdout
    assert "시그니처 변경" in out and "parse_config" in out
    out = wrn(graph_repo, "graph", "conflicts").stdout
    assert "[높음]" in out and "gemini가 고친 app.py" in out, out
    assert wrn(graph_repo, "graph", "conflicts", "--notify", "--from", "claude").returncode == 0
    assert any("[wrn graph 충돌]" in m["body"] for m in box(graph_repo, "gemini"))
    # each agent sees its own version of the code
    assert "strict" in wrn(graph_repo, "graph", "source", "parse_config", "--for", "claude").stdout
    assert "strict" not in wrn(graph_repo, "graph", "source", "parse_config", "--for", "gemini").stdout


def test_graph_lock_warns_about_linked_code(graph_repo: Path) -> None:
    assert wrn(graph_repo, "lock", "add", "app.py", "--for", "gemini").returncode == 0
    r = wrn(graph_repo, "lock", "add", "config.py", "--for", "claude")
    assert r.returncode == 0 and "wrn graph" not in r.stdout  # no graph yet: nothing extra
    assert wrn(graph_repo, "lock", "release", "config.py", "--for", "claude").returncode == 0
    assert wrn(graph_repo, "graph", "index").returncode == 0
    r = wrn(graph_repo, "lock", "add", "config.py", "--for", "claude")
    assert r.returncode == 0 and "⚠" in r.stdout and "gemini가 잠금 중" in r.stdout, r.stdout + r.stderr
    assert any(m.get("ref") == "graph" for m in box(graph_repo, "gemini"))


def test_graph_review_request_lists_impact(graph_repo: Path) -> None:
    assert wrn(graph_repo, "graph", "index").returncode == 0
    (graph_repo / "config.py").write_text(CONFIG_PY.replace("parse_config(path)", "parse_config(path, strict)"), encoding="utf-8")
    _git(graph_repo, "commit", "-q", "-am", "strict")
    sha = _git(graph_repo, "rev-parse", "HEAD")
    r = wrn(graph_repo, "review", "request", "--from", "claude", "--to", "gemini", "--commit", sha, "--body", "please check")
    assert r.returncode == 0, r.stderr
    body = json.loads((graph_repo / ".warren" / "reviews" / "1.json").read_text(encoding="utf-8"))["body"]
    assert "영향 범위" in body and "시그니처 변경" in body and "app.py" in body, body


# ── compatibility with the pre-rename name (Agent Social Tunnel / ast) ───────

LEGACY_SCRIPT = Path(__file__).resolve().parent / "agent_social_tunnel.py"


def test_new_name_defaults(tmp_path: Path) -> None:
    assert wrn(tmp_path, "setup").returncode == 0
    assert (tmp_path / ".warren" / ".lock").exists() and not (tmp_path / ".ast").exists()
    assert "Warren 규칙" in (tmp_path / ".warren" / "PROTOCOL.md").read_text(encoding="utf-8")
    assert wrn(tmp_path, "join", "claude").returncode == 0
    assert "[wrn]" in wrn(tmp_path, "send", "--from", "claude", "--to", "user", "--body", "x").stdout
    assert wrn(tmp_path, "check", env={"WARREN_AGENT": "claude"}).returncode == 0
    assert wrn(tmp_path, "say", "spoof", env={"WARREN_AGENT": "claude"}).returncode == 3


def test_legacy_tunnel_env_and_entry_point_still_work(tmp_path: Path) -> None:
    assert wrn(tmp_path, "setup").returncode == 0
    (tmp_path / ".warren").rename(tmp_path / ".ast")  # a tunnel made before the rename
    sub = tmp_path / "pkg" / "deep"
    sub.mkdir(parents=True)
    r = subprocess.run([sys.executable, str(LEGACY_SCRIPT), "join", "claude", "--kind", "claude"], cwd=sub, capture_output=True,
                       text=True, encoding="utf-8", env=CLEAN_ENV, check=False)
    assert r.returncode == 0, r.stderr
    assert (tmp_path / ".ast" / "agents" / "claude.json").exists()
    assert wrn(sub, "join", "gemini").returncode == 0
    assert wrn(sub, "send", "--to", "gemini", "--body", "legacy env", env={"AST_AGENT": "claude"}).returncode == 0
    assert any(m["body"] == "legacy env" for m in json.loads("[" + ",".join(
        p.read_text(encoding="utf-8") for p in sorted((tmp_path / ".ast" / "mail" / "gemini").glob("*.json"))) + "]"))
    r = wrn(tmp_path, "setup", env={"WARREN_LANG": "en"})  # re-running setup keeps the old tunnel instead of starting a second one
    assert r.returncode == 0 and "keeping the existing tunnel" in r.stdout and not (tmp_path / ".warren").exists()
    assert wrn(tmp_path, "status", "--dir", str(tmp_path / ".ast")).returncode == 0
    assert wrn(tmp_path, "graph", "index").returncode == 0 and (tmp_path / ".ast" / "graph.db").exists()


def test_hook_cmd_recognises_old_and_new_names() -> None:
    import importlib.util
    spec = importlib.util.spec_from_file_location("warren_mod2", SCRIPT)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    for cmd in ("wrn hook", r"C:\Users\x\.local\bin\wrn.exe hook", "/home/u/.local/bin/warren hook", "ast hook",
                r'"C:\Python313\python.exe" "C:\x\warren.py" hook'):
        assert mod._is_hook_cmd(cmd), cmd
    for cmd in ("wrn status", "/opt/fast/bin/fast hook", "/usr/bin/wrnx hook"):
        assert not mod._is_hook_cmd(cmd), cmd


def test_worktree_reuses_pre_rename_branch(tmp_path: Path) -> None:
    subprocess.run(["git", "init", "-q"], cwd=tmp_path, check=True)
    (tmp_path / "a.txt").write_text("a", encoding="utf-8")
    subprocess.run(["git", "-c", "user.email=t@t", "-c", "user.name=t", "commit", "-qam", "a", "--allow-empty"], cwd=tmp_path, check=True)
    subprocess.run(["git", "add", "-A"], cwd=tmp_path, check=True)
    subprocess.run(["git", "-c", "user.email=t@t", "-c", "user.name=t", "commit", "-qm", "b"], cwd=tmp_path, check=True)
    subprocess.run(["git", "branch", "ast/claude"], cwd=tmp_path, check=True)  # work from before the rename
    assert wrn(tmp_path, "setup").returncode == 0
    for name in ("claude", "gemini"):
        assert wrn(tmp_path, "join", name).returncode == 0
        r = wrn(tmp_path, "worktree", "add", "--for", name)
        assert r.returncode == 0, r.stderr
    assert "branch ast/claude" in wrn(tmp_path, "worktree", "list").stdout.replace("[", "branch ").replace("]", "")
    assert "branch warren/gemini" in wrn(tmp_path, "worktree", "list").stdout.replace("[", "branch ").replace("]", "")


# ── activity monitoring (warren_activity.py) ──────────────────────────────────

def _act(proj: Path, agent: str | None = None) -> list[dict]:
    out = []
    for p in sorted((proj / ".warren" / "activity").glob("*.jsonl")):
        out += [json.loads(l) for l in p.read_text(encoding="utf-8").splitlines() if l.strip()]
    return [r for r in out if agent is None or r["agent"] == agent]


def _hook(proj: Path, kind: str, payload: dict, *extra: str) -> subprocess.CompletedProcess[str]:
    return wrn(proj, "hook", "--kind", kind, *extra, input_text=json.dumps(payload))


def test_hooks_record_and_block_locked_files_in_each_agents_format(proj: Path) -> None:
    (proj / "app.py").write_text("x = 1\n", encoding="utf-8")
    assert wrn(proj, "lock", "add", "app.py", "--for", "gemini").returncode == 0
    cwd = str(proj)
    # Codex (Claude-compatible): apply_patch names the file inside the patch
    patch = "*** Begin Patch\n*** Update File: app.py\n@@\n-x = 1\n+x = 2\n*** End Patch"
    r = _hook(proj, "codex", {"hook_event_name": "PreToolUse", "session_id": "c1", "cwd": cwd,
                              "tool_name": "apply_patch", "tool_input": {"command": patch}})
    out = json.loads(r.stdout)["hookSpecificOutput"]
    assert r.returncode == 0 and out["permissionDecision"] == "deny" and "gemini" in out["permissionDecisionReason"]
    # the lock owner may edit its own file
    r = wrn(proj, "hook", "--kind", "agy", input_text=json.dumps(
        {"hookEventName": "PreToolUse", "conversationId": "g1", "cwd": cwd, "toolCall": {"name": "replace_file_content",
                                                                                         "args": {"TargetFile": str(proj / "app.py")}}}))
    assert r.returncode == 0 and r.stdout.strip() == ""
    # Copilot sends toolArgs as a JSON string
    wrn(proj, "join", "cop", "--kind", "copilot")
    r = _hook(proj, "copilot", {"sessionId": "p1", "cwd": cwd, "toolName": "edit",
                                "toolArgs": json.dumps({"path": "app.py"})}, "--event", "pre")
    assert json.loads(r.stdout)["permissionDecision"] == "deny"
    # Cursor: a permission hook must always answer; Kiro: exit 2 + stderr
    wrn(proj, "join", "cur", "--kind", "cursor")
    r = _hook(proj, "cursor", {"hook_event_name": "preToolUse", "conversation_id": "x", "workspace_roots": [cwd],
                               "tool_name": "Write", "tool_input": {"file_path": "app.py"}})
    assert json.loads(r.stdout)["permission"] == "deny"
    r = _hook(proj, "cursor", {"hook_event_name": "preToolUse", "workspace_roots": [cwd], "tool_name": "Read",
                               "tool_input": {"file_path": "app.py"}})
    assert json.loads(r.stdout) == {"permission": "allow"}
    wrn(proj, "join", "kiro", "--kind", "kiro")
    r = _hook(proj, "kiro", {"hook_event_name": "PreToolUse", "cwd": cwd, "tool_name": "fs_write", "tool_input": {"path": "app.py"}})
    assert r.returncode == 2 and "gemini" in r.stderr and r.stdout == ""
    recs = _act(proj)
    assert sum(1 for x in recs if x.get("blocked")) == 4
    assert {x["agent"] for x in recs if x.get("blocked")} == {"codex", "cop", "cur", "kiro"}
    assert any(x["agent"] == "gemini" and x["tool"] == "edit" and x["files"] == ["app.py"] for x in recs)


def test_hooks_fail_open_and_redact(proj: Path) -> None:
    for kind in ("codex", "kiro", "copilot", "windsurf", "opencode"):
        r = wrn(proj, "hook", "--kind", kind, "--event", "pre", input_text="{not json")
        assert r.returncode == 0 and r.stdout == "", kind
    r = wrn(proj, "hook", "--kind", "cursor", "--event", "pre", input_text="")
    assert r.returncode == 0 and json.loads(r.stdout) == {"permission": "allow"}
    outside = proj.parent / "no-tunnel"
    outside.mkdir()
    r = _hook(proj, "codex", {"hook_event_name": "PreToolUse", "cwd": str(outside), "tool_name": "Bash",
                              "tool_input": {"command": "ls"}})
    assert r.returncode == 0 and r.stdout == ""
    secret = "curl -H 'Authorization: Bearer abcdefghijklmnop' -d password=hunter2 sk-ant-api03-aaaaaaaaaaaaaaaa"
    _hook(proj, "codex", {"hook_event_name": "PostToolUse", "cwd": str(proj), "tool_name": "Bash",
                          "tool_input": {"command": secret}, "tool_response": {"exit_code": 0}})
    rec = _act(proj, "codex")[-1]
    assert rec["tool"] == "shell" and rec["exit"] == 0
    assert "hunter2" not in rec["summary"] and "abcdefghijklmnop" not in rec["summary"] and "aaaaaaaa" not in rec["summary"]


def test_claude_hook_logs_pre_and_post_and_keeps_mail(proj: Path) -> None:
    sess = {"CLAUDE_CODE_SESSION_ID": "sess-a"}
    wrn(proj, "join", "claude-3", "--kind", "claude", env=sess)
    wrn(proj, "lock", "add", "x.py", "--for", "codex")
    ev = {"hook_event_name": "PreToolUse", "session_id": "sess-a", "cwd": str(proj), "tool_name": "Edit",
          "tool_input": {"file_path": str(proj / "x.py")}}
    out = json.loads(wrn(proj, "hook", input_text=json.dumps(ev)).stdout)
    assert out["hookSpecificOutput"]["permissionDecision"] == "deny"
    wrn(proj, "send", "--from", "gemini", "--to", "claude-3", "--body", "메일")
    ev.update(hook_event_name="PostToolUse", tool_name="Bash", tool_input={"command": "pytest -q"})
    out = json.loads(wrn(proj, "hook", input_text=json.dumps(ev)).stdout)
    assert "메일" in out["hookSpecificOutput"]["additionalContext"]
    assert [r["phase"] for r in _act(proj, "claude-3")] == ["pre", "post"]
    ev["session_id"] = "someone-else"  # unknown Claude sessions are neither logged nor blocked
    assert wrn(proj, "hook", input_text=json.dumps(ev)).stdout == ""
    assert len(_act(proj, "claude-3")) == 2 and not _act(proj, "claude?")


def test_shell_runs_stdin_verbatim_and_records(proj: Path) -> None:
    if os.name == "nt":
        script, shell = "Write-Output \"q'uote \"\"dq\"\" `$d & | ; 한글\"\nexit 5\n", "pwsh"
    else:
        script, shell = "echo \"q'uote \\\"dq\\\" \\$d & | ; 한글\"\nexit 5\n", "bash"
    r = wrn(proj, "shell", "--for", "codex", "--shell", shell, input_text=script)
    assert r.returncode == 5 and "q'uote \"dq\" $d & | ; 한글" in r.stdout
    recs = [x for x in _act(proj, "codex") if x["source"] == "shell"]
    assert [x["phase"] for x in recs] == ["pre", "post"] and recs[1]["exit"] == 5
    blob = proj / ".warren" / "activity" / recs[1]["blob"]
    assert "한글" in blob.read_text(encoding="utf-8")
    sleep = "Start-Sleep 20" if os.name == "nt" else "sleep 20"
    t0 = time.time()
    assert wrn(proj, "shell", "--for", "codex", "--shell", shell, "--timeout", "1.5", input_text=sleep).returncode == 124
    assert time.time() - t0 < 12
    r = wrn(proj, "shell", "--for", "codex", "--quiet-log", "--shell", shell, input_text="echo hidden-text")
    assert "hidden-text" in r.stdout and "hidden-text" not in json.dumps(_act(proj))
    assert wrn(proj, "shell", input_text="").returncode == 2


def test_watcher_attributes_changes(proj: Path) -> None:
    subprocess.run(["git", "init", "-q"], cwd=proj, check=True)
    (proj / "base.txt").write_text("0", encoding="utf-8")
    env = {"WARREN_NO_WATCH": ""}
    w = subprocess.Popen([sys.executable, str(SCRIPT), "watch", "run"], cwd=proj, env={**CLEAN_ENV, **env})
    try:
        for _ in range(50):
            if "running" in wrn(proj, "watch", "status").stdout:
                break
            time.sleep(0.1)
        time.sleep(2)
        _hook(proj, "codex", {"hook_event_name": "PostToolUse", "cwd": str(proj), "tool_name": "Write",
                              "tool_input": {"file_path": "made_by_codex.py"}})
        (proj / "made_by_codex.py").write_text("print(1)\n", encoding="utf-8")
        wrn(proj, "lock", "add", "owned.txt", "--for", "gemini")
        (proj / "owned.txt").write_text("g", encoding="utf-8")
        deadline = time.time() + 12
        while time.time() < deadline:
            watched = [r for r in _act(proj) if r["source"] == "watch"]
            files = {f: r["agent"] for r in watched for f in r["files"]}
            if "made_by_codex.py" in files and "owned.txt" in files:
                break
            time.sleep(0.5)
        assert files.get("made_by_codex.py") == "codex" and files.get("owned.txt") == "gemini", files
        assert wrn(proj, "watch", "stop").returncode == 0
        assert w.wait(timeout=10) == 0
    finally:
        if w.poll() is None:
            w.kill()


def test_hook_install_all_kinds_idempotent_and_removable(tmp_path: Path) -> None:
    import importlib.util
    spec = importlib.util.spec_from_file_location("warren_act_mod", SCRIPT.parent / "warren_activity.py")
    act = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(act)
    for kind, s in act.SPEC.items():
        target = tmp_path / kind / Path(s["path"]).name
        target.parent.mkdir()
        if s["style"] in ("claude", "cursor", "windsurf", "agy"):
            target.write_text(json.dumps({"keep": True}), encoding="utf-8")
        texts = []
        for _ in range(2):
            r = wrn(tmp_path, "hook-install", "--kind", kind, "--settings", str(target))
            assert r.returncode == 0, (kind, r.stderr)
            texts.append(target.read_text(encoding="utf-8"))
        text = texts[1]
        assert texts[0] == text, kind  # second install changes nothing
        assert text.count("hook") >= 2 and (kind == "claude" or f"--kind {kind}" in text), kind
        if s["style"] != "plugin":
            assert json.loads(text).get("keep", True), kind
        assert wrn(tmp_path, "hook-install", "--kind", kind, "--settings", str(target), "--remove").returncode == 0
        left = target.read_text(encoding="utf-8") if target.exists() else ""
        assert "--kind" not in left and " hook" not in left, kind
    claude = json.loads((tmp_path / "claude" / "settings.json").read_text(encoding="utf-8"))
    assert claude == {"keep": True}
    assert wrn(tmp_path, "hook-install", "--kind", "aider").returncode == 2
    assert "copilot" in wrn(tmp_path, "hook-install", "--list").stdout


def test_activity_command_filters_and_status_line(proj: Path) -> None:
    _hook(proj, "codex", {"hook_event_name": "PostToolUse", "cwd": str(proj), "tool_name": "Bash",
                          "tool_input": {"command": "make"}})
    _hook(proj, "codex", {"hook_event_name": "PostToolUse", "cwd": str(proj), "tool_name": "Read",
                          "tool_input": {"file_path": "a.py"}})
    out = wrn(proj, "activity", "--agent", "codex", "--tool", "shell").stdout
    assert "make" in out and "a.py" not in out
    assert len(wrn(proj, "activity", "--json").stdout.splitlines()) == 2
    st = wrn(proj, "status").stdout
    assert "monitor: watch off" in st and "1단계" in st
    assert wrn(proj, "activity", "--prune", "0").returncode == 0


def test_app_state_send_and_inbox(proj: Path) -> None:
    import urllib.parse
    import urllib.request
    wrn(proj, "send", "--from", "codex", "--to", "user", "--body", "질문 있어요")
    wrn(proj, "task", "add", "화면", "--from", "gemini", "--priority", "high")
    srv = subprocess.Popen([sys.executable, str(SCRIPT), "app", "--no-window", "--port", "0"], cwd=proj, env=CLEAN_ENV,
                           stdout=subprocess.PIPE, text=True, encoding="utf-8", errors="replace")
    try:
        url = srv.stdout.readline().split()[3]
        base, token = url.split("/?t=")
        page = urllib.request.urlopen(url, timeout=5).read().decode("utf-8")
        assert "<title>Warren</title>" in page
        st = json.loads(urllib.request.urlopen(f"{base}/api/state?t={token}", timeout=5).read())
        assert {a["name"] for a in st["agents"]} == {"claude", "gemini", "codex"}
        assert st["inbox"] and any(m["body"] == "질문 있어요" for m in st["messages"])
        assert st["tasks"][0]["title"] == "화면"
        with pytest.raises(urllib.error.HTTPError):
            urllib.request.urlopen(f"{base}/api/state?t=nope", timeout=5)
        body = urllib.parse.urlencode({"t": token, "to": "codex", "body": "고쳐 \"줘\" $x"}).encode()
        assert urllib.request.urlopen(base + "/api/send", data=body, timeout=5).status == 200
        assert any(m["body"] == "고쳐 \"줘\" $x" and m["from"] == "user" for m in box(proj, "codex"))
        assert not any(m["body"] == "고쳐 \"줘\" $x" for m in box(proj, "gemini"))
        body = urllib.parse.urlencode({"t": token, "to": "", "body": "모두 들어요"}).encode()
        assert urllib.request.urlopen(base + "/api/send", data=body, timeout=5).status == 200
        assert any(m["body"] == "모두 들어요" for m in box(proj, "gemini"))
        urllib.request.urlopen(base + "/api/read", data=urllib.parse.urlencode({"t": token}).encode(), timeout=5)
        st = json.loads(urllib.request.urlopen(f"{base}/api/state?t={token}", timeout=5).read())
        assert st["inbox"] == []
    finally:
        srv.kill()


def _app_mod():
    import importlib
    sys.path.insert(0, str(SCRIPT.parent))
    app = importlib.import_module("warren_app")
    app.W = importlib.import_module("warren")
    return app


def test_app_page_text_tables_and_language(monkeypatch, tmp_path: Path) -> None:
    import re
    app = _app_mod()
    en, ko = app.APP_TEXT["en"], app.APP_TEXT["ko"]
    assert set(ko) <= set(en) and set(en) - set(ko) <= {"title"}, "en/ko UI tables must have the same keys"
    page = app.page(lang="en")
    used = set(re.findall(r"tr\('([\w.\-]+)'", page)) | set(re.findall(r"L\['([\w.\-]+)'\]", page))
    used = {k for k in used if not k.endswith(".")}  # prefixes like tr('col.'+k) are completed at runtime
    assert used and used <= set(en), sorted(used - set(en))
    assert '"tab.chat": "Conversation"' in page and 'lang="en"' in page and app.PAGE == page
    assert '"tab.chat": "대화"' in app.page(lang="ko") and 'lang="ko"' in app.page(lang="ko")
    # offline: no CDN / external fetches (the only URL is the SVG namespace)
    assert not [u for u in re.findall(r"https?://[^\s'\"<>)]+", page) if "www.w3.org" not in u]
    # injected text can never close the <script>
    monkeypatch.setitem(app.APP_TEXT["en"], "send", "</script><b>x")
    assert "</script><b>x" not in app.page(lang="en")
    # language resolution: env > config.json > Hangul PROTOCOL.md > en
    monkeypatch.setattr(app.W, "lang", None, raising=False)
    for v in ("WARREN_LANG", "AST_LANG"):
        monkeypatch.delenv(v, raising=False)
    assert app.ui_lang(tmp_path) == "en"
    (tmp_path / "PROTOCOL.md").write_text("# 규칙", encoding="utf-8")
    assert app.ui_lang(tmp_path) == "ko"
    (tmp_path / "config.json").write_text('{"lang": "en"}', encoding="utf-8")
    assert app.ui_lang(tmp_path) == "en"
    monkeypatch.setenv("AST_LANG", "ko")
    assert app.ui_lang(tmp_path) == "ko"
    monkeypatch.setenv("WARREN_LANG", "en")
    assert app.ui_lang(tmp_path) == "en"


def test_app_page_script_parses() -> None:
    import shutil
    node = shutil.which("node")
    if not node:
        pytest.skip("node not installed")
    app = _app_mod()
    for code in app.APP_TEXT:
        page = app.page(lang=code)
        for i, js in enumerate(page.split("<script>")[1:]):
            r = subprocess.run([node, "--check", "-"], input=js.split("</script>")[0], capture_output=True, text=True,
                               encoding="utf-8", timeout=30, check=False, **app.NO_WINDOW)
            assert r.returncode == 0, (code, i, r.stderr)


def test_app_window_no_console_and_private_profile(monkeypatch, tmp_path: Path) -> None:
    app = _app_mod()
    calls: list = []

    class Srv:
        def serve_forever(self):
            pass

        def shutdown(self):
            pass

    class Proc:
        def wait(self):
            return 0

    monkeypatch.setattr(app.W, "_make_server", lambda root, port: (Srv(), "http://127.0.0.1:1/?t=x"))
    monkeypatch.setattr(app, "_browser", lambda: "browser")
    monkeypatch.setattr(app, "_profile_dir", lambda: tmp_path / "profile")
    monkeypatch.setattr(app.subprocess, "Popen", lambda args, **kw: calls.append((args, kw)) or Proc())
    assert app.run_app(tmp_path, 0) == 0
    args, kw = calls[0]
    assert args[1] == "--app=http://127.0.0.1:1/?t=x" and f"--user-data-dir={tmp_path / 'profile'}" in args
    if os.name == "nt":
        assert kw["creationflags"] & 0x08000000
    install = Path(app.W.__file__).resolve().parent
    monkeypatch.undo()
    home = tmp_path / "home"
    for v in ("LOCALAPPDATA", "XDG_CACHE_HOME", "HOME", "USERPROFILE"):
        monkeypatch.setenv(v, str(home))
    prof = _app_mod()._profile_dir()
    assert prof.is_dir() and install not in prof.parents and prof.name.endswith("app-profile")


def test_windows_children_get_no_console_window(monkeypatch, tmp_path: Path) -> None:
    """The watcher (and its git children) must not flash a cmd window on Windows."""
    import importlib
    sys.path.insert(0, str(SCRIPT.parent))
    act = importlib.import_module("warren_activity")
    act.W = importlib.import_module("warren")
    calls: list[dict] = []
    monkeypatch.setattr(act.subprocess, "Popen", lambda args, **kw: calls.append(kw))
    assert act.spawn_watch(tmp_path)
    if os.name == "nt":
        assert act.NO_WINDOW == {"creationflags": 0x08000000}
        flags = calls[0]["creationflags"]
        assert flags & 0x08000000 and not flags & 0x00000008  # CREATE_NO_WINDOW, not DETACHED_PROCESS
    else:
        assert act.NO_WINDOW == {} and calls[0]["start_new_session"]


# ── language (English default, Korean first-class) ────────────────────────────

def _hangul(text: str) -> bool:
    return any("\uac00" <= ch <= "\ud7a3" for ch in text)


def test_english_is_the_default_language(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setitem(CLEAN_ENV, "WARREN_LANG", "")  # unset: the default applies
    assert wrn(tmp_path, "setup").returncode == 0
    proto = (tmp_path / ".warren" / "PROTOCOL.md").read_text(encoding="utf-8")
    assert proto.startswith("# Warren rules") and not _hangul(proto)
    rule = wrn(tmp_path, "rule", "--for", "claude").stdout
    assert "You are **claude**" in rule and not _hangul(rule)
    wrn(tmp_path, "join", "claude")
    wrn(tmp_path, "join", "gemini")
    assert any("gemini (" in m["body"] and "joined" in m["body"] for m in box(tmp_path, "claude"))
    r = wrn(tmp_path, "send", "--from", "claude", "--to", "all", "--kind", "done", "--body", "x")
    assert r.returncode == 2 and "End the session through a debate" in r.stderr
    wrn(tmp_path, "debate", "open", "Done", "--from", "claude", "--type", "done", "--body", "all green")
    out = wrn(tmp_path, "debate", "show", "1").stdout
    assert "stance needed" in out and not _hangul(out)
    for name in ("claude", "gemini"):
        assert not any(_hangul(m["body"]) for m in box(tmp_path, name))


def test_korean_via_setup_flag_env_and_existing_protocol(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setitem(CLEAN_ENV, "WARREN_LANG", "")
    ko = tmp_path / "ko"
    ko.mkdir()
    assert wrn(ko, "setup", "--lang", "ko").returncode == 0
    assert json.loads((ko / ".warren" / "config.json").read_text(encoding="utf-8"))["lang"] == "ko"
    assert "# Warren 규칙" in (ko / ".warren" / "PROTOCOL.md").read_text(encoding="utf-8")
    wrn(ko, "join", "claude")
    wrn(ko, "join", "gemini")
    assert any("gemini(" in m["body"] and "합류" in m["body"] for m in box(ko, "claude"))
    assert "당신은 **claude**" in wrn(ko, "rule", "--for", "claude").stdout
    # $WARREN_LANG wins over config for one process; the stored PROTOCOL.md is what `rule` prints
    r = wrn(ko, "send", "--from", "claude", "--to", "all", "--kind", "done", "--body", "x", env={"WARREN_LANG": "en"})
    assert "End the session through a debate" in r.stderr
    # switching an untouched stock PROTOCOL.md to the other language; edited ones are kept
    assert wrn(ko, "setup", "--lang", "en").returncode == 0
    assert (ko / ".warren" / "PROTOCOL.md").read_text(encoding="utf-8").startswith("# Warren rules")
    (ko / ".warren" / "PROTOCOL.md").write_text("# Warren rules\n\nproject edit\n", encoding="utf-8")
    assert "PROTOCOL.md" in wrn(ko, "setup", "--lang", "ko").stdout  # told that it was kept
    assert "project edit" in (ko / ".warren" / "PROTOCOL.md").read_text(encoding="utf-8")

    # a tunnel made before i18n: Korean PROTOCOL.md, no "lang" in config → stays Korean
    old = tmp_path / "old"
    old.mkdir()
    assert wrn(old, "setup", env={"WARREN_LANG": "ko"}).returncode == 0
    assert not (old / ".warren" / "config.json").exists()  # nothing stored: only PROTOCOL.md says Korean
    wrn(old, "join", "x")
    r = wrn(old, "send", "--from", "x", "--to", "all", "--kind", "done", "--body", "x")
    assert "종료 합의는 토론으로" in r.stderr
    assert "End the session" in wrn(old, "send", "--from", "x", "--to", "all", "--kind", "done",
                                                    "--body", "x", env={"AST_LANG": "en_US.UTF-8"}).stderr


def test_language_api_in_process(tmp_path: Path, monkeypatch) -> None:
    sys.path.insert(0, str(SCRIPT.parent))
    import warren as W
    monkeypatch.delenv("WARREN_LANG", raising=False)
    monkeypatch.delenv("AST_LANG", raising=False)
    try:
        assert set(W.MESSAGES["en"]) == set(W.MESSAGES["ko"])  # every message exists in both languages
        assert W.set_lang(None) == "en" and W.t("debate.agree") == "agrees"
        W.add_messages({"en": {"x.hi": "hi {who}"}, "ko": {"x.hi": "안녕 {who}"}})
        assert W.t("x.hi", who="a") == "hi a"
        assert W.set_lang(None, "ko") == "ko" and W.t("x.hi", who="a") == "안녕 a"
        assert W.t("x.only_key") == "x.only_key"
        W.add_messages({"en": {"x.en_only": "fallback"}})
        assert W.t("x.en_only") == "fallback"  # missing Korean falls back to English
        monkeypatch.setenv("WARREN_LANG", "ko-KR")
        assert W.set_lang(None) == "ko"
        monkeypatch.setenv("WARREN_LANG", "fr")
        assert W.set_lang(None) == "en"  # unknown → default
        page = (W.set_lang(None, "ko"), W._page())[1]
        assert 'lang="ko"' in page and "보내기" in page and "@@" not in page
        assert "Send" in (W.set_lang(None, "en"), W._page())[1]
    finally:
        W.set_lang(None, "en")


def test_activity_text_follows_the_language(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setitem(CLEAN_ENV, "WARREN_LANG", "")
    env = {"HOME": str(tmp_path), "USERPROFILE": str(tmp_path)}
    en = wrn(tmp_path, "hook-install", "--list", env=env).stdout
    assert "location" in en and "no hooks (stage 0" in en and not _hangul(en)
    ko = wrn(tmp_path, "hook-install", "--list", env={**env, "WARREN_LANG": "ko"}).stdout
    assert "위치" in ko and "훅 없음" in ko
    r = wrn(tmp_path, "hook-install", "--kind", "aider", env=env)
    assert r.returncode == 2 and "Aider has no tool hooks" in r.stderr and "stage 0" in r.stderr
    assert wrn(tmp_path, "setup").returncode == 0
    wrn(tmp_path, "join", "codex", "--kind", "codex")
    wrn(tmp_path, "join", "gemini")
    (tmp_path / "a.py").write_text("x = 1\n", encoding="utf-8")
    wrn(tmp_path, "lock", "add", "a.py", "--for", "gemini")
    patch = "*** Begin Patch\n*** Update File: a.py\n@@\n-x = 1\n+x = 2\n*** End Patch"
    r = _hook(tmp_path, "codex", {"hook_event_name": "PreToolUse", "session_id": "c1", "cwd": str(tmp_path),
                                  "tool_name": "apply_patch", "tool_input": {"command": patch}})
    assert "is locked by gemini" in json.loads(r.stdout)["hookSpecificOutput"]["permissionDecisionReason"]
