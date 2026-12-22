"""scripts/install.py: never overwrites what it did not create, and removes only what it installed."""
import importlib.util
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent


@pytest.fixture
def inst(tmp_path, monkeypatch):
    spec = importlib.util.spec_from_file_location("warren_install", ROOT / "scripts" / "install.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    monkeypatch.setattr(mod.Path, "home", classmethod(lambda cls: tmp_path))

    def fake_program():  # the real one builds with pip and needs the network
        built = mod.data_dir() / "venv" / mod.EXE
        built.parent.mkdir(parents=True, exist_ok=True)
        built.write_text("new wrn")
        return built

    monkeypatch.setattr(mod, "install_program", fake_program)
    monkeypatch.setattr(mod.subprocess, "run", lambda *a, **k: mod.subprocess.CompletedProcess(a, 0, "wrn x", ""))
    return mod


def test_foreign_wrn_is_refused_then_kept_with_force(inst, tmp_path, capsys):
    target = tmp_path / ".local" / "bin" / inst.EXE
    target.parent.mkdir(parents=True)
    target.write_text("someone else's")
    assert inst.main([]) == 1
    assert target.read_text() == "someone else's" and not inst.data_dir().exists()
    assert inst.main(["--force"]) == 0
    assert target.read_text() == "new wrn"
    assert target.with_name(inst.EXE + ".before-warren").read_text() == "someone else's"
    assert inst.main([]) == 0  # an upgrade of our own install needs no --force


def test_skills_only_for_agents_present_and_edits_survive(inst, tmp_path):
    (tmp_path / ".gemini" / "config").mkdir(parents=True)
    assert inst.main([]) == 0
    skill = tmp_path / ".gemini" / "config" / "skills" / "warren" / "SKILL.md"
    assert "--kind gemini" in skill.read_text(encoding="utf-8")
    assert not (tmp_path / ".claude").exists()
    skill.write_text("my edits", encoding="utf-8")
    assert inst.main([]) == 0
    assert skill.with_name("SKILL.md.bak").read_text(encoding="utf-8") == "my edits"


def test_uninstall_removes_only_its_own_files(inst, tmp_path):
    (tmp_path / ".claude" / "skills" / "other").mkdir(parents=True)
    assert inst.main(["--uninstall"]) == 1  # nothing installed yet
    assert inst.main([]) == 0
    assert inst.main(["--uninstall"]) == 0
    assert not (tmp_path / ".local" / "bin" / inst.EXE).exists() and not inst.data_dir().exists()
    assert not (tmp_path / ".claude" / "skills" / "warren").exists()
    assert (tmp_path / ".claude" / "skills" / "other").is_dir()


def test_hooks_register_the_wrn_just_installed(inst, tmp_path, monkeypatch):
    (tmp_path / ".claude").mkdir()
    calls = []
    monkeypatch.setattr(inst.subprocess, "run", lambda cmd, **k: calls.append((cmd, k.get("env"))) or
                        inst.subprocess.CompletedProcess(cmd, 0, "", ""))
    assert inst.main(["--hooks"]) == 0
    env = next(env for cmd, env in calls if "hook-install" in cmd)
    assert env["PATH"].split(inst.os.pathsep)[0] == str(tmp_path / ".local" / "bin")
