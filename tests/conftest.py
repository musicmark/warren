"""Test isolation for Warren.

Every test gets a scrubbed environment: no WARREN_/AST_ settings, no agent session ids, no API keys, a private
HOME (so `~/.claude/settings.json` and friends are never touched) and no user/system git config. Child processes
inherit the same environment, so in-process and subprocess runs behave alike. Nothing here is shared between
tests, which keeps the suite safe for `pytest -n auto` (pytest-xdist).
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))

from wrnlib import wrn  # noqa: E402

# Variables a developer's or CI's shell may carry that change what wrn does.
_DROP_PREFIXES = ("WARREN_", "AST_", "CLAUDE", "ANTIGRAVITY", "GEMINI_", "CODEX_", "CURSOR_", "COPILOT_", "KIRO_",
                  "WINDSURF_", "OPENCODE_", "FACTORY_", "DEVIN_", "NVIDIA_", "ANTHROPIC_", "OPENAI_", "GIT_",
                  "NO_COLOR", "FORCE_COLOR")


@pytest.fixture(autouse=True)
def isolated_env(monkeypatch: pytest.MonkeyPatch, tmp_path_factory: pytest.TempPathFactory) -> Path:
    home = tmp_path_factory.mktemp("home")
    for k in list(os.environ):
        if k.upper().startswith(_DROP_PREFIXES):
            monkeypatch.delenv(k, raising=False)
    empty_gitconfig = home / ".gitconfig"
    empty_gitconfig.write_text("", encoding="utf-8")
    for k, v in {
        "HOME": str(home), "USERPROFILE": str(home), "XDG_CONFIG_HOME": str(home / ".config"),
        "GIT_CONFIG_GLOBAL": str(empty_gitconfig), "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.invalid",
        "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@example.invalid",
        "PYTHONUTF8": "1", "PYTHONIOENCODING": "utf-8",
        "WARREN_NO_WATCH": "1",  # `join` would otherwise start a background file watcher per test project
        "WARREN_LANG": "ko",  # assertions below use the Korean UI text; i18n tests set their own language
    }.items():
        monkeypatch.setenv(k, v)
    if os.name == "nt":
        monkeypatch.setenv("APPDATA", str(home / "AppData" / "Roaming"))
    return home


@pytest.fixture()
def proj(tmp_path: Path) -> Path:
    """A tunnel with three agents: claude, gemini, codex."""
    assert wrn(tmp_path, "setup").returncode == 0
    for name, kind in (("claude", "claude"), ("gemini", "gemini"), ("codex", "codex")):
        assert wrn(tmp_path, "join", name, "--kind", kind, "--role", f"{name} role").returncode == 0
    return tmp_path
