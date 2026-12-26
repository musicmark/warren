"""Work must not get stuck or lost when agents come, go, read late or write at the same moment."""
from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from pathlib import Path

import pytest
from test_consensus import item, later, sweep
from wrnlib import SCRIPT, box, clean_env, git_repo, read_json, sibling, until, warren_module, wrn, wrn_popen


def hook(proj: Path, session: str, event: str, tool: str, inp: dict, env: dict | None = None, **extra) -> str:
    ev = {"hook_event_name": event, "session_id": session, "cwd": str(proj), "tool_name": tool, "tool_input": inp, **extra}
    return wrn(proj, "hook", input_text=json.dumps(ev), env=env).stdout


def denied(out: str) -> str:
    return json.loads(out)["hookSpecificOutput"].get("permissionDecisionReason", "") if out.strip() else ""


# ── the watcher ───────────────────────────────────────────────────────────────

def test_watcher_sweeps_when_every_agent_is_quiet(proj: Path, monkeypatch) -> None:
    act, W = sibling("warren_activity"), warren_module()
    swept, reaped = [], []
    monkeypatch.setattr(act, "SWEEP_SEC", 0.0)
    monkeypatch.setattr(act, "POLL_SEC", 0.01)
    monkeypatch.setattr(W, "_reap", lambda root: reaped.append(1))

    def once(root):
        swept.append(1)
        (root / "activity" / "watch.stop").write_text("stop", encoding="utf-8")
    monkeypatch.setattr(W, "_sweep", once)
    t = time.time()
    monkeypatch.setattr(act, "_watch_tick", lambda *a: None if time.time() - t < 5 else (_ for _ in ()).throw(act._StopWatch()))
    act.watch_run(proj / ".warren")
    assert swept and reaped


def test_watcher_never_takes_gits_index_lock(tmp_path: Path, monkeypatch) -> None:
    """`git status` refreshes the index under .git/index.lock: an agent's `git commit` at that moment would fail."""
    act = sibling("warren_activity")
    git_repo(tmp_path)
    seen, real = [], subprocess.run
    monkeypatch.setattr(act.subprocess, "run", lambda cmd, *a, **k: (seen.append(cmd), real(cmd, *a, **k))[1])
    act._snapshot(tmp_path)
    assert seen and all("--no-optional-locks" in c for c in seen if "status" in c)


# ── reviews ───────────────────────────────────────────────────────────────────

def ask_review(proj: Path, to: str = "gemini", by: str = "claude") -> None:
    wrn(proj, "task", "add", "Parser", "--from", by, "--assign", by)
    assert wrn(proj, "review", "request", "--from", by, "--to", to, "--task", "1", "--body", "check").returncode == 0


def test_review_cannot_take_over_somebody_elses_or_a_finished_task(proj: Path) -> None:
    wrn(proj, "task", "add", "Parser", "--from", "claude", "--assign", "gemini")
    assert wrn(proj, "review", "request", "--from", "claude", "--to", "codex", "--task", "1").returncode == 3
    assert item(proj, "tasks")["status"] == "claimed" and not list((proj / ".warren" / "reviews").glob("*.json"))
    wrn(proj, "task", "update", "1", "--status", "done", "--note", "ok", "--for", "gemini")
    assert wrn(proj, "review", "request", "--from", "gemini", "--to", "codex", "--task", "1").returncode == 3
    assert item(proj, "tasks")["status"] == "done"


def test_done_waits_for_the_pending_review(proj: Path) -> None:
    ask_review(proj)
    r = wrn(proj, "task", "update", "1", "--status", "done", "--note", "looks fine", "--for", "claude")
    assert r.returncode == 3 and "R1" in r.stderr and "gemini" in r.stderr
    wrn(proj, "review", "approve", "1", "--from", "gemini", "--body", "ran it")
    assert item(proj, "tasks")["status"] == "done"


