"""CLI commands and sub-actions that test_warren.py does not exercise."""
from __future__ import annotations

import argparse
from pathlib import Path

import pytest

from wrnlib import box, read_json, warren_module, wrn


def _subcommands() -> dict[str, list[str]]:
    p = warren_module().build_parser()
    out: dict[str, list[str]] = {}
    for a in p._actions:
        if isinstance(a, argparse._SubParsersAction):
            for name, sp in a.choices.items():
                out[name] = [c for x in sp._actions if x.dest == "action" and x.choices for c in x.choices]
    return out


SUBCOMMANDS = _subcommands()


def test_parser_knows_every_documented_command() -> None:
    expected = {"setup", "rule", "join", "leave", "agents", "status", "log", "reap", "decisions", "send", "check",
                "wait", "say", "floor", "task", "review", "ask", "answer", "resolve", "forum", "thread", "poll",
                "debate", "lock", "worktree", "graph", "progress", "progress-log", "hook", "hook-install",
                "activity", "watch", "shell", "serve", "app", "mcp", "helper"}
    assert expected <= set(SUBCOMMANDS), expected - set(SUBCOMMANDS)


@pytest.mark.parametrize("cmd", sorted(SUBCOMMANDS))
def test_every_subcommand_has_help(cmd: str, tmp_path: Path) -> None:
    r = wrn(tmp_path, cmd, "--help")
    assert r.returncode == 0 and "usage:" in r.stdout and not r.stderr, (cmd, r.stderr)


def test_unknown_command_and_bad_choice_are_usage_errors(tmp_path: Path) -> None:
    assert wrn(tmp_path, "frobnicate").returncode == 2
    assert wrn(tmp_path, "floor", "sideways").returncode == 2


def test_log_shows_tail_of_transcript(proj: Path) -> None:
    for i in range(3):
        wrn(proj, "send", "--from", "claude", "--to", "gemini", "--body", f"line-{i}")
    out = wrn(proj, "log").stdout
    assert out.index("line-0") < out.index("line-1") < out.index("line-2")
    tail = wrn(proj, "log", "-n", "2").stdout
    assert "line-2" in tail and "line-0" not in tail


def test_floor_show_and_reset(proj: Path) -> None:
    assert "(empty)" in wrn(proj, "floor", "show").stdout
    r = wrn(proj, "floor", "request", "--for", "claude")  # off by default: agents just answer
    assert r.returncode == 2 and "wrn floor on" in r.stderr
    assert wrn(proj, "floor", "on").returncode == 0
    assert wrn(proj, "floor", "request", "--for", "claude", "--timeout", "1").returncode == 0
    assert "floor queue: claude" in wrn(proj, "floor", "show").stdout
    assert wrn(proj, "floor", "done", "--for", "gemini").returncode == 0  # not queued: harmless
    assert wrn(proj, "floor", "reset").returncode == 0
    assert "(empty)" in wrn(proj, "floor", "show").stdout
    assert wrn(proj, "floor", "request", "--for", "nobody", "--timeout", "1").returncode == 2


def test_review_list_and_show(proj: Path) -> None:
    wrn(proj, "task", "add", "T", "--from", "claude")
    wrn(proj, "review", "request", "--from", "claude", "--to", "gemini", "--task", "1", "--commit", "abc123",
        "--body", "please look")
    listing = wrn(proj, "review", "list").stdout
    assert "R1" in listing and "pending" in listing and "gemini" in listing
    shown = wrn(proj, "review", "show", "1").stdout
    assert "abc123" in shown and "please look" in shown
    assert wrn(proj, "review", "show", "9").returncode != 0
    assert wrn(proj, "review", "request", "--from", "claude", "--to", "nobody", "--body", "x").returncode != 0


def test_poll_list_and_show(proj: Path) -> None:
    wrn(proj, "poll", "create", "Lang", "--from", "claude", "--options", "py,go")
    assert wrn(proj, "poll", "vote", "1", "go", "--from", "gemini").returncode == 2  # a vote needs its reason
    assert wrn(proj, "poll", "vote", "1", "go", "--from", "gemini", "--body", "one binary").returncode == 0
    assert "P1" in wrn(proj, "poll", "list").stdout and "1/3" in wrn(proj, "poll", "list").stdout
    shown = wrn(proj, "poll", "show", "1").stdout
    assert "go" in shown and "gemini" in shown and "codex" in shown  # codex still owes a vote
    assert wrn(proj, "poll", "create", "One", "--from", "claude", "--options", "only").returncode == 2


def test_debate_say_and_list(proj: Path) -> None:
    wrn(proj, "debate", "open", "Schema", "--from", "claude", "--body", "use sqlite")
    assert wrn(proj, "debate", "say", "1", "--from", "gemini", "--body", "what about pg").returncode == 0
    assert "what about pg" in wrn(proj, "debate", "show", "1").stdout
    listing = wrn(proj, "debate", "list").stdout
    assert "D1" in listing and "open" in listing
    d = read_json(proj / ".warren" / "debates" / "1.json")
    assert d["status"] == "open" and "gemini" not in d["stances"]  # talking is not a stance
    assert wrn(proj, "debate", "agree", "7", "--from", "gemini").returncode != 0


def test_lock_release_and_user_force(proj: Path) -> None:
    wrn(proj, "lock", "add", "a.py", "b.py", "--for", "claude", "--note", "refactor")
    assert "refactor" in wrn(proj, "lock", "list").stdout
    assert wrn(proj, "lock", "release", "a.py", "--for", "gemini", "--force").returncode == 3  # only the user may force
    assert wrn(proj, "lock", "release", "a.py", "--for", "user", "--force").returncode == 0
    assert wrn(proj, "lock", "release", "b.py", "--for", "claude").returncode == 0
    assert wrn(proj, "lock", "list").stdout == ""
    assert wrn(proj, "lock", "add", "--for", "claude").returncode == 2  # no paths


