"""Editing a file claims it: the hook checks and locks in one step, and gives the file back by itself."""
from __future__ import annotations

import json
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest
from test_consensus import later
from wrnlib import box, git_repo, read_json, sibling, warren_module, wrn


def edit(proj: Path, session: str, path: str, tool: str = "Edit") -> str:
    """What the hook answers to an edit: '' = go ahead, otherwise the reason for refusing."""
    ev = {"hook_event_name": "PreToolUse", "session_id": session, "cwd": str(proj), "tool_name": tool, "tool_input": {"file_path": path}}
    out = wrn(proj, "hook", input_text=json.dumps(ev)).stdout
    return json.loads(out)["hookSpecificOutput"]["permissionDecisionReason"] if out.strip() else ""


@pytest.fixture()
def duo(tmp_path: Path) -> Path:
    git_repo(tmp_path, {"app.py": "x\n", "b.py": "y\n"})
    wrn(tmp_path, "setup")
    for n in ("ann", "bob"):
        wrn(tmp_path, "join", n, "--kind", "claude", env={"CLAUDE_CODE_SESSION_ID": n})
    return tmp_path


def locks(proj: Path) -> dict:
    return warren_module()._locks(proj / ".warren")


def test_first_editor_gets_the_file_and_the_next_is_told_who_and_why(duo: Path) -> None:
    wrn(duo, "task", "add", "Refactor", "--from", "ann", "--assign", "ann")
    assert edit(duo, "ann", "app.py") == ""  # silent: costs the agent nothing
    assert edit(duo, "ann", str(duo / "app.py"), "Write") == ""
    why = edit(duo, "bob", "app.py")
    assert "app.py" in why and "ann" in why and "#1" in why and "wrn send --to ann" in why
    assert edit(duo, "bob", "b.py") == ""
    assert "(auto)" in wrn(duo, "lock", "list").stdout


def test_released_when_the_task_is_done(duo: Path) -> None:
    wrn(duo, "task", "add", "One", "--from", "ann", "--assign", "ann")
    wrn(duo, "task", "add", "Two", "--from", "ann", "--assign", "ann")
    edit(duo, "ann", "app.py")
    wrn(duo, "lock", "add", "b.py", "--for", "ann")
    wrn(duo, "task", "update", "1", "--status", "done", "--note", "ok", "--for", "ann")
    assert edit(duo, "bob", "app.py") != ""  # ann still has a task in progress
    wrn(duo, "task", "update", "2", "--status", "done", "--note", "ok", "--for", "ann")
    assert edit(duo, "bob", "app.py") == ""
    assert edit(duo, "bob", "b.py") != ""  # taken by hand: stays until released


def test_expires_after_quiet_minutes_but_not_while_editing(duo: Path) -> None:
    edit(duo, "ann", "app.py")
    later(duo, 8)
    edit(duo, "ann", "app.py")  # still at it
    later(duo, 8)
    assert edit(duo, "bob", "app.py") != ""
    later(duo, 3)
    assert edit(duo, "bob", "app.py") == ""
    assert locks(duo)["app.py"]["owner"] == "bob"


def test_leaving_frees_and_config_turns_it_off(duo: Path) -> None:
    edit(duo, "ann", "app.py")
    wrn(duo, "leave", "--for", "ann")
    assert locks(duo) == {}
    (duo / ".warren" / "config.json").write_text('{"auto_lock_minutes": 0}', encoding="utf-8")
    edit(duo, "bob", "app.py")
    assert locks(duo) == {}


def test_only_project_files_are_locked(duo: Path, tmp_path_factory: pytest.TempPathFactory) -> None:
    edit(duo, "ann", str(tmp_path_factory.mktemp("elsewhere") / "notes.md"))
    edit(duo, "ann", ".warren/PROTOCOL.md")
    assert locks(duo) == {}


def test_two_agents_at_the_same_moment_only_one_wins(duo: Path) -> None:
    W, root = warren_module(), duo / ".warren"
    for i in range(20):
        with ThreadPoolExecutor(2) as ex:
            got = list(ex.map(lambda n: W.edit_guard(root, n, [f"f{i}.py"], False), ("ann", "bob")))
        assert [g is None for g in got].count(True) == 1, got


def test_worktrees_are_not_blocked_but_both_hear_about_it_once(duo: Path) -> None:
    wrn(duo, "worktree", "add", "--for", "bob")
    wt = duo / ".warren" / "worktrees" / "bob"
    edit(duo, "ann", "app.py")
    for _ in range(3):
        assert edit(wt, "bob", str(wt / "app.py")) == ""
        assert edit(duo, "ann", "app.py") == ""
    for n in ("ann", "bob"):
        assert len([m for m in box(duo, n) if "app.py" in m["body"]]) == 1
    wrn(duo, "lock", "add", "b.py", "--for", "ann")
    assert edit(wt, "bob", str(wt / "b.py")) != ""  # a lock taken by hand is a request to everyone


def test_watcher_reports_an_edit_that_got_past_the_lock(duo: Path) -> None:
    act, root = sibling("warren_activity"), duo / ".warren"
    wrn(duo, "join", "aid", "--kind", "aider")
    edit(duo, "ann", "app.py")
    recent, snaps = act._Recent(root), {}
    act._watch_tick(root, duo, snaps, recent, None)
    recent.files.clear()
    for i in range(2):
        (duo / "app.py").write_text(f"changed {i}\n" * (i + 2), encoding="utf-8")
        act.append(root, {"ts": act._ts(), "agent": "aid", "source": "shell", "tool": "shell", "phase": "post", "summary": "sed"})
        act._watch_tick(root, duo, snaps, recent, None)
    for n in ("ann", "aid"):
        assert len([m for m in box(duo, n) if "app.py" in m["body"]]) == 1
    assert read_json(root / "locks.json")["app.py"]["owner"] == "ann"