def test_silent_reviewer_is_asked_then_the_author_can_go_on(proj: Path) -> None:
    ask_review(proj)
    later(proj, 6)
    sweep(proj)
    assert any(m["kind"] == "ping" and "R1" in m["body"] for m in box(proj, "gemini"))
    later(proj, 11)
    sweep(proj)
    sweep(proj)
    told = [m for m in box(proj, "claude") if m["ref"] == "R1"]
    assert len(told) == 1 and "gemini" in told[0]["body"]
    assert wrn(proj, "review", "request", "--from", "claude", "--to", "codex", "--task", "1").returncode == 0
    assert item(proj, "reviews")["status"] == "replaced"
    wrn(proj, "review", "approve", "2", "--from", "codex", "--body", "ran it")
    assert item(proj, "tasks")["status"] == "done"


def test_leaving_reviewer_does_not_hold_the_others_approval(proj: Path) -> None:
    ask_review(proj, to="gemini,codex")
    wrn(proj, "review", "approve", "1", "--from", "gemini", "--body", "ran it")
    assert item(proj, "reviews")["status"] == "pending"
    wrn(proj, "leave", "--for", "codex")
    assert item(proj, "reviews")["status"] == "approved" and item(proj, "tasks")["status"] == "done"


def test_changes_for_an_author_that_left_opens_the_task(proj: Path) -> None:
    ask_review(proj)
    wrn(proj, "leave", "--for", "claude")
    wrn(proj, "review", "changes", "1", "--from", "gemini", "--body", "fails on empty input")
    assert item(proj, "tasks")["status"] == "open" and item(proj, "tasks")["owner"] is None


# ── tasks ─────────────────────────────────────────────────────────────────────

def test_waiting_task_of_an_agent_that_left_is_free_again(proj: Path) -> None:
    wrn(proj, "task", "add", "Schema", "--from", "claude", "--assign", "claude")
    wrn(proj, "task", "add", "API", "--from", "claude", "--assign", "gemini", "--after", "1")
    wrn(proj, "leave", "--for", "gemini")
    wrn(proj, "task", "update", "1", "--status", "done", "--note", "ok", "--for", "claude")
    t = item(proj, "tasks", 2)
    assert t["status"] == "open" and t["owner"] is None


def test_next_prefers_work_that_can_go_on_over_a_blocked_task(proj: Path) -> None:
    wrn(proj, "task", "add", "Stuck", "--from", "claude", "--assign", "claude", "--priority", "high")
    wrn(proj, "task", "update", "1", "--status", "blocked", "--note", "needs a key", "--for", "claude")
    assert "#1" in wrn(proj, "task", "next", "--for", "claude").stdout
    wrn(proj, "task", "add", "Free", "--from", "gemini", "--priority", "low")
    assert "#2" in wrn(proj, "task", "next", "--for", "claude").stdout


def test_next_shows_who_waits_for_an_answer_first(proj: Path) -> None:
    ask_review(proj)
    wrn(proj, "check", "--for", "gemini")
    out = wrn(proj, "task", "next", "--for", "gemini").stdout
    assert "R1" in out.splitlines()[0]


# ── debates ───────────────────────────────────────────────────────────────────

def test_agreeing_to_a_proposal_that_was_not_read_is_refused_once(proj: Path) -> None:
    wrn(proj, "debate", "open", "DB", "--from", "claude", "--body", "use sqlite")
    wrn(proj, "check", "--for", "codex")
    wrn(proj, "debate", "propose", "1", "--from", "gemini", "--body", "use postgres")
    r = wrn(proj, "debate", "agree", "1", "--from", "codex", "--body", "sqlite is fine")
    assert r.returncode == 3 and "use postgres" in r.stderr + r.stdout
    assert "codex" not in item(proj, "debates")["stances"]
    assert wrn(proj, "debate", "agree", "1", "--from", "codex", "--body", "postgres is fine").returncode == 0
    wrn(proj, "check", "--for", "claude")
    assert wrn(proj, "debate", "agree", "1", "--from", "claude", "--body", "ok").returncode == 0  # read it as mail
    assert item(proj, "debates")["status"] == "agreed"


