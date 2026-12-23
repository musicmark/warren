#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Install Warren from this checkout: the `wrn` command plus the skill for each agent you choose.

    python scripts/install.py              install, or upgrade an earlier install
    python scripts/install.py --agents claude,agy   choose the agents without being asked
    python scripts/install.py --hooks      also add Warren's hook to those agents
    python scripts/install.py --uninstall  remove what this script installed

Warren gets its own virtualenv in ~/.local/share/warren, and `wrn` goes to ~/.local/bin. Files this script did not
create are never replaced silently: another `wrn` stops the install (--force keeps a copy), an edited skill is kept as .bak.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import NamedTuple

SOURCE = Path(__file__).resolve().parent.parent
WINDOWS = os.name == "nt"
EXE = "wrn.exe" if WINDOWS else "wrn"


class Agent(NamedTuple):
    label: str
    folder: str  # exists in the home folder when the agent is used here
    skills: str
    source: str


AGENTS = {  # keys are the kinds of `wrn hook-install --kind`
    "claude": Agent("Claude Code", ".claude", ".claude/skills", "skill/SKILL.md"),
    "agy": Agent("Antigravity", ".gemini/config", ".gemini/config/skills", "skill/antigravity/SKILL.md"),
    "codex": Agent("Codex", ".codex", ".agents/skills", "skill/agents/SKILL.md"),
    "gemini": Agent("Gemini CLI", ".gemini/settings.json", ".agents/skills", "skill/agents/SKILL.md"),
}
ALIASES = {"claude-code": "claude", "antigravity": "agy", "gemini-cli": "gemini"}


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


def choose_agents(wanted: str | None, record: dict) -> list[str]:
    """The agents to set up: --agents, else ask, else (no terminal) last time's choice or the agents found here."""
    found = [k for k, a in AGENTS.items() if (Path.home() / a.folder).exists()]
    usual = [k for k in record.get("agents", found) if k in AGENTS]
    if wanted is not None:
        return parse_agents(wanted, found)
    if not (sys.stdin and sys.stdin.isatty()):
        return usual
    print("Which agents should learn Warren?")
    for n, (k, a) in enumerate(AGENTS.items(), 1):
        print(f"  {n}. [{'x' if k in usual else ' '}] {a.label}{'' if k in found else '  (not found on this computer)'}")
    while True:
        try:
            answer = input("Numbers or names, e.g. 1,2 (Enter = the ones marked x, all, none): ").strip()
            return parse_agents(answer, found) if answer else usual
        except InstallError as e:
            print(f"  {e}")
        except EOFError:
            return usual


def parse_agents(text: str, found: list[str]) -> list[str]:
    kinds, picked = list(AGENTS), set()
    for word in text.lower().replace(",", " ").split():
        word = ALIASES.get(word, word)
        if word == "all":
            picked.update(found)
        elif word.isdigit() and 1 <= int(word) <= len(kinds):
            picked.add(kinds[int(word) - 1])
        elif word in AGENTS:
            picked.add(word)
        elif word != "none":
            raise InstallError(f"unknown agent '{word}'. Choose from: {', '.join(kinds)}, all (every agent found), none")
    return [k for k in kinds if k in picked]


def digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def recorded_skills(record: dict) -> dict:
    """path -> hash of what this script wrote there. The first version recorded only the paths."""
    skills = record.get("skills", {})
    return skills if isinstance(skills, dict) else dict.fromkeys(skills)


def is_ours(skill: Path, written: str | None) -> bool:
    now = digest(skill.read_bytes())
    return now == written if written else now in {digest((SOURCE / a.source).read_bytes()) for a in AGENTS.values()}


def install_skills(kinds: list[str], record: dict) -> None:
    skills = record["skills"] = recorded_skills(record)
    targets = {}
    for kind in kinds:  # Codex and Gemini CLI read the same file
        targets.setdefault(Path.home() / AGENTS[kind].skills / "warren" / "SKILL.md", []).append(kind)
    for target, users in targets.items():
        new = (SOURCE / AGENTS[users[0]].source).read_bytes()
        if target.exists() and target.read_bytes() != new and not is_ours(target, skills.get(str(target))):
            kept = free_backup_name(target, ".bak")
            shutil.copy2(target, kept)
            print(f"  kept your previous skill as {kept}")
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(new)
        skills[str(target)] = digest(new)
        print(f"  skill for {' and '.join(AGENTS[k].label for k in users)}: {target}")
    remove_skills(record, keep=set(map(str, targets)))


def remove_skills(record: dict, keep: set[str]) -> None:
    skills = record["skills"] = recorded_skills(record)
    for path in [p for p in skills if p not in keep]:
        skill, written = Path(path), skills.pop(path)
        if not skill.exists():
            continue
        if not is_ours(skill, written):
            print(f"  left in place, it was edited: {skill}")
            continue
        skill.unlink()
        if not any(skill.parent.iterdir()):
            skill.parent.rmdir()
        print(f"  removed {skill}")


def remove_hooks(command: Path, record: dict, keep: list[str]) -> None:
    for kind in [k for k in record.get("hooks", []) if k not in keep]:
        run(command, "hook-install", "--kind", kind, "--remove")
        record["hooks"].remove(kind)
        print(f"  removed hook: {kind}")


def install(bin_dir: Path, force: bool, hooks: bool, agents: str | None = None) -> None:
    if not (SOURCE / "pyproject.toml").exists():
        raise InstallError(f"{SOURCE} is not a Warren checkout")
    record, target = load_record(), bin_dir / EXE
    check_target(target, record, force)
    kinds = choose_agents(agents, record)
    print("Installing Warren (needs the network once, for the build tool) ...")
    put_command(install_program(), target, record)
    record["command"] = str(target)
    save_record(record)  # before the rest, so --uninstall works even if a later step fails
    print(f"  command: {target}")
    install_skills(kinds, record)
    remove_hooks(target, record, keep=kinds)
    record["agents"] = kinds
    save_record(record)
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
    remove_hooks(command, record, keep=[])
    remove_skills(record, keep=set())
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
    p.add_argument("--hooks", action="store_true", help="also add Warren's hook to the chosen agents")
    p.add_argument("--agents", metavar="LIST", help=f"agents to set up: {', '.join(AGENTS)}, all (every agent found) or none; "
                                                    "without it you are asked")
    p.add_argument("--bin-dir", type=Path, default=Path.home() / ".local" / "bin", help="where `wrn` goes (default ~/.local/bin)")
    p.add_argument("--force", action="store_true", help="replace a `wrn` this script did not install (a copy is kept)")
    p.add_argument("--uninstall", action="store_true", help="remove what this script installed")
    a = p.parse_args(argv)
    try:
        if a.uninstall:
            uninstall()
        else:
            install(a.bin_dir.expanduser().absolute(), a.force, a.hooks, a.agents)
    except (InstallError, OSError) as e:
        print(f"error: {e}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
