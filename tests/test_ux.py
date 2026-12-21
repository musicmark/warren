"""CLI UX tests: names, identity/session mapping, errors, help, version, doctor."""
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
    **{k: v for k, v in os.environ.items() if not k.startswith(("AST_", "WARREN_", "CLAUDE_CODE_SESSION_ID", "ANTIGRAVITY_", "NO_COLOR", "FORCE_COLOR"))},
    "PYTHONUTF8": "1",
    "WARREN_NO_WATCH": "1",
}


def wrn(cwd: Path, *args: str, input_text: str | None = None, env: dict | None = None) -> subprocess.CompletedProcess[str]:
    return subprocess.run([sys.executable, str(SCRIPT), *args], cwd=cwd, input=input_text, capture_output=True,
                          text=True, encoding="utf-8", errors="replace", check=False, timeout=30,
                          env={**CLEAN_ENV, **(env or {})})


@pytest.fixture()
def proj(tmp_path: Path) -> Path:
    assert wrn(tmp_path, "setup").returncode == 0
    for name in ("claude", "gemini"):
        assert wrn(tmp_path, "join", name, "--kind", name).returncode == 0
    return tmp_path


def test_several_agents_in_one_session_keep_the_first_binding(proj: Path) -> None:
    sess = {"CLAUDE_CODE_SESSION_ID": "lead-sess"}
    assert wrn(proj, "join", "zlead", "--kind", "claude", env=sess).returncode == 0
    r = wrn(proj, "join", "app", "--kind", "claude", env=sess)  # a subagent of the same session; sorts before zlead
    assert r.returncode == 0 and "zlead" in r.stdout and "--for app" in r.stdout
    wrn(proj, "send", "--from", "gemini", "--to", "app", "--body", "for-app-only")
    wrn(proj, "send", "--from", "gemini", "--to", "zlead", "--body", "for-lead")

    def hook(extra: dict | None = None, env: dict | None = None) -> str:
        ev = {"hook_event_name": "PostToolUse", "session_id": "lead-sess", "cwd": str(proj), **(extra or {})}
        return wrn(proj, "hook", input_text=json.dumps(ev), env=env).stdout

    assert hook({"agent_id": "sub-1"}) == ""  # subagent tool call: nobody's mail is consumed
    ctx = json.loads(hook())["hookSpecificOutput"]["additionalContext"]
    assert "for-lead" in ctx and "for-app-only" not in ctx
    assert "for-app-only" in wrn(proj, "check", "--for", "app").stdout  # app's mail was left unread for app
    # an explicit identity always wins over the session binding
    wrn(proj, "send", "--from", "gemini", "--to", "app", "--body", "second")
    assert "second" in json.loads(hook(env={"WARREN_AGENT": "app"}))["hookSpecificOutput"]["additionalContext"]
    # re-joining the lead does not hand the session to anyone else
    assert wrn(proj, "join", "app", env=sess).returncode == 0
    wrn(proj, "send", "--from", "gemini", "--to", "app", "--body", "third")
    assert hook() == ""


def test_mixed_case_names_are_lowercased_everywhere(proj: Path) -> None:
    r = wrn(proj, "join", "Claude1", "--kind", "claude")
    assert r.returncode == 0 and "joined as claude1" in r.stdout and "lowercase" in r.stderr
    assert (proj / ".warren" / "agents" / "claude1.json").exists()
    assert wrn(proj, "send", "--from", "CLAUDE1", "--to", "Gemini,claude", "--body", "hi").returncode == 0
    assert "hi" in wrn(proj, "check", "--for", "Gemini").stdout
    assert wrn(proj, "check", "--for", "claude1", env={"WARREN_AGENT": "Claude1"}).returncode == 0
    assert wrn(proj, "task", "add", "t", "--from", "claude1", "--assign", "GEMINI").returncode == 0