def test_new_proposal_does_not_wait_for_agents_known_to_be_away(proj: Path) -> None:
    wrn(proj, "debate", "open", "DB", "--from", "claude", "--body", "use sqlite")
    wrn(proj, "debate", "object", "1", "--from", "codex", "--body", "no")
    p = proj / ".warren" / "agents" / "codex.json"
    p.write_text(json.dumps({**read_json(p), "absent": True}), encoding="utf-8")
    wrn(proj, "debate", "propose", "1", "--from", "claude", "--body", "use postgres")
    wrn(proj, "check", "--for", "gemini")
    wrn(proj, "debate", "agree", "1", "--from", "gemini", "--body", "ok")
    d = item(proj, "debates")
    assert d["status"] == "agreed" and list(d["absent"]) == ["codex"]


# ── locks ─────────────────────────────────────────────────────────────────────

@pytest.fixture()
def duo(tmp_path: Path) -> Path:
    git_repo(tmp_path, {"src/a.py": "x\n", "src/deep/b.py": "y\n", "main.py": "z\n"})
    wrn(tmp_path, "setup")
    for n in ("ann", "bob"):
        wrn(tmp_path, "join", n, "--kind", "claude", env={"CLAUDE_CODE_SESSION_ID": n})
    return tmp_path


def test_a_locked_folder_covers_the_files_in_it(duo: Path) -> None:
    wrn(duo, "lock", "add", "src", "--for", "ann")
    for f in ("src/a.py", "src/deep/b.py", "src/new.py"):
        assert "ann" in denied(hook(duo, "bob", "PreToolUse", "Write", {"file_path": f, "content": "1\n"})), f
        assert not denied(hook(duo, "ann", "PreToolUse", "Write", {"file_path": f, "content": "1\n"}))
    assert not denied(hook(duo, "bob", "PreToolUse", "Write", {"file_path": "main.py", "content": "z\n1\n"}))
    assert wrn(duo, "lock", "add", "src/a.py", "--for", "bob").returncode == 3
    wrn(duo, "lock", "release", "src", "--for", "ann")
    wrn(duo, "lock", "add", "src/deep/b.py", "--for", "bob")
    assert wrn(duo, "lock", "add", "src", "--for", "ann").returncode == 3  # somebody holds a file in it


def test_lock_patterns_are_expanded(duo: Path) -> None:
    """PowerShell and cmd pass `src/*.py` on as it is: a lock named `src/*.py` would protect nothing."""
    wrn(duo, "lock", "add", "src/*.py", "--for", "ann")
    assert "src/a.py" in wrn(duo, "lock", "list").stdout and "*" not in wrn(duo, "lock", "list").stdout
    assert wrn(duo, "lock", "add", "nothing/*.py", "--for", "ann").returncode == 2


# ── who is calling ────────────────────────────────────────────────────────────

def test_warren_agent_names_the_editor_for_the_lock_guard_too(duo: Path) -> None:
    wrn(duo, "join", "cal", "--kind", "claude")  # joined by hand, not from a session
    wrn(duo, "lock", "add", "main.py", "--for", "ann")
    env = {"WARREN_AGENT": "cal"}
    assert "ann" in denied(hook(duo, "s-unknown", "PreToolUse", "Write", {"file_path": "main.py", "content": "1\n"}, env=env))


def test_subagents_that_name_themselves_are_told_apart(duo: Path) -> None:
    """Two subagents of one session work as two agents: Warren learns their name from their first `wrn` call."""
    for n, sub in (("sub1", "a1"), ("sub2", "a2")):
        wrn(duo, "join", n, "--kind", "claude", env={"CLAUDE_CODE_SESSION_ID": "ann"})
        cmd = {"command": f"cd . && wrn task next --from {n}"}
        hook(duo, "ann", "PreToolUse", "Bash", cmd, agent_id=sub)
    assert not denied(hook(duo, "ann", "PreToolUse", "Write", {"file_path": "main.py", "content": "one = 1\n"}, agent_id="a1"))
    (duo / "main.py").write_text("one = 1\n", encoding="utf-8")
    hook(duo, "ann", "PostToolUse", "Write", {"file_path": "main.py", "content": "one = 1\n"}, agent_id="a1")
    why = denied(hook(duo, "ann", "PreToolUse", "Edit", {"file_path": "main.py", "old_string": "one = 1", "new_string": "one = 2"}, agent_id="a2"))
    assert "sub1" in why
    wrn(duo, "send", "--from", "bob", "--to", "sub2", "--body", "psst")
    wrn(duo, "send", "--from", "bob", "--to", "ann", "--body", "for the lead")
    out = hook(duo, "ann", "PostToolUse", "Read", {"file_path": "main.py"}, agent_id="a2")
    assert "psst" in out and "for the lead" not in out
    assert hook(duo, "ann", "PostToolUse", "Read", {"file_path": "main.py"}, agent_id="a3") == ""  # unknown subagent


