"""Language: English by default, Korean first-class ($WARREN_LANG, config "lang", existing PROTOCOL.md).

conftest sets WARREN_LANG=ko for the older Korean assertions; these tests clear or override it themselves.
"""
from __future__ import annotations

import json
from pathlib import Path

from wrnlib import box, warren_module, wrn


def _hook(proj: Path, kind: str, payload: dict, *extra: str):
    return wrn(proj, "hook", "--kind", kind, *extra, input_text=json.dumps(payload))


def _hangul(text: str) -> bool:
    return any("\uac00" <= ch <= "\ud7a3" for ch in text)


def test_english_is_the_default_language(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.delenv("WARREN_LANG", raising=False)  # unset: the default applies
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
    monkeypatch.delenv("WARREN_LANG", raising=False)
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
    W = warren_module()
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
    monkeypatch.delenv("WARREN_LANG", raising=False)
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
