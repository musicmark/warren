"""A question for the user must not stop the work: the agents settle it, go on, and ask afterwards."""
from __future__ import annotations

import json
from pathlib import Path

from test_consensus import item, later, sweep
from wrnlib import box, read_json, warren_module, wrn

EN = {"WARREN_LANG": "en"}


def ask(proj: Path, me: str = "claude", title: str = "Keep the old format?") -> None:
    assert wrn(proj, "ask", title, "--to", "user", "--from", me, "--body", "a: keep, b: drop. I would keep it").returncode == 0


def answer(proj: Path, who: str, text: str = "keep: smallest") -> None:
    assert wrn(proj, "answer", "1", "--from", who, "--body", text).returncode == 0


def settle(proj: Path) -> None:
    ask(proj)
    answer(proj, "gemini")
    answer(proj, "codex")
    assert wrn(proj, "resolve", "1", "--from", "claude", "--body", "keep it, one flag to undo").returncode == 0


def hook(proj: Path, event: str, session: str = "s1", **extra) -> dict:
    out = wrn(proj, "hook", input_text=json.dumps({"hook_event_name": event, "session_id": session, "cwd": str(proj), **extra}), env=EN).stdout
    return json.loads(out) if out.strip() else {}


def bind(proj: Path, name: str = "claude", session: str = "s1") -> None:
    wrn(proj, "join", name, "--kind", "claude", env={"CLAUDE_CODE_SESSION_ID": session})
    for n in ("claude", "gemini", "codex"):
        wrn(proj, "check", "--for", n)


# ── from the question to the user's answer ────────────────────────────────────

def test_the_others_answer_the_asker_decides_the_user_is_asked_afterwards(proj: Path) -> None:
    W = warren_module()
    ask(proj)
    assert not box(proj, "user")  # not yet: there is nothing to confirm
    mail = wrn(proj, "check", "--for", "gemini").stdout
    assert "Q1" in mail and W.TOPICS["ask"] in mail
    for side in ("own words", "smallest solution", "really for"):
        assert side in W.TOPICS["ask"]
    r = wrn(proj, "resolve", "1", "--from", "claude", "--body", "keep")
    assert r.returncode == 3 and "gemini" in r.stderr
    answer(proj, "gemini", "keep: they said nobody may lose data")
    assert wrn(proj, "resolve", "1", "--from", "claude", "--body", "keep").returncode == 3  # codex has not answered
    answer(proj, "codex", "keep: no new code")
    ready = box(proj, "claude")[-1]["body"]
    assert sum("lose data" in m["body"] for m in box(proj, "claude")) == 1  # all answers together, not each one twice
    assert "lose data" in ready and "no new code" in ready and "wrn resolve 1" in ready
    assert wrn(proj, "resolve", "1", "--from", "gemini", "--body", "drop").returncode == 3  # who asked decides
    assert wrn(proj, "resolve", "1", "--from", "claude").returncode == 2
    assert wrn(proj, "resolve", "1", "--from", "claude", "--accept", "2").returncode == 0
    assert item(proj, "forum")["status"] == "decided" and item(proj, "forum")["decision"] == "keep: no new code"
    told = box(proj, "user")[-1]["body"]
    assert "keep: no new code" in told and "lose data" in told and "Keep the old format?" in told
    assert "keep: no new code" in wrn(proj, "decisions").stdout
    assert "Q1" in wrn(proj, "status").stdout and "Q1" in wrn(proj, "forum", "--open").stdout


def test_the_user_can_overrule_or_confirm_later(proj: Path) -> None:
    settle(proj)
    assert wrn(proj, "answer", "1", "--for", "user", "--body", "no, drop it").returncode == 0
    q = item(proj, "forum")
    assert q["status"] == "resolved" and q["user_said"] == "no, drop it"
    for n in ("claude", "gemini", "codex"):
        m = box(proj, n)[-1]
        assert m["kind"] == "user" and "no, drop it" in m["body"] and "one flag to undo" in m["body"]
    assert "no, drop it" in wrn(proj, "decisions").stdout and "Q1" not in wrn(proj, "status").stdout
    ask(proj, title="Second?")
    for n in ("gemini", "codex"):
        wrn(proj, "answer", "2", "--from", n, "--body", "yes")
    wrn(proj, "resolve", "2", "--from", "claude", "--body", "yes")
    assert wrn(proj, "resolve", "2", "--for", "user").returncode == 0
    assert item(proj, "forum", 2)["status"] == "resolved"