def test_subagents_that_join_first_do_not_become_the_lead(tmp_path: Path) -> None:
    wrn(tmp_path, "setup")
    sess = {"CLAUDE_CODE_SESSION_ID": "lead"}
    for n in ("sub1", "sub2"):
        cmd = {"command": f'wrn join {n} --kind claude --role "x"'}
        hook(tmp_path, "lead", "PreToolUse", "Bash", cmd, agent_id=n)
        wrn(tmp_path, "join", n, "--kind", "claude", env=sess)
        hook(tmp_path, "lead", "PostToolUse", "Bash", cmd, agent_id=n)
    wrn(tmp_path, "check", "--for", "sub1")
    wrn(tmp_path, "send", "--from", "sub2", "--to", "sub1", "--body", "for sub1")
    assert hook(tmp_path, "lead", "PostToolUse", "Read", {"file_path": "a"}) == ""  # the lead's own call
    assert wrn(tmp_path, "check", env=sess).returncode == 2  # and it is nobody until it joins
    assert "for sub1" in hook(tmp_path, "lead", "PostToolUse", "Read", {"file_path": "a"}, agent_id="sub1")
    wrn(tmp_path, "join", "boss", "--kind", "claude", env=sess)
    assert "boss" in wrn(tmp_path, "check", env=sess).stdout


def test_same_claude_process_gets_its_name_back_after_clear(tmp_path: Path) -> None:
    """/clear starts a new session id in the same process; a crashed session's process is gone."""
    wrn(tmp_path, "setup")
    me = str(os.getpid())
    wrn(tmp_path, "join", "claude", "--kind", "claude", env={"CLAUDE_CODE_SESSION_ID": "one", "CLAUDE_PID": me})
    assert wrn(tmp_path, "join", "claude", env={"CLAUDE_CODE_SESSION_ID": "two", "CLAUDE_PID": me}).returncode == 0
    p = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
    try:
        env = {"CLAUDE_CODE_SESSION_ID": "three", "CLAUDE_PID": str(p.pid)}
        assert wrn(tmp_path, "join", "claude", env=env).returncode == 3  # taken: that process is alive
        wrn(tmp_path, "join", "claude-2", "--kind", "claude", env=env)
        assert wrn(tmp_path, "join", "claude-2", env={"CLAUDE_CODE_SESSION_ID": "four", "CLAUDE_PID": me}).returncode == 3
    finally:
        p.kill()
        p.wait()
    assert wrn(tmp_path, "join", "claude-2", env={"CLAUDE_CODE_SESSION_ID": "four", "CLAUDE_PID": me}).returncode == 0


# ── waiting ───────────────────────────────────────────────────────────────────

