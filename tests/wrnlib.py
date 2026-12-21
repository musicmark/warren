"""Helpers shared by the test files: run `wrn` fast (in-process) or for real (subprocess).

`wrn(cwd, *args)` returns a `subprocess.CompletedProcess`-like result either way. By default it calls
`warren.main(argv)` inside the test process, which is ~20x faster than starting Python per call. It falls back
to a real subprocess when it must:

- off the main thread (tests that race several `wrn` calls against each other: cwd and stdio are per process),
- for long-running servers (`serve`, `app`, `mcp`, `watch run`), which tests start with `wrn_popen` anyway,
- or everywhere when `WARREN_TEST_SUBPROCESS=1` is set (full-fidelity run, e.g. in CI on one platform).

The environment is isolated by the autouse fixture in conftest.py, so in-process and subprocess runs see the
same clean `os.environ`.
"""
from __future__ import annotations

import io
import json
import os
import subprocess
import sys
import threading
import traceback
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SCRIPT = ROOT / "warren.py"
LEGACY_SCRIPT = ROOT / "agent_social_tunnel.py"

FORCE_SUBPROCESS = os.environ.get("WARREN_TEST_SUBPROCESS") == "1"
_SUBPROCESS_ONLY = {"serve", "app", "mcp", "helper"}


def warren_module():
    """The code under test, imported from this checkout (never an installed copy)."""
    if str(ROOT) not in sys.path:
        sys.path.insert(0, str(ROOT))
    import warren
    assert Path(warren.__file__).resolve().parent == ROOT, warren.__file__
    return warren


def sibling(name: str):
    """warren_activity / warren_graph / warren_app / warren_helper, wired to the warren module like main() does."""
    import importlib
    w = warren_module()
    mod = importlib.import_module(name)
    if hasattr(mod, "W"):
        mod.W = w
    return mod


def clean_env(extra: dict | None = None) -> dict:
    """The (already isolated) environment for a child process. A None value in `extra` removes that variable."""
    env = {**os.environ, **(extra or {})}
    return {k: v for k, v in env.items() if v is not None}


def _first_command(args: tuple[str, ...]) -> str | None:
    skip = False
    for a in args:
        if skip:
            skip = False
            continue
        if a == "--dir":
            skip = True
            continue
        if not a.startswith("-"):
            return a
    return None


def _wants_subprocess(args: tuple[str, ...]) -> bool:
    if FORCE_SUBPROCESS or threading.current_thread() is not threading.main_thread():
        return True
    cmd = _first_command(args)
    return cmd in _SUBPROCESS_ONLY or (cmd == "watch" and "run" in args)


def wrn_proc(cwd: Path, *args: str, input_text: str | None = None, timeout: float = 30,
             env: dict | None = None) -> subprocess.CompletedProcess[str]:
    return subprocess.run([sys.executable, str(SCRIPT), *args], cwd=cwd, input=input_text,
                          capture_output=True, text=True, encoding="utf-8", errors="replace",
                          check=False, timeout=timeout, env=clean_env(env))


def wrn_popen(cwd: Path, *args: str, env: dict | None = None, **kw) -> subprocess.Popen:
    kw.setdefault("text", True)
    if kw["text"]:
        kw.setdefault("encoding", "utf-8")
        kw.setdefault("errors", "replace")
    return subprocess.Popen([sys.executable, str(SCRIPT), *args], cwd=cwd, env=clean_env(env), **kw)


class _Stream(io.TextIOWrapper):
    """A text stream with a `.buffer`, like real stdio (warren_activity pumps child output into .buffer)."""

    def __init__(self, data: bytes = b"") -> None:
        super().__init__(io.BytesIO(data), encoding="utf-8", errors="replace", newline="\n", write_through=True)

    def text(self) -> str:
        self.flush()
        return self.buffer.getvalue().decode("utf-8", "replace").replace("\r\n", "\n")


