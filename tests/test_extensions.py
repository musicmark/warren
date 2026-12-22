"""The core works without the extension files, and `wrn foo` runs a `wrn-foo` program from PATH but never from the project."""
from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
from wrnlib import ROOT, clean_env, sibling, warren_module

CORE = ("warren.py", "warren_activity.py", "warren_app.py")


def test_core_works_without_the_extension_files(tmp_path: Path) -> None:
    for f in CORE:
        shutil.copy2(ROOT / f, tmp_path / f)
    proj = tmp_path / "proj"
    proj.mkdir()

    def run(*args: str) -> subprocess.CompletedProcess:
        return subprocess.run([sys.executable, str(tmp_path / "warren.py"), *args], cwd=proj, env=clean_env(), check=False,
                              capture_output=True, text=True, encoding="utf-8")
    for args in (("setup",), ("join", "a"), ("join", "b"), ("send", "--from", "a", "--to", "b", "--body", "hi"),
                 ("lock", "add", "x.py", "--for", "a"), ("status",)):
        r = run(*args)
        assert r.returncode == 0, (args, r.stderr)
    assert "hi" in run("check", "--for", "b").stdout
    listed = run("hook-install", "--list").stdout
    assert "claude" in listed and "codex" in listed and "opencode" not in listed
    r = run("graph", "index")
    assert r.returncode == 2 and "Traceback" not in r.stderr, r.stderr


def test_core_hooks_are_the_three_official_agents() -> None:
    act = sibling("warren_activity")
    assert set(act.CORE_KINDS) == {"claude", "codex", "gemini", "agy"}
    assert len(act.SPEC) == 16


@pytest.fixture
def ext(tmp_path: Path) -> Path:
    d = tmp_path / "bin"
    d.mkdir()
    f = d / ("wrn-foo.exe" if os.name == "nt" else "wrn-foo")
    f.write_text("#!/bin/sh\necho \"foo $1 $WARREN_DIR\"\nexit 7\n", encoding="utf-8")
    f.chmod(0o755)
    return d


def test_extension_is_found_only_through_absolute_path_entries(ext: Path, monkeypatch) -> None:
    W = warren_module()
    monkeypatch.chdir(ext)  # a cloned project that ships its own wrn-foo
    monkeypatch.setenv("PATH", os.pathsep.join(["", ".", "bin"]))
    assert W._find_extension("foo") is None
    monkeypatch.setenv("PATH", str(ext))
    assert W._find_extension("foo")
    for bad in ("../foo", "foo/bar", "FOO", "-x", "", "foo.exe"):
        assert W._find_extension(bad) is None, bad


def test_mcp_callers_cannot_reach_extensions(ext: Path, monkeypatch) -> None:
    W = warren_module()
    monkeypatch.setenv("PATH", str(ext))
    monkeypatch.setattr(W, "_run_extension", lambda *a: pytest.fail("ran an extension"))
    with pytest.raises(SystemExit) as e:
        W.main(["foo"])  # how the MCP server calls it
    assert e.value.code == 2


@pytest.mark.skipif(os.name == "nt", reason="needs a script without .exe")
def test_extension_gets_arguments_tunnel_and_returns_its_code(ext: Path, proj: Path) -> None:
    r = subprocess.run([sys.executable, str(ROOT / "warren.py"), "foo", "bar"], cwd=proj, capture_output=True, text=True,
                       check=False, env=clean_env({"PATH": f"{ext}{os.pathsep}/usr/bin{os.pathsep}/bin"}))
    assert r.returncode == 7 and r.stdout.startswith("foo bar ") and r.stdout.strip().endswith(".warren")