def test_status_summarises_the_board(proj: Path) -> None:
    wrn(proj, "task", "add", "Urgent", "--from", "claude", "--priority", "high")
    wrn(proj, "ask", "Why?", "--from", "gemini")
    wrn(proj, "poll", "create", "P", "--from", "claude", "--options", "a,b")
    wrn(proj, "lock", "add", "x.py", "--for", "codex")
    wrn(proj, "send", "--from", "codex", "--to", "user", "--body", "hi")
    out = wrn(proj, "status").stdout
    for frag in ("agents:", "claude", "Urgent", "open questions: 1", "open polls: P1", "locks: 1",
                 "user mailbox unread: 1"):
        assert frag in out, (frag, out)


def test_progress_status_commit_and_tail(proj: Path) -> None:
    for i in range(3):
        assert wrn(proj, "progress", "--from", "claude", "--task", f"R{i}", "--status", "done", "--commit", f"c{i}",
                   "--body", f"step {i}").returncode == 0
    out = wrn(proj, "progress-log", "--tail", "1").stdout
    assert "step 2" in out and "`c2`" in out and "step 0" not in out
    assert "step 1" in wrn(proj, "progress-log", "--task", "R1").stdout
    assert wrn(proj, "progress", "--from", "nobody", "--body", "x").returncode == 2


def test_decisions_empty_then_filled(proj: Path) -> None:
    r = wrn(proj, "decisions")
    assert r.returncode == 0
    wrn(proj, "poll", "create", "DB", "--from", "claude", "--options", "a,b")
    wrn(proj, "poll", "decide", "1", "a", "--from", "user")
    assert "DB" in wrn(proj, "decisions").stdout


def test_reap_honours_minutes_and_config(proj: Path) -> None:
    assert "stale: -" in wrn(proj, "reap", "--minutes", "999").stdout
    wrn(proj, "task", "add", "t", "--from", "claude", "--assign", "codex")
    (proj / ".warren" / "config.json").write_text('{"stale_minutes": 0}', encoding="utf-8")
    out = wrn(proj, "reap").stdout
    assert "codex" in out
    assert read_json(proj / ".warren" / "tasks" / "1.json")["status"] == "open"
    assert any("stale" in m["body"] for m in box(proj, "claude"))


def test_rule_prints_protocol_for_agent(proj: Path) -> None:
    out = wrn(proj, "rule", "--for", "gemini").stdout
    assert "--from gemini" in out and "<me>" not in out


def test_leave_unknown_and_rejoin(proj: Path) -> None:
    assert wrn(proj, "leave", "--for", "nobody").returncode == 2
    assert wrn(proj, "leave", "--for", "codex").returncode == 0
    assert wrn(proj, "join", "codex", "--kind", "codex").returncode == 0
    assert "codex" in wrn(proj, "agents").stdout


def test_join_validates_names(proj: Path) -> None:
    for bad in ("-dash", "a" * 40, "user", "sp ace"):
        assert wrn(proj, "join", bad).returncode in (2, 3), bad


def test_body_flag_conflicts_and_empty_body(proj: Path) -> None:
    assert wrn(proj, "send", "--from", "claude", "--to", "gemini").returncode == 2  # no body anywhere
    assert wrn(proj, "send", "--from", "claude", "--to", "gemini", "--body", "-", input_text="").returncode == 2


def test_runner_env_override_and_removal(tmp_path: Path) -> None:
    """wrn(env=...) adds or (with None) removes variables for one call, in-process and as a subprocess."""
    import os
    from wrnlib import wrn_proc
    assert wrn(tmp_path, "setup").returncode == 0
    assert wrn(tmp_path, "join", "claude").returncode == 0
    for run in (wrn, wrn_proc):
        assert run(tmp_path, "check", env={"WARREN_AGENT": "claude"}).returncode == 0
        assert run(tmp_path, "check", env={"WARREN_AGENT": None}).returncode == 2  # who? no agent given
    assert "WARREN_AGENT" not in os.environ and os.environ["WARREN_NO_WATCH"] == "1"


def test_until_retries_transient_read_errors() -> None:
    from wrnlib import until
    calls = iter([PermissionError(13, "in use"), ValueError("half-written"), "ok"])

    def pred():
        v = next(calls)
        if isinstance(v, Exception):
            raise v
        return v
    assert until(pred, timeout=5, interval=0) == "ok"
    with pytest.raises(PermissionError):
        until(lambda: (_ for _ in ()).throw(PermissionError(13, "x")), timeout=0.05, interval=0.01)


def test_ids_accept_the_prefixes_warren_prints(proj: Path) -> None:
    """Warren shows debates as D1, reviews as R1, tasks as #1: those forms must work as ids too."""
    assert wrn(proj, "debate", "open", "ship?", "--from", "claude", "--body", "proposal").returncode == 0
    for form in ("D1", "d1", "#1", "1"):
        r = wrn(proj, "debate", "show", form)
        assert r.returncode == 0 and "ship?" in r.stdout, (form, r.stdout, r.stderr)
    assert wrn(proj, "task", "add", "t1", "--from", "claude").returncode == 0
    assert wrn(proj, "task", "show", "#1").returncode == 0
    bad = wrn(proj, "debate", "show", "D-1")
    assert bad.returncode != 0 and "invalid id" in bad.stderr