def _fresh_process_state(w) -> None:
    """Reset what a new `wrn` process would start without (module globals main() may leave behind)."""
    if hasattr(w, "_LANG"):
        w._LANG = None  # i18n: resolved lazily per process


def _wrn_inproc(cwd: Path, args: tuple[str, ...], input_text: str | None, env: dict | None) -> subprocess.CompletedProcess[str]:
    w = warren_module()
    out, err, inp = _Stream(), _Stream(), _Stream((input_text or "").encode("utf-8"))
    saved_env, saved_cwd, saved_in = dict(os.environ), os.getcwd(), sys.stdin
    for k, v in (env or {}).items():
        if v is None:
            os.environ.pop(k, None)
        else:
            os.environ[k] = v
    try:
        os.chdir(cwd)
        sys.stdin = inp
        _fresh_process_state(w)
        with redirect_stdout(out), redirect_stderr(err):
            try:
                code = w.main(list(args))
            except SystemExit as e:  # argparse errors / --help
                code = e.code if isinstance(e.code, int) else (0 if e.code is None else 1)
            except Exception:  # what a real process would show as a traceback
                traceback.print_exc()
                code = 1
    finally:
        sys.stdin = saved_in
        os.chdir(saved_cwd)
        os.environ.clear()
        os.environ.update(saved_env)
    return subprocess.CompletedProcess([sys.executable, str(SCRIPT), *args], int(code or 0), out.text(), err.text())


def wrn_inproc(cwd: Path, *args: str, input_text: str | None = None, env: dict | None = None):
    """Always in-process (for tests that observe the code from inside, e.g. by patching subprocess.Popen)."""
    return _wrn_inproc(Path(cwd), args, input_text, env)


def wrn(cwd: Path, *args: str, input_text: str | None = None, timeout: float = 30,
        env: dict | None = None) -> subprocess.CompletedProcess[str]:
    """Run one wrn command in `cwd`. `env` adds to the isolated environment for this call only."""
    if _wants_subprocess(args):
        return wrn_proc(cwd, *args, input_text=input_text, timeout=timeout, env=env)
    return _wrn_inproc(Path(cwd), args, input_text, env)


def box(proj: Path, agent: str) -> list[dict]:
    """Every message in an agent's mailbox (read or not), oldest first."""
    return [json.loads(p.read_text(encoding="utf-8")) for p in sorted((proj / ".warren" / "mail" / agent).glob("*.json"))]


def read_json(path: Path):
    return json.loads(path.read_text(encoding="utf-8"))


def git(cwd: Path, *args: str) -> str:
    """git with a fixed identity; the user's git config is hidden by the conftest fixture."""
    r = subprocess.run(["git", "-c", "user.email=t@example.invalid", "-c", "user.name=t", "-c", "commit.gpgsign=false",
                        "-c", "init.defaultBranch=main", *args], cwd=cwd, capture_output=True, text=True,
                       encoding="utf-8", errors="replace", check=True)
    return r.stdout.strip()


def git_repo(path: Path, files: dict[str, str] | None = None) -> Path:
    """A fresh repo at `path` with one commit."""
    git(path, "init", "-q")
    for name, text in (files or {"README.txt": "x\n"}).items():
        p = path / name
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text, encoding="utf-8")
    git(path, "add", "-A")
    git(path, "commit", "-q", "-m", "base")
    return path


def until(pred, timeout: float = 15.0, interval: float = 0.05):
    """Poll `pred()` until it returns something truthy (returned) or `timeout` passes (then the last value).

    Use this instead of a fixed sleep when waiting for a child process to reach a state: fixed sleeps are what make
    tests flaky on slow CI machines. Transient read errors (a file being replaced) count as "not yet".
    """
    import time
    deadline = time.monotonic() + timeout
    while True:
        try:
            value = pred()
        except (OSError, ValueError):  # a file caught mid-replace (Windows: PermissionError) or half-written JSON
            if time.monotonic() >= deadline:
                raise
            value = None
        if value or time.monotonic() >= deadline:
            return value
        time.sleep(interval)
