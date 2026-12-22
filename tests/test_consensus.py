"""Agents that stop answering must not block a debate or poll, and silence must never count as agreement."""
from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from wrnlib import box, read_json, sibling, warren_module, wrn


def later(proj: Path, minutes: float, keep: tuple[str, ...] = ()) -> None:
    """Move the tunnel's past `minutes` back. Agents in `keep` stay active right now."""
    w = proj / ".warren"
    back = timedelta(minutes=minutes)

    def shift(v):
        if isinstance(v, dict):
            return {k: shift(x) for k, x in v.items()}
        if isinstance(v, list):
            return [shift(x) for x in v]
        if isinstance(v, str) and len(v) == 20 and v.endswith("Z"):
            t = datetime.strptime(v, "%Y-%m-%dT%H:%M:%SZ") - back
            return t.strftime("%Y-%m-%dT%H:%M:%SZ")
        return v

    for f in (*w.glob("agents/*.json"), *w.glob("debates/*.json"), *w.glob("polls/*.json"), w / "locks.json", w / "waiting.json"):
        if f.exists():
            f.write_text(json.dumps(shift(read_json(f))), encoding="utf-8")
    now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    for n in keep:
        f = w / "agents" / f"{n}.json"
        a = read_json(f)
        a["last_active"] = now
        a.pop("asked_at", None)
        f.write_text(json.dumps(a), encoding="utf-8")


def sweep(proj: Path) -> None:
    W = warren_module()
    W.set_lang(proj / ".warren")
    sibling("warren_activity")
    W._sweep(proj / ".warren")


def item(proj: Path, kind: str, i: int = 1) -> dict:
    return read_json(proj / ".warren" / kind / f"{i}.json")


def open_done(proj: Path) -> None:
    assert wrn(proj, "debate", "open", "Done", "--type", "done", "--from", "claude", "--body", "all green").returncode == 0


def test_silent_agent_is_asked_first_then_absent_and_the_rest_decide(proj: Path) -> None:
    open_done(proj)
    wrn(proj, "debate", "agree", "1", "--from", "gemini", "--body", "ran the tests")
    later(proj, 4)
    sweep(proj)
    assert not any(m["kind"] == "ping" for m in box(proj, "codex"))  # not silent for long enough to bother it
    later(proj, 2)
    sweep(proj)
    assert any(m["kind"] == "ping" and "D1" in m["body"] for m in box(proj, "codex"))
    assert item(proj, "debates")["status"] == "open"
    later(proj, 11)
    sweep(proj)
    d = item(proj, "debates")
    assert d["status"] == "agreed" and list(d["absent"]) == ["codex"]
    text = wrn(proj, "decisions").stdout
    assert "claude, gemini" in text and "불참(응답 없음): codex" in text  # recorded, not hidden


def test_working_agents_are_waited_for(proj: Path) -> None:
    open_done(proj)
    wrn(proj, "debate", "agree", "1", "--from", "gemini")
    for _ in range(4):  # codex keeps running commands but has not answered yet
        later(proj, 9, keep=("codex",))
        sweep(proj)
    assert item(proj, "debates")["status"] == "open" and not item(proj, "debates").get("absent")
    wrn(proj, "busy", "60", "--for", "codex")  # one long silent step
    later(proj, 50)
    sweep(proj)
    sweep(proj)
    assert item(proj, "debates")["status"] == "open"
    later(proj, 20)
    sweep(proj)
    later(proj, 11)
    sweep(proj)
    assert item(proj, "debates")["status"] == "agreed"


def test_tool_calls_and_file_changes_count_as_work_but_waiting_does_not(proj: Path) -> None:
    act = sibling("warren_activity")
    root = proj / ".warren"
    open_done(proj)
    wrn(proj, "debate", "agree", "1", "--from", "gemini")
    later(proj, 30)
    act.append(root, {"ts": act._ts(), "agent": "codex", "source": "watch", "tool": "edit", "summary": "a.py", "files": ["a.py"]})
    sweep(proj)
    assert not any(m["kind"] == "ping" for m in box(proj, "codex"))
    (root / "activity" / (act._file_for("codex") + ".jsonl")).unlink()
    act.append(root, {"ts": act._ts(), "agent": "codex", "source": "hook", "tool": "shell", "summary": "wrn wait --for codex"})
    wrn(proj, "wait", "--for", "codex", "--nowait")  # drains its mail: that counts once
    wrn(proj, "wait", "--for", "codex", "--nowait")
    later(proj, 6)
    wrn(proj, "wait", "--for", "codex", "--nowait")  # empty waits do not
    sweep(proj)
    assert any(m["kind"] == "ping" for m in box(proj, "codex"))


def test_author_alone_is_never_a_consensus(proj: Path) -> None:
    open_done(proj)
    later(proj, 6)
    sweep(proj)
    later(proj, 11)
    sweep(proj)
    d = item(proj, "debates")
    assert d["status"] == "open" and sorted(d["absent"]) == ["codex", "gemini"]
    asked = [m for m in box(proj, "user") if "아무도 확인하지 않았습니다" in m["body"]]
    sweep(proj)
    assert len(asked) == 1 == len([m for m in box(proj, "user") if "아무도 확인하지 않았습니다" in m["body"]])
    wrn(proj, "join", "late", "--kind", "codex")
    assert wrn(proj, "debate", "agree", "1", "--from", "late", "--body", "re-ran the tests").returncode == 0
    assert item(proj, "debates")["status"] == "agreed"


