#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Install Warren from this checkout: the `wrn` command plus the skill for each agent found on this computer.

    python scripts/install.py              install, or upgrade an earlier install
    python scripts/install.py --hooks      also add Warren's hook to the agents found
    python scripts/install.py --uninstall  remove what this script installed

Warren gets its own virtualenv in ~/.local/share/warren, and `wrn` goes to ~/.local/bin. Files this script did not
create are never replaced silently: another `wrn` stops the install (--force keeps a copy), an edited skill is kept as .bak.
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

SOURCE = Path(__file__).resolve().parent.parent
WINDOWS = os.name == "nt"
EXE = "wrn.exe" if WINDOWS else "wrn"
# agent -> (folder that exists when the agent is used here, skill source, hook kind)
AGENTS = {
    "Claude Code": (".claude", "skill/SKILL.md", "claude"),
    "Antigravity": (".gemini/config", "skill/antigravity/SKILL.md", "agy"),
}


class InstallError(Exception):
    pass


def data_dir() -> Path:
    return Path.home() / ".local" / "share" / "warren"


def load_record() -> dict:
    try:
        return json.loads((data_dir() / "install.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def save_record(record: dict) -> None:
    data_dir().mkdir(parents=True, exist_ok=True)
    (data_dir() / "install.json").write_text(json.dumps(record, indent=1), encoding="utf-8")


def run(*cmd: object, first_on_path: Path | None = None) -> None:
    env = dict(os.environ)
    if first_on_path:
        env["PATH"] = f"{first_on_path}{os.pathsep}{env.get('PATH', '')}"
    r = subprocess.run([str(c) for c in cmd], env=env, capture_output=True, text=True, encoding="utf-8", errors="replace")
    if r.returncode != 0:
        raise InstallError(f"failed: {' '.join(map(str, cmd))}\n{(r.stderr or r.stdout).strip()[-2000:]}")


def free_backup_name(path: Path, suffix: str) -> Path:
    out, n = path.with_name(path.name + suffix), 1
    while out.exists():
        n += 1
        out = path.with_name(f"{path.name}{suffix}{n}")
    return out


def check_target(target: Path, record: dict, force: bool) -> None:
    if os.path.lexists(target) and record.get("command") != str(target) and not force:
        raise InstallError(f"{target} exists and was not installed by this script.\n"
                           "Nothing was changed. Run again with --force to replace it (a copy is kept).")


def install_program() -> Path:
    venv = data_dir() / "venv"
    python = venv / ("Scripts/python.exe" if WINDOWS else "bin/python")
    if not python.exists():
        run(sys.executable, "-m", "venv", venv)
    with tempfile.TemporaryDirectory(prefix="warren-install-") as tmp:  # build outside the checkout: no stale build/
        src = Path(tmp) / "src"
        src.mkdir()
        for f in [*SOURCE.glob("*.py"), SOURCE / "pyproject.toml", SOURCE / "README.md", SOURCE / "LICENSE"]:
            shutil.copy2(f, src / f.name)
        run(python, "-m", "pip", "install", "--disable-pip-version-check", "--upgrade", "--force-reinstall", src)
    return venv / ("Scripts" if WINDOWS else "bin") / EXE


def put_command(built: Path, target: Path, record: dict) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    if os.path.lexists(target):
        if record.get("command") == str(target):
            old = free_backup_name(target, ".old")
            os.replace(target, old)  # Windows can rename a running program but not overwrite it
            try:
                old.unlink()
            except OSError:
                pass  # still running; the next install or uninstall removes it
        else:
            kept = free_backup_name(target, ".before-warren")
            os.replace(target, kept)
            print(f"  kept your previous command as {kept}")
    if WINDOWS:
        shutil.copy2(built, target)
    else:
        target.symlink_to(built)


def install_skills(record: dict) -> list[str]:
    done = []
    for agent, (marker, source, _) in AGENTS.items():
        base = Path.home() / marker
        if not base.is_dir():
            continue
        target = base / "skills" / "warren" / "SKILL.md"
        new = (SOURCE / source).read_bytes()
        if target.exists() and target.read_bytes() != new:
            kept = free_backup_name(target, ".bak")
            shutil.copy2(target, kept)
            print(f"  kept your previous {agent} skill as {kept}")
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(new)
        done.append(str(target))
        print(f"  skill for {agent}: {target}")
    return sorted({*record.get("skills", []), *done})


def install(bin_dir: Path, force: bool, hooks: bool) -> None:
    if not (SOURCE / "pyproject.toml").exists():
        raise InstallError(f"{SOURCE} is not a Warren checkout")
    record, target = load_record(), bin_dir / EXE
    check_target(target, record, force)
    print("Installing Warren (needs the network once, for the build tool) ...")
    put_command(install_program(), target, record)
    record["command"] = str(target)
    save_record(record)  # before the rest, so --uninstall works even if a later step fails
    print(f"  command: {target}")
    record["skills"] = install_skills(record)
    save_record(record)
    kinds = [k for marker, _, k in AGENTS.values() if (Path.home() / marker).is_dir()]
    if hooks:
        for kind in kinds:
            # hook-install registers the `wrn` it finds on PATH: make that the one just installed
            run(target, "hook-install", "--kind", kind, first_on_path=bin_dir)
            print(f"  hook: {kind}")
        record["hooks"] = sorted({*record.get("hooks", []), *kinds})
        save_record(record)
    print(subprocess.run([str(target), "--version"], capture_output=True, text=True).stdout.strip() + " is ready.")
    found = shutil.which("wrn")
    if not found:
        print(f"\n{bin_dir} is not on your PATH yet. Add it, then open a new terminal:")
        if WINDOWS:
            print("  [Environment]::SetEnvironmentVariable('Path', "
                  f"[Environment]::GetEnvironmentVariable('Path','User') + ';{bin_dir}', 'User')")
        else:
            print(f"  echo 'export PATH=\"{bin_dir}:$PATH\"' >> ~/.profile")
    elif os.path.normcase(found) != os.path.normcase(str(target)):
        print(f"\nWarning: `wrn` in this terminal still runs {found}")
    print("\nNext, in your project folder:\n  wrn setup")
    if not hooks:
        for kind in kinds:
            print(f"  wrn hook-install --kind {kind}")


def uninstall() -> None:
    record = load_record()
    if not record:
        raise InstallError(f"nothing to remove: no install by this script in {data_dir()}")
    command = Path(record["command"])
    for kind in record.get("hooks", []):
        run(command, "hook-install", "--kind", kind, "--remove")
        print(f"  removed hook: {kind}")
    sources = {(SOURCE / s).read_bytes() for _, s, _ in AGENTS.values()}
    for skill in map(Path, record.get("skills", [])):
        if skill.exists() and skill.read_bytes() not in sources:
            print(f"  left in place, it was edited: {skill}")
        elif skill.exists():
            skill.unlink()
            if not any(skill.parent.iterdir()):
                skill.parent.rmdir()
            print(f"  removed {skill}")
    try:
        shutil.rmtree(data_dir() / "venv")
    except FileNotFoundError:
        pass
    except OSError as e:
        raise InstallError(f"Warren is still running ({e}).\n"
                           "Run `wrn watch stop` in your projects, end any `wrn wait`, then try again.")
    for f in [command, *command.parent.glob(EXE + ".old*")]:
        if os.path.lexists(f):
            f.unlink()
    (data_dir() / "install.json").unlink()
    if not any(data_dir().iterdir()):
        data_dir().rmdir()
    print("Warren is removed. Your projects' .warren/ folders were not touched.")


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description="Install Warren (`wrn`) and its agent skills from this checkout.")
    p.add_argument("--hooks", action="store_true", help="also add Warren's hook to Claude Code / Antigravity if found")
    p.add_argument("--bin-dir", type=Path, default=Path.home() / ".local" / "bin", help="where `wrn` goes (default ~/.local/bin)")
    p.add_argument("--force", action="store_true", help="replace a `wrn` this script did not install (a copy is kept)")
    p.add_argument("--uninstall", action="store_true", help="remove what this script installed")
    a = p.parse_args(argv)
    try:
        if a.uninstall:
            uninstall()
        else:
            install(a.bin_dir.expanduser().absolute(), a.force, a.hooks)
    except (InstallError, OSError) as e:
        print(f"error: {e}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