def test_wait_ends_when_the_agent_leaves(proj: Path) -> None:
    wrn(proj, "check", "--for", "gemini")
    p = wrn_popen(proj, "wait", "--for", "gemini", "--poll", "0.05", stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    W = warren_module()
    assert until(lambda: W._is_waiting(proj / ".warren", "gemini"))
    wrn(proj, "leave", "--for", "gemini")
    try:
        assert p.wait(timeout=15) == 0
    finally:
        p.kill()


def test_wait_ends_with_the_session_it_belongs_to(proj: Path) -> None:
    """A wait that outlives its Claude would keep the agent 'alive' and swallow its mail."""
    wrn(proj, "check", "--for", "gemini")
    parent = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
    p = wrn_popen(proj, "wait", "--for", "gemini", "--poll", "0.05", env={"CLAUDE_PID": str(parent.pid)},
                  stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    try:
        assert until(lambda: warren_module()._is_waiting(proj / ".warren", "gemini"))
        parent.kill()
        parent.wait()
        p.wait(timeout=15)
        wrn(proj, "send", "--from", "claude", "--to", "gemini", "--body", "still there?")
        assert "still there?" in wrn(proj, "check", "--for", "gemini").stdout
    finally:
        p.kill()


def test_silent_speaker_loses_the_floor(proj: Path) -> None:
    wrn(proj, "floor", "on")
    wrn(proj, "floor", "request", "--for", "claude")
    f = proj / ".warren" / "floor.json"
    f.write_text(json.dumps({**read_json(f), "queue": ["claude", "gemini"], "head_at": "2026-01-01T00:00:00Z"}), encoding="utf-8")
    later(proj, 6)
    sweep(proj)
    later(proj, 11)
    sweep(proj)
    assert read_json(f)["queue"] == ["gemini"]


def test_task_of_a_silent_owner_is_freed_when_somebody_asked_and_waits(proj: Path) -> None:
    """Seen in a real run: one Claude died holding a task, the others only wrote to it and waited for two hours."""
    root, W = proj / ".warren", warren_module()
    wrn(proj, "task", "add", "Receipt", "--from", "claude", "--assign", "gemini")
    wrn(proj, "check", "--for", "gemini")
    later(proj, 30)
    sweep(proj)
    assert item(proj, "tasks", 1)["owner"] == "gemini"  # nobody asked: a long quiet step is fine
    wrn(proj, "send", "--from", "claude", "--to", "gemini", "--body", "where are you?")
    later(proj, 6)
    sweep(proj)
    assert not read_json(root / "agents" / "gemini.json").get("asked_at")  # asked, but the one who asked is busy elsewhere
    wrn(proj, "check", "--for", "claude")
    with W._wait_lock(root, "claude"):
        sweep(proj)
        assert "task #1" in box(proj, "gemini")[-1]["body"]
        wrn(proj, "send", "--from", "codex", "--to", "gemini", "--body", "me too")  # must not start the clock over
        later(proj, 11)
        sweep(proj)
    t = item(proj, "tasks", 1)
    assert (t["status"], t["owner"]) == ("open", None)
    assert "task #1" in box(proj, "claude")[-1]["body"]
    assert next(x for x in wrn(proj, "agents").stdout.splitlines() if x.startswith("gemini")).count("absent") == 1
    status = wrn(proj, "status").stdout
    assert "[absent]" in status and "2 live / 3" in status


def test_task_next_with_nothing_to_do_says_why(proj: Path) -> None:
    en = {"WARREN_LANG": "en"}
    assert "before it" not in wrn(proj, "task", "next", "--for", "claude", env=en).stdout
    wrn(proj, "task", "add", "First", "--from", "gemini", "--assign", "gemini")
    wrn(proj, "task", "add", "Second", "--from", "gemini", "--after", "1")
    assert "#2" in wrn(proj, "task", "next", "--for", "claude", env=en).stdout


def test_claiming_a_taken_task_says_what_happens_next(proj: Path) -> None:
    wrn(proj, "task", "add", "Receipt", "--from", "claude", "--assign", "gemini")
    r = wrn(proj, "task", "claim", "1", "--from", "codex")
    assert r.returncode == 3 and "wrn wait" in r.stderr and "frees" in r.stderr


# ── what agents typed in a real run ───────────────────────────────────────────

def test_naming_yourself_is_accepted_by_commands_that_only_show(proj: Path) -> None:
    wrn(proj, "task", "add", "A", "--from", "claude")
    wrn(proj, "review", "request", "--from", "claude", "--to", "gemini", "--body", "b")
    wrn(proj, "poll", "create", "P", "--options", "a,b", "--from", "claude")
    wrn(proj, "debate", "open", "D", "--from", "claude", "--body", "b")
    for kind in ("task", "review", "poll", "debate"):
        assert wrn(proj, kind, "list", "--from", "gemini").returncode == 0
        assert wrn(proj, kind, "show", "1", "--for", "gemini").returncode == 0
    for cmd in ("status", "agents", "log", "decisions", "forum"):
        assert wrn(proj, cmd, "--from", "gemini").returncode == 0, cmd


def test_who_lists_the_agents(proj: Path) -> None:
    r = subprocess.run([sys.executable, str(SCRIPT), "who"], cwd=proj, env=clean_env(), capture_output=True, text=True,
                       encoding="utf-8", check=False)
    assert r.returncode == 0 and "gemini" in r.stdout


def test_reading_somebodys_reports_does_not_rename_a_subagent(proj: Path) -> None:
    W = warren_module()
    assert not W._NAMED.search("wrn progress-log --from gemini")
    assert W._NAMED.search("wrn send --from gemini --to claude --body x").group(1) == "gemini"


def test_shared_file_notice_and_lock_list_name_the_lines(proj: Path) -> None:
    root, W = proj / ".warren", warren_module()
    W.set_lang(root)
    f = proj / "shop.py"
    f.write_text("one = 1\ntwo = 2\nthree = 3\nfour = 4\n", encoding="utf-8")

    def change(me: str, old: str, new: str) -> None:
        def preview(name, text):
            return text.replace(old, new)
        with W._locked(root):
            why, _ = W._try_claim(root, me, ["shop.py"], False, preview)
        assert why is None
        f.write_text(preview("", f.read_text(encoding="utf-8")), encoding="utf-8")
        locks = read_json(root / "locks.json")
        locks["shop.py"]["by"][me]["saving"] = 0
        (root / "locks.json").write_text(json.dumps(locks), encoding="utf-8")
    change("gemini", "two = 2\n", "two = 22\ntwo_more = 23\n")
    change("claude", "four = 4", "four = 44")
    assert "gemini (" in box(proj, "claude")[-1]["body"] and "2-3" in box(proj, "claude")[-1]["body"]
    out = wrn(proj, "lock", "list", env={"WARREN_LANG": "en"}).stdout
    assert "gemini (lines 2-3)" in out and "claude (lines 5)" in out


# ── messages and settings ─────────────────────────────────────────────────────

def test_user_message_reaches_agents_that_were_quiet_for_long(proj: Path) -> None:
    p = proj / ".warren" / "agents" / "codex.json"
    p.write_text(json.dumps({**read_json(p), "stale": True}), encoding="utf-8")
    assert wrn(proj, "say", "new plan").returncode == 0
    assert any(m["body"] == "new plan" for m in box(proj, "codex"))


def test_sender_hears_that_the_other_one_is_away(proj: Path) -> None:
    p = proj / ".warren" / "agents" / "codex.json"
    p.write_text(json.dumps({**read_json(p), "stale": True}), encoding="utf-8")
    out = wrn(proj, "send", "--from", "claude", "--to", "codex,gemini", "--body", "hi", env={"WARREN_LANG": "en"}).stdout
    assert "codex" in out.splitlines()[-1] and "away" in out


def test_odd_settings_and_encodings_do_not_break_commands(proj: Path) -> None:
    (proj / ".warren" / "config.json").write_text('{"stale_minutes": "soon", "absent_minutes": null, "activity_days": "x"}', encoding="utf-8")
    wrn(proj, "debate", "open", "Done", "--type", "done", "--from", "claude", "--body", "b")
    for args in (("status", "--reap"), ("debate", "agree", "1", "--from", "gemini"), ("doctor",)):
        assert "Traceback" not in wrn(proj, *args).stderr, args
    (proj / ".warren" / "config.json").write_text("[1]", encoding="utf-8")
    assert "Traceback" not in wrn(proj, "status", "--reap").stderr
    (proj / "note.txt").write_bytes("안녕 utf16".encode("utf-16"))  # what `>` writes in Windows PowerShell
    r = wrn(proj, "send", "--from", "claude", "--to", "gemini", "--file", "note.txt")
    assert r.returncode == 0 and "안녕 utf16" in box(proj, "gemini")[-1]["body"]
