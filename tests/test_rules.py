"""The rules every agent reads must stay small; everything else is shown when it comes up, once."""
from __future__ import annotations

import subprocess
from pathlib import Path

import pytest
from wrnlib import ROOT, warren_module, wrn

W = warren_module()


def test_rules_and_skill_fit_in_3_kb() -> None:
    size = len(W.RULES_MD.encode()) + (ROOT / "skill" / "SKILL.md").stat().st_size
    assert size <= 3072, f"{size} bytes: every agent pays for this in every session; move details to TOPICS"
    assert all(len(text) <= 520 for text in W.TOPICS.values()), {k: len(v) for k, v in W.TOPICS.items() if len(v) > 520}


def test_rules_introduce_what_nobody_would_start_otherwise() -> None:
    """Topics are explained to whoever receives such a message, so the rules must tell somebody to send the first one."""
    for start in ("wrn review request", "wrn task add", "wrn poll create", "wrn debate open", "propose"):
        assert start in W.RULES_MD, start


def test_every_topic_is_findable_and_names_real_commands() -> None:
    subs = next(a for a in W.build_parser()._actions if a.__class__.__name__ == "_SubParsersAction").choices
    import re
    for name, text in {"rules": W.RULES_MD, **W.TOPICS}.items():
        assert name == "rules" or name in W.RULES_MD
        assert set(re.findall(r"`wrn ([a-z-]+)", text)) <= set(subs), name


def test_first_message_of_a_kind_explains_itself_once(proj: Path) -> None:
    wrn(proj, "poll", "create", "One", "--from", "claude", "--options", "a,b")
    first = wrn(proj, "check", "--for", "gemini").stdout
    assert "P1" in first and W.TOPICS["poll"] in first and "wrn poll vote 1" in first
    wrn(proj, "poll", "create", "Two", "--from", "claude", "--options", "a,b")
    again = wrn(proj, "check", "--for", "gemini").stdout
    assert "wrn poll vote 2" in again and W.TOPICS["poll"] not in again
    wrn(proj, "join", "gemini")  # a new session has read nothing
    wrn(proj, "poll", "create", "Three", "--from", "claude", "--options", "a,b")
    assert W.TOPICS["poll"] in wrn(proj, "check", "--for", "gemini").stdout


def test_forum_appears_from_five_agents_and_floor_only_when_on(proj: Path) -> None:
    out = wrn(proj, "rule", "--for", "claude").stdout
    assert W.TOPICS["forum"] not in out and W.TOPICS["floor"] not in out
    for n in ("d", "e"):
        wrn(proj, "join", n)
    wrn(proj, "check", "--for", "claude")
    wrn(proj, "floor", "on")
    wrn(proj, "say", "opinions?")
    assert W.TOPICS["floor"] in wrn(proj, "check", "--for", "claude").stdout
    out = wrn(proj, "rule", "--for", "codex").stdout
    assert W.TOPICS["forum"] in out and W.TOPICS["floor"] in out


def test_help_topic_command_and_typo(tmp_path: Path) -> None:
    assert W.TOPICS["poll"] in wrn(tmp_path, "help", "poll").stdout
    assert "usage:" in wrn(tmp_path, "help", "send").stdout
    assert "Everyday" in wrn(tmp_path, "help").stdout
    r = wrn(tmp_path, "help", "pol")
    assert r.returncode == 2 and "topics:" in r.stderr


def test_done_needs_what_was_checked(proj: Path) -> None:
    wrn(proj, "task", "add", "x", "--from", "claude", "--assign", "gemini")
    r = wrn(proj, "task", "update", "1", "--status", "done", "--for", "gemini")
    assert r.returncode == 2 and "--note" in r.stderr
    assert wrn(proj, "task", "update", "1", "--status", "done", "--for", "user").returncode == 0


def test_unedited_0_2_rules_are_replaced() -> None:
    src = subprocess.run(["git", "show", "v0.2.0a1:warren.py"], cwd=ROOT, capture_output=True, text=True, encoding="utf-8")
    if src.returncode:
        pytest.skip("needs the v0.2.0a1 tag")
    import ast
    old = next(n.value.value for n in ast.parse(src.stdout).body
               if isinstance(n, ast.Assign) and n.targets[0].id == "RULES_MD" and isinstance(n.value, ast.Constant))
    topics = next(n.value for n in ast.parse(src.stdout).body if isinstance(n, ast.AnnAssign) and n.target.id == "TOPICS")
    assert W._stock_rules(old.replace("{topics}", ", ".join(k.value for k in topics.keys))) and not W._stock_rules(W.RULES_MD)


@pytest.mark.parametrize("name", ["RULES_MD_KO", "RULES_MD_EN"])
def test_unedited_0_1_rules_are_replaced_but_edited_ones_kept(tmp_path: Path, name: str, monkeypatch) -> None:
    src = subprocess.run(["git", "show", "v0.1.0a1:warren.py"], cwd=ROOT, capture_output=True, text=True, encoding="utf-8")
    if src.returncode:
        pytest.skip("needs the v0.1.0a1 tag")
    import ast
    old = next(n.value.value for n in ast.parse(src.stdout).body if isinstance(n, ast.Assign) and n.targets[0].id == name)
    monkeypatch.delenv("WARREN_LANG")
    wrn(tmp_path, "setup")
    proto = tmp_path / ".warren" / "PROTOCOL.md"
    proto.write_text(old, encoding="utf-8")
    assert W.RULES_MD.splitlines()[3] in wrn(tmp_path, "rule").stdout  # already used before setup runs again
    wrn(tmp_path, "setup")
    assert proto.read_text(encoding="utf-8") == W.RULES_MD
    wrn(tmp_path, "join", "a")
    told = wrn(tmp_path, "rule", "--for", "a").stdout
    assert ("당신은" in told) == name.endswith("KO")  # the tunnel keeps its language
    proto.write_text(old + "\nour own rule\n", encoding="utf-8")
    wrn(tmp_path, "setup")
    assert "our own rule" in proto.read_text(encoding="utf-8")