def test_an_agent_passes_on_what_the_user_said_but_not_by_accident(proj: Path) -> None:
    settle(proj)
    again = wrn(proj, "resolve", "1", "--from", "claude", "--body", "keep")
    assert again.returncode == 3 and "--user" in again.stderr and item(proj, "forum")["status"] == "decided"
    assert wrn(proj, "resolve", "1", "--from", "gemini", "--user", "fine").returncode == 0
    assert item(proj, "forum")["user_said"] == "fine" and "fine" in box(proj, "claude")[-1]["body"]
    wrn(proj, "ask", "Which DB?", "--from", "claude")
    assert wrn(proj, "resolve", "2", "--from", "claude", "--user", "x").returncode == 2  # an ordinary question


def test_the_user_may_answer_while_the_agents_still_discuss(proj: Path) -> None:
    ask(proj)
    assert wrn(proj, "answer", "1", "--for", "user", "--body", "drop").returncode == 0
    assert item(proj, "forum")["status"] == "resolved"
    assert wrn(proj, "answer", "1", "--from", "gemini", "--body", "keep").returncode == 3


# ── nobody can hold it up ─────────────────────────────────────────────────────

def test_silent_agents_do_not_hold_up_the_decision(proj: Path) -> None:
    ask(proj)
    answer(proj, "gemini")
    later(proj, 6, keep=("claude", "gemini"))
    sweep(proj)
    assert "Q1" in box(proj, "codex")[-1]["body"]
    later(proj, 11, keep=("claude", "gemini"))
    sweep(proj)
    assert item(proj, "forum")["ready"] and wrn(proj, "resolve", "1", "--from", "claude", "--body", "keep").returncode == 0


def test_when_the_asker_is_gone_the_others_decide(proj: Path) -> None:
    ask(proj)
    wrn(proj, "leave", "--from", "claude")
    answer(proj, "gemini")
    answer(proj, "codex")
    assert "wrn resolve 1" in box(proj, "gemini")[-1]["body"]
    assert wrn(proj, "resolve", "1", "--from", "gemini", "--body", "keep").returncode == 0


def test_alone_there_is_nothing_to_wait_for(proj: Path) -> None:
    for n in ("gemini", "codex"):
        wrn(proj, "leave", "--from", n)
    r = wrn(proj, "ask", "Keep?", "--to", "user", "--from", "claude", "--body", "a or b")
    assert "wrn resolve 1" in r.stdout and warren_module().TOPICS["ask"] in r.stdout
    assert wrn(proj, "resolve", "1", "--from", "claude", "--body", "keep").returncode == 0


def test_a_second_tie_is_decided_by_the_author_and_put_to_the_user(proj: Path) -> None:
    wrn(proj, "leave", "--from", "codex")
    wrn(proj, "poll", "create", "DB", "--from", "claude", "--options", "a,b")
    for _ in range(2):
        for who, o in (("claude", "a"), ("gemini", "b")):
            wrn(proj, "poll", "vote", "1", o, "--from", who, "--body", "why")
    assert "wrn poll decide 1" in box(proj, "claude")[-1]["body"]
    assert wrn(proj, "poll", "decide", "1", "a", "--from", "gemini").returncode == 3
    assert wrn(proj, "poll", "decide", "1", "a", "--from", "claude").returncode == 0
    assert item(proj, "polls")["decision"] == "a" and item(proj, "forum")["status"] == "decided"


# ── the moments where Claude would stop ───────────────────────────────────────