def test_absent_agent_returns_when_active_and_can_still_object(proj: Path) -> None:
    open_done(proj)
    later(proj, 6)
    sweep(proj)
    later(proj, 11)
    sweep(proj)
    wrn(proj, "check", "--for", "codex")
    assert "codex" not in item(proj, "debates")["absent"]
    wrn(proj, "debate", "object", "1", "--from", "codex", "--body", "e2e fails")
    wrn(proj, "debate", "agree", "1", "--from", "gemini")
    assert item(proj, "debates")["status"] == "open"


def test_leaving_is_blocked_by_debates_and_frees_polls(proj: Path) -> None:
    wrn(proj, "poll", "create", "Lang", "--from", "claude", "--options", "py,go")
    wrn(proj, "poll", "vote", "1", "go", "--from", "gemini", "--body", "x")
    wrn(proj, "poll", "vote", "1", "go", "--from", "claude", "--body", "y")
    assert wrn(proj, "leave", "--for", "codex").returncode == 0
    assert item(proj, "polls")["decision"] == "go"


def vote(proj: Path, who: str, option: str, why: str = "because") -> int:
    return wrn(proj, "poll", "vote", "1", option, "--from", who, "--body", why).returncode


def test_poll_tie_goes_to_one_run_off_with_reasons_then_to_the_user(proj: Path) -> None:
    wrn(proj, "join", "amp", "--kind", "amp")
    wrn(proj, "poll", "create", "DB", "--from", "claude", "--options", "a,b,c")
    for who, o in (("claude", "a"), ("gemini", "a"), ("codex", "b"), ("amp", "b")):
        assert vote(proj, who, o, f"{who} says {o}") == 0
    p = item(proj, "polls")
    assert p["status"] == "open" and p["runoff"] == ["a", "b"] and p["votes"] == {}
    assert any("codex says b" in m["body"] for m in box(proj, "claude"))
    assert vote(proj, "claude", "c") == 2  # out of the run-off
    for who, o in (("claude", "a"), ("gemini", "a"), ("codex", "b"), ("amp", "b")):
        vote(proj, who, o)
    assert item(proj, "polls")["status"] == "open"
    assert any("두 번 동점" in m["body"] for m in box(proj, "user"))
    assert wrn(proj, "poll", "decide", "1", "--from", "user").returncode == 2
    assert wrn(proj, "poll", "decide", "1", "b", "--from", "user").returncode == 0
    assert item(proj, "polls")["decision"] == "b"


def test_poll_goes_on_without_silent_voters_but_not_with_one_vote(proj: Path) -> None:
    wrn(proj, "poll", "create", "DB", "--from", "claude", "--options", "a,b")
    vote(proj, "claude", "a")
    later(proj, 6)
    sweep(proj)
    later(proj, 11)
    sweep(proj)
    p = item(proj, "polls")
    assert p["status"] == "open" and any("두 명 이상" in m["body"] for m in box(proj, "user"))
    vote(proj, "gemini", "a")
    p = item(proj, "polls")
    assert p["decision"] == "a" and list(p["absent"]) == ["codex"]


def test_votes_stay_hidden_from_agents_until_decided(proj: Path) -> None:
    wrn(proj, "poll", "create", "DB", "--from", "claude", "--options", "a,b")
    vote(proj, "gemini", "b", "my secret reason")
    seen = wrn(proj, "poll", "show", "1", env={"CLAUDE_CODE_SESSION_ID": "s"}).stdout
    assert "secret" not in seen and "gemini" not in seen
    assert "secret" in wrn(proj, "poll", "show", "1").stdout  # the user sees everything


def test_stop_hook_asks_for_the_missing_vote(proj: Path) -> None:
    sess = {"CLAUDE_CODE_SESSION_ID": "s1"}
    wrn(proj, "join", "claude", "--kind", "claude", env=sess)
    wrn(proj, "poll", "create", "DB", "--from", "gemini", "--options", "a,b")
    ev = json.dumps({"hook_event_name": "Stop", "session_id": "s1", "cwd": str(proj)})
    out = json.loads(wrn(proj, "hook", input_text=ev).stdout)
    assert out["decision"] == "block" and "P1" in out["reason"]
    vote(proj, "claude", "a")
    wrn(proj, "check", "--for", "claude")
    assert wrn(proj, "hook", input_text=ev).stdout == ""


@pytest.mark.parametrize("kind", ["debates", "polls"])
def test_items_from_0_1_still_open(proj: Path, kind: str) -> None:
    """Files written before absence existed have none of the new fields."""
    old = {"debates": {"id": 1, "title": "t", "type": "done", "by": "claude", "at": "2026-01-01T00:00:00Z", "status": "open",
                       "participants": ["claude", "gemini"], "revisions": [{"by": "claude", "at": "2026-01-01T00:00:00Z", "text": "x"}],
                       "stances": {"claude": {"rev": 1, "stance": "agree", "reason": "", "at": "2026-01-01T00:00:00Z"}}, "posts": []},
           "polls": {"id": 1, "title": "t", "options": ["a", "b"], "by": "claude", "at": "2026-01-01T00:00:00Z",
                     "voters": ["claude", "gemini"], "votes": {"claude": "a"}, "status": "open"}}[kind]
    (proj / ".warren" / kind / "1.json").write_text(json.dumps(old), encoding="utf-8")
    sweep(proj)
    if kind == "polls":
        vote(proj, "gemini", "a")
        assert item(proj, kind)["decision"] == "a"
    else:
        wrn(proj, "debate", "agree", "1", "--from", "gemini")
        assert item(proj, kind)["status"] == "agreed"