def test_errors_are_one_line_with_hint_and_right_exit_codes(tmp_path: Path, proj: Path) -> None:
    r = wrn(proj, "sned", "--body", "x")
    assert r.returncode == 2 and "[wrn] error: unknown command 'sned'" in r.stderr and "did you mean `wrn send`" in r.stderr
    assert "Traceback" not in r.stderr
    r = wrn(proj, "check", "--for", "gemnii")
    assert r.returncode == 2 and "not registered" in r.stderr and "did you mean 'gemini'" in r.stderr
    r = wrn(proj, "join", "a b")
    assert r.returncode == 2 and "invalid agent name" in r.stderr and "hint:" in r.stderr
    r = wrn(proj, "task", "frob")
    assert r.returncode == 2 and "invalid choice 'frob'" in r.stderr and "Traceback" not in r.stderr
    empty = tmp_path / "empty"
    empty.mkdir()
    r = wrn(empty, "status", "--dir", str(empty / "nope"))
    assert r.returncode == 2 and "wrn setup" in r.stderr
    r = wrn(proj, "check")  # nobody to act as
    assert r.returncode == 2 and "--from/--for" in r.stderr


def test_no_color_and_plain_pipes(proj: Path) -> None:
    for env in ({"NO_COLOR": "1"}, {}):
        r = wrn(proj, "sned", env=env)
        assert "\033[" not in r.stderr  # never colour when not a terminal or NO_COLOR is set
    assert "\033[" in wrn(proj, "sned", env={"FORCE_COLOR": "1"}).stderr


def test_version_and_help(proj: Path) -> None:
    sys.path.insert(0, str(ROOT))
    import warren
    v = warren.__version__
    assert wrn(proj, "--version").stdout.strip() == f"wrn (Warren) {v}"
    assert wrn(proj, "version").stdout.strip() == f"wrn (Warren) {v}"
    top = wrn(proj, "--help").stdout
    assert "Core commands:" in top and "Optional commands:" in top and top.index("send") < top.index("Optional commands:")
    for c in [c for _, cmds in warren.CMD_GROUPS for c in cmds]:
        r = wrn(proj, c, "--help")
        assert r.returncode == 0, c
        assert c in warren.CMD_HELP, f"{c} has no description/examples"
        assert "examples:" in r.stdout, c


def test_doctor_reports_and_exits_nonzero_on_problems(tmp_path: Path, proj: Path) -> None:
    r = wrn(proj, "doctor", "--for", "claude")
    assert r.returncode == 0, r.stdout + r.stderr
    assert "python" in r.stdout and "tunnel" in r.stdout and "registered as claude" in r.stdout
    r = wrn(proj, "doctor", "--for", "ghost")
    assert r.returncode == 1 and "FAIL" in r.stdout and "wrn join ghost" in r.stdout
    # a lock held by an agent that no longer exists is a problem with a fix
    (proj / ".warren" / "locks.json").write_text(json.dumps({"a.py": {"owner": "gone", "at": "x"}}), encoding="utf-8")
    r = wrn(proj, "doctor", "--for", "claude")
    assert r.returncode == 1 and "a.py" in r.stdout and "fix:" in r.stdout
    empty = tmp_path / "nowhere"
    empty.mkdir()
    r = wrn(empty, "doctor", env={"WARREN_DIR": str(empty / ".warren")})
    assert r.returncode == 1 and "wrn setup" in r.stdout


def test_completion_scripts(proj: Path) -> None:
    for sh in ("bash", "zsh", "powershell"):
        r = wrn(proj, "completion", sh)
        assert r.returncode == 0 and "doctor" in r.stdout and "--from" in r.stdout


def test_status_is_concise(proj: Path) -> None:
    out = wrn(proj, "status").stdout
    assert "open questions" not in out and "open polls" not in out  # empty sections are folded into one line
    assert "questions: 0 · polls: 0" in out and "agents: 2 live / 2" in out


def test_activity_json_prints_only_json(proj: Path) -> None:
    r = wrn(proj, "activity", "--json")
    assert r.returncode == 0 and r.stdout == "" and "no activity" in r.stderr