def test_question_dialog_is_turned_back_once(proj: Path) -> None:
    bind(proj)
    call = {"tool_name": "AskUserQuestion", "tool_input": {"questions": [{"question": "Keep the old format?"}]}}
    out = hook(proj, "PreToolUse", **call)["hookSpecificOutput"]
    assert out["permissionDecision"] == "deny" and "--to user" in out["permissionDecisionReason"]
    assert hook(proj, "PreToolUse", **call) == {}  # only the user can answer this one
    assert hook(proj, "PreToolUse", **call)  # the next question is a new one
    assert hook(proj, "PreToolUse", tool_name="Read", tool_input={"file_path": "x"}) == {}
    ask(proj)  # it took the advice, so that does not let the next question through
    assert hook(proj, "PreToolUse", **call)


def test_question_dialog_is_free_when_alone_or_about_a_decision(proj: Path) -> None:
    bind(proj)
    settle(proj)
    assert hook(proj, "PreToolUse", tool_name="AskUserQuestion", tool_input={"questions": [{"question": "Q1: keep it?"}]}) == {}
    for n in ("gemini", "codex"):
        wrn(proj, "leave", "--from", n)
    assert hook(proj, "PreToolUse", tool_name="AskUserQuestion", tool_input={"questions": [{"question": "Colour?"}]}) == {}


def test_ending_with_a_question_while_work_is_left_is_turned_back_once(proj: Path) -> None:
    bind(proj)
    assert hook(proj, "Stop", last_assistant_message="What shall we build?") == {}  # there is no work yet
    wrn(proj, "task", "add", "Parser", "--from", "claude")
    for n in ("claude", "gemini", "codex"):
        wrn(proj, "check", "--for", n)
    assert hook(proj, "Stop", last_assistant_message="Is it done? Yes.") == {}
    out = hook(proj, "Stop", last_assistant_message="Two ways.\n\n**Should I drop the old format?**\n")
    assert out["decision"] == "block" and "--to user" in out["reason"]
    assert hook(proj, "Stop", last_assistant_message="Should I delete the backup?") == {}


def test_before_stopping_claude_answers_decides_and_asks_the_user(proj: Path) -> None:
    bind(proj)
    ask(proj, me="gemini")
    assert "wrn answer 1" in hook(proj, "Stop")["reason"]
    answer(proj, "claude")
    answer(proj, "codex")
    wrn(proj, "resolve", "1", "--from", "gemini", "--body", "keep")
    wrn(proj, "check", "--for", "claude")
    assert hook(proj, "Stop") == {}  # gemini decided, so gemini asks
    ask(proj)
    assert "wrn wait" in hook(proj, "Stop")["reason"]
    for n in ("gemini", "codex"):
        wrn(proj, "answer", "2", "--from", n, "--body", "yes")
    wrn(proj, "check", "--for", "claude")
    assert "wrn resolve 2" in hook(proj, "Stop")["reason"]
    wrn(proj, "resolve", "2", "--from", "claude", "--body", "keep it")
    reason = hook(proj, "Stop")["reason"]
    assert "Q2" in reason and "keep it" in reason and "Q1" not in reason
    assert hook(proj, "Stop", stop_hook_active=True) == {}  # said once


def test_leaving_reminds_of_what_was_decided_for_the_user(proj: Path) -> None:
    settle(proj)
    assert "Q1" not in wrn(proj, "leave", "--from", "gemini").stdout  # claude decided it
    out = wrn(proj, "leave", "--from", "claude").stdout
    assert "Q1" in out and "one flag to undo" in out


def test_the_end_of_the_session_lists_what_to_ask(proj: Path) -> None:
    settle(proj)
    wrn(proj, "debate", "open", "Done", "--type", "done", "--from", "claude", "--body", "all done")
    for n in ("gemini", "codex", "claude"):
        wrn(proj, "check", "--for", n)
        wrn(proj, "debate", "agree", "1", "--from", n)
    assert "Q1" in box(proj, "claude")[-1]["body"] and "one flag to undo" in box(proj, "claude")[-1]["body"]
    assert read_json(proj / ".warren" / "debates" / "1.json")["status"] == "agreed"
