"""Several agents in one file: only the lines somebody wrote are protected. And nobody waits long for an agent that is gone."""
from __future__ import annotations

import json
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest
from test_consensus import item, later, sweep
from wrnlib import box, read_json, sibling, wrn

CLI = 'import sys\n\n\ndef a():\n    return 1\n\n\ndef b():\n    return 2\n\n\nCOMMANDS = {\n    "a": a,\n}\n'


@pytest.fixture()
def team(tmp_path: Path) -> Path:
    (tmp_path / "cli.py").write_text(CLI, encoding="utf-8", newline="\n")
    wrn(tmp_path, "setup")
    for n in ("ann", "bob", "eve"):
        wrn(tmp_path, "join", n, "--kind", "claude", env={"CLAUDE_CODE_SESSION_ID": n})
    return tmp_path


def call(proj: Path, who: str, event: str, tool: str, inp: dict) -> str:
    ev = {"hook_event_name": event, "session_id": who, "cwd": str(proj), "tool_name": tool, "tool_input": inp}
    out = wrn(proj, "hook", input_text=json.dumps(ev)).stdout
    return json.loads(out)["hookSpecificOutput"].get("permissionDecisionReason", "") if out.strip() else ""


def edit(proj: Path, who: str, old: str, new: str, path: str = "cli.py", *, land: bool = True) -> str:
    """Like Claude Code's Edit tool: ask the hook, change the file, report back."""
    inp = {"file_path": path, "old_string": old, "new_string": new}
    why = call(proj, who, "PreToolUse", "Edit", inp)
    if not why and land:
        f = proj / path
        f.write_text(f.read_text(encoding="utf-8").replace(old, new, 1), encoding="utf-8", newline="\n")
        call(proj, who, "PostToolUse", "Edit", inp)
    return why


def write(proj: Path, who: str, text: str, path: str = "cli.py") -> str:
    inp = {"file_path": path, "content": text}
    why = call(proj, who, "PreToolUse", "Write", inp)
    if not why:
        (proj / path).write_text(text, encoding="utf-8", newline="\n")
        call(proj, who, "PostToolUse", "Write", inp)
    return why


def test_different_parts_of_a_file_at_the_same_time(team: Path) -> None:
    assert edit(team, "ann", "    return 1", "    return 10  # ann") == ""
    assert edit(team, "bob", "    return 2", "    return 20  # bob") == ""
    assert edit(team, "ann", '    "a": a,\n}', '    "a": a,\n    "ann": a,\n}') == ""
    assert edit(team, "bob", '    "ann": a,\n}', '    "ann": a,\n    "bob": b,\n}') == ""  # right below a line of ann's
    why = edit(team, "bob", "return 10  # ann", "return 11")
    assert "ann" in why and "cli.py" in why
    assert edit(team, "ann", "return 10  # ann", "return 12  # ann") == ""  # her own line
    assert sum("cli.py" in m["body"] for m in box(team, "bob")) == 1  # told once that ann is in there too
    out = wrn(team, "lock", "list").stdout
    assert "ann, bob" in out and "(auto)" in out


def test_whole_file_write_must_keep_the_others_lines(team: Path) -> None:
    edit(team, "ann", "    return 1", "    return 10  # ann")
    assert "ann" in write(team, "bob", CLI + "# bob\n")  # from a copy read before ann's edit
    assert "return 10  # ann" in (team / "cli.py").read_text(encoding="utf-8")
    assert write(team, "bob", (team / "cli.py").read_text(encoding="utf-8") + "# bob\n") == ""


def test_an_edit_that_is_allowed_but_not_saved_yet_counts(team: Path) -> None:
    assert edit(team, "ann", "    return 1", "    return 10  # ann", land=False) == ""
    t = time.time()
    assert "ann" in edit(team, "bob", "    return 2", "    return 20")
    assert time.time() - t < 1.9  # inside the hook's budget, or the edit would be let through
    call(team, "ann", "PostToolUse", "Edit", {"file_path": "cli.py"})
    assert edit(team, "bob", "    return 2", "    return 20") == ""


def test_failed_edit_claims_nothing_and_unknown_tools_take_the_whole_file(team: Path) -> None:
    assert edit(team, "ann", "not in the file", "x", land=False) == ""
    assert "cli.py" not in wrn(team, "lock", "list").stdout
    call(team, "ann", "PreToolUse", "NotebookEdit", {"file_path": "cli.py"})
    assert edit(team, "bob", "    return 2", "    return 20") != ""


def test_crlf_files_and_codex_patches_are_compared_too(team: Path) -> None:
    act = sibling("warren_activity")
    patch = '*** Begin Patch\n*** Update File: src/cli.py\n@@ def a():\n def a():\n-    return 1\n+    return 3\n*** End Patch'
    assert act.after_edit("apply_patch", {"input": patch}, CLI, "src/cli.py") == CLI.replace("return 1", "return 3")
    assert act.after_edit("apply_patch", {"input": patch.replace("Update", "Delete")}, CLI, "src/cli.py") is None
    assert act.after_edit("replace_file_content", {"TargetContent": "return 1", "ReplacementContent": ""}, CLI, "x") == CLI.replace("return 1", "")
    many = {"edits": [{"old_string": "return 1", "new_string": "return 5"}, {"old_string": "return 5", "new_string": "return 6"}]}
    assert act.after_edit("MultiEdit", many, CLI, "x") == CLI.replace("return 1", "return 6")
    (team / "win.py").write_bytes(b"one = 1\r\ntwo = 2\r\n")
    assert call(team, "ann", "PreToolUse", "Edit", {"file_path": "win.py", "old_string": "one = 1\ntwo", "new_string": "one = 11\ntwo"}) == ""
    h = read_json(team / ".warren" / "locks.json")["win.py"]["by"]["ann"]
    assert h["parts"] == ["one = 11"] and not h.get("whole")


def test_simultaneous_edits_of_the_same_line_have_one_winner(team: Path) -> None:
    W, act, root = sibling("warren_activity").W, sibling("warren_activity"), team / ".warren"

    def go(n: str):
        inp = {"old_string": "return 1", "new_string": f"return {n}"}
        return W.edit_guard(root, n, ["cli.py"], False, lambda f, t: act.after_edit("Edit", inp, t, f))
    with ThreadPoolExecutor(2) as ex:
        assert [r is None for r in ex.map(go, ("ann", "bob"))].count(True) == 1


def test_waiting_agent_gets_the_file_soon_and_is_told(team: Path) -> None:
    edit(team, "ann", "    return 1", "    return 10  # ann")
    assert edit(team, "bob", "return 10  # ann", "return 11") != ""
    later(team, 3)  # nobody waiting: it would have stayed ann's for 10 minutes
    sweep(team)
    assert any("cli.py" in m["body"] for m in box(team, "bob"))
    assert edit(team, "bob", "return 10  # ann", "return 11") == ""


def test_release_by_hand_or_by_finishing_tells_who_waits(team: Path) -> None:
    wrn(team, "lock", "add", "cli.py", "--for", "ann")
    assert wrn(team, "lock", "add", "cli.py", "--for", "bob").returncode == 3
    assert not any(m["from"] == "warren" for m in box(team, "bob"))
    wrn(team, "lock", "release", "cli.py", "--for", "ann")
    assert [m["body"].count("cli.py") for m in box(team, "bob") if m["from"] == "warren"] == [1]


def test_vanished_agent_gives_back_task_and_files_and_is_not_waited_for_again(team: Path) -> None:
    wrn(team, "task", "add", "Tables", "--from", "eve", "--assign", "eve")
    write(team, "eve", "half done\n", "tables.py")
    wrn(team, "lock", "add", "cli.py", "--for", "eve")
    (team / ".warren" / "activity" / "eve.jsonl").unlink()  # `later` does not move the activity log back
    later(team, 1)
    assert wrn(team, "task", "claim", "1", "--for", "ann").returncode == 3
    later(team, 6)
    sweep(team)
    assert any(m["kind"] == "ping" and "task #1" in m["body"] for m in box(team, "eve"))
    later(team, 11)
    sweep(team)
    assert item(team, "tasks")["status"] == "open" and wrn(team, "lock", "list").stdout == ""
    assert any("task #1" in m["body"] and "cli.py" in m["body"] for m in box(team, "bob") if m["from"] == "warren")
    assert wrn(team, "task", "claim", "1", "--for", "ann").returncode == 0
    wrn(team, "debate", "open", "Done", "--type", "done", "--from", "ann", "--body", "all green")
    wrn(team, "debate", "agree", "1", "--from", "bob", "--body", "ran it")
    assert item(team, "debates")["status"] == "agreed"  # at once: eve is known to be away


def test_away_agent_counts_again_when_it_returns(team: Path) -> None:
    wrn(team, "poll", "create", "One", "--from", "ann", "--options", "x,y")
    for n in ("ann", "bob"):
        wrn(team, "poll", "vote", "1", "x", "--for", n, "--body", "r")
    later(team, 6)
    sweep(team)
    later(team, 11)
    sweep(team)
    assert item(team, "polls")["status"] == "decided"
    wrn(team, "poll", "create", "Two", "--from", "ann", "--options", "x,y")
    assert list(item(team, "polls", 2)["absent"]) == ["eve"]
    wrn(team, "check", "--for", "eve")
    assert not item(team, "polls", 2)["absent"]
    wrn(team, "poll", "create", "Three", "--from", "ann", "--options", "x,y")
    assert not item(team, "polls", 3)["absent"]


def test_busy_or_working_agents_keep_what_they_hold(team: Path) -> None:
    wrn(team, "task", "add", "Long", "--from", "eve", "--assign", "eve")
    wrn(team, "busy", "60", "--for", "eve")
    wrn(team, "task", "claim", "1", "--for", "ann")
    for _ in range(3):
        later(team, 12)
        sweep(team)
    a = read_json(team / ".warren" / "agents" / "eve.json")
    assert item(team, "tasks")["owner"] == "eve" and not a.get("asked_at")


def test_inbox_is_check(team: Path) -> None:
    import subprocess
    import sys
    from wrnlib import SCRIPT, clean_env
    wrn(team, "send", "--from", "ann", "--to", "bob", "--body", "hello bob")
    r = subprocess.run([sys.executable, str(SCRIPT), "inbox", "--for", "bob"], cwd=team, env=clean_env(), capture_output=True, text=True,
                       encoding="utf-8", check=False)
    assert r.returncode == 0 and "hello bob" in r.stdout
