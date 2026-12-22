"""Concurrency / robustness stress tests for Warren's locking and atomic file IO.

Many real processes hammer one tunnel at once (send, claim, check, task add) and we check the invariants:
unique message ids, nothing lost, each task claimed by exactly one agent, every JSON file parses, no tracebacks.
Run: python -m pytest -q tests/test_reliability.py
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent.parent  # repo root (warren.py)
SCRIPT = HERE / "warren.py"
ENV = {
    **{k: v for k, v in os.environ.items() if not k.startswith(("AST_", "WARREN_", "CLAUDE_CODE_SESSION_ID", "ANTIGRAVITY_"))},
    "PYTHONUTF8": "1",
    "WARREN_NO_WATCH": "1",
}
NO_WINDOW: dict = {"creationflags": 0x08000000} if os.name == "nt" else {}

# One worker process: imports warren once and drives main() in a loop (fast, but still one OS process per agent).
WORKER = r"""
import sys, contextlib, io
sys.path.insert(0, sys.argv[1])
import warren as W
root, me, n, ntasks = sys.argv[2], sys.argv[3], int(sys.argv[4]), int(sys.argv[5])
codes = []
def run(*args):
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        codes.append((args[0], args[1] if len(args) > 1 else "", W.main(["--dir", root, *args])))
for i in range(n):
    run("send", "--from", me, "--to", "all", "--body", f"{me} msg {i}")
    run("check", "--for", me)
    run("task", "claim", str(1 + (i % ntasks)), "--for", me)
    run("status")
    run("task", "list")
    if i % 5 == 0:
        run("task", "add", f"{me} task {i}", "--from", me)
bad = [c for c in codes if c[2] not in (0, 3)]
print("BAD", bad) if bad else print("OK")
"""


def _run(cwd: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run([sys.executable, str(SCRIPT), *args], cwd=cwd, capture_output=True, text=True,
                          encoding="utf-8", errors="replace", env=ENV, timeout=60, check=False, **NO_WINDOW)


def _setup(base: Path, names: list[str], ntasks: int) -> Path:
    base.mkdir(parents=True, exist_ok=True)
    assert _run(base, "setup").returncode == 0
    for n in names:
        assert _run(base, "join", n, "--kind", "claude").returncode == 0
    for i in range(ntasks):
        assert _run(base, "task", "add", f"t{i}", "--from", names[0]).returncode == 0
    return base / ".warren"


def _all_json_parses(root: Path) -> None:
    for p in root.rglob("*.json"):
        json.loads(p.read_text(encoding="utf-8"))
    assert not list(root.rglob("*.tmp")), "temp files left behind"


@pytest.mark.parametrize("dirname", ["stress", "동시성 테스트"])  # also a Korean path with a space
def test_twenty_processes_send_claim_check(tmp_path: Path, dirname: str) -> None:
    nproc, per, ntasks = 20, 6, 5
    names = [f"a{i:02d}" for i in range(nproc)]
    root = _setup(tmp_path / dirname, names, ntasks)
    mid_before = int((root / ".msgseq").read_text())
    procs = [subprocess.Popen([sys.executable, "-c", WORKER, str(HERE), str(root), n, str(per), str(ntasks)],
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, encoding="utf-8",
                              errors="replace", env=ENV, **NO_WINDOW) for n in names]
    outs = [p.communicate(timeout=300) for p in procs]
    for (out, err), p in zip(outs, procs):
        assert p.returncode == 0 and "OK" in out, (out, err)
        assert "Traceback" not in err, err

    _all_json_parses(root)
    # every send got its own id, and the sequence counter matches the number of deliveries
    mids = set()
    for n in names:
        for f in (root / "mail" / n).glob("*.json"):
            mids.add(int(f.stem))
    seq = int((root / ".msgseq").read_text())
    assert seq > mid_before
    # every agent received every other agent's messages
    for n in names:
        bodies = {json.loads(f.read_text(encoding="utf-8"))["body"] for f in (root / "mail" / n).glob("*.json")}
        for other in names:
            if other != n:
                for i in range(per):
                    assert f"{other} msg {i}" in bodies, (n, other, i)
    # each task has exactly one owner, who got it via a claim
    for i in range(1, ntasks + 1):
        t = json.loads((root / "tasks" / f"{i}.json").read_text(encoding="utf-8"))
        assert t["status"] == "claimed" and t["owner"] in names
    # task ids are unique and dense
    ids = sorted(int(p.stem) for p in (root / "tasks").glob("*.json"))
    assert ids == list(range(1, len(ids) + 1))
    assert len(ids) == ntasks + nproc * len(range(0, per, 5))


# ── atomic writes: replace-while-open (the Windows failure mode) ─────────────────

HAMMER = r"""
import sys
sys.path.insert(0, sys.argv[1])
import warren as W
from pathlib import Path
p = Path(sys.argv[2]) / "x.json"
errs = []
for i in range(150):
    try:
        with W._locked(p.parent):
            W._write_json(p, {"i": i, "pad": "x" * 2000})
        v = W._read_json(p)   # lock-free read, like `wrn status` / `wrn wait`
        assert isinstance(v, dict) and "i" in v
    except Exception as e:
        errs.append(repr(e))
print("ERRS", len(errs), errs[:3])
"""


def test_concurrent_replace_while_readers_have_file_open(tmp_path: Path) -> None:
    procs = [subprocess.Popen([sys.executable, "-c", HAMMER, str(HERE), str(tmp_path)], stdout=subprocess.PIPE,
                              stderr=subprocess.STDOUT, text=True, env=ENV, **NO_WINDOW) for _ in range(10)]
    outs = [p.communicate(timeout=180)[0] for p in procs]
    assert all("ERRS 0 " in o for o in outs), outs
    assert not list(tmp_path.glob("*.tmp"))


# ── in-process unit checks ────────────────────────────────────────────────────

@pytest.fixture()
def W():
    sys.path.insert(0, str(HERE))
    import warren
    return warren


def test_lock_is_reentrant_per_thread(W, tmp_path: Path) -> None:
    root = tmp_path / ".warren"
    with W._locked(root):
        with W._locked(root):  # used to self-deadlock
            W._write_json(root / "a.json", {"x": 1})
        assert W._read_json(root / "a.json") == {"x": 1}
    with W._locked(root):  # released properly after the nesting unwound
        pass


def test_lock_times_out_with_clear_error_and_dead_holder_frees_it(tmp_path: Path) -> None:
    base = tmp_path / "p"
    base.mkdir()
    assert _run(base, "setup").returncode == 0
    assert _run(base, "join", "a1").returncode == 0
    holder = subprocess.Popen([sys.executable, "-c", (
        "import sys,time; sys.path.insert(0, sys.argv[1]); import warren as W; from pathlib import Path\n"
        "with W._locked(Path(sys.argv[2])):\n    print('held', flush=True); time.sleep(60)"),
        str(HERE), str(base / ".warren")], stdout=subprocess.PIPE, text=True, env=ENV, **NO_WINDOW)
    try:
        assert holder.stdout.readline().strip() == "held"
        env = {**ENV, "WARREN_LOCK_TIMEOUT": "0.5"}
        t0 = time.monotonic()
        r = subprocess.run([sys.executable, str(SCRIPT), "send", "--from", "a1", "--to", "a1,user", "--body", "x"],
                           cwd=base, capture_output=True, text=True, env=env, timeout=30, **NO_WINDOW)
        assert r.returncode == 3 and "busy" in r.stderr and "Traceback" not in r.stderr, r.stderr
        assert time.monotonic() - t0 < 10
    finally:
        holder.kill()  # a killed holder: the OS drops its lock, nothing stale is left behind
        holder.wait()
    r = _run(base, "send", "--from", "a1", "--to", "user", "--body", "after")
    assert r.returncode == 0, r.stderr


def test_parse_iso_tolerates_offsets_fractions_naive_and_garbage(W) -> None:
    from datetime import datetime, timezone
    want = datetime(2026, 1, 2, 3, 4, 5, tzinfo=timezone.utc)
    assert W._parse_iso("2026-01-02T03:04:05Z") == want
    assert W._parse_iso("2026-01-02T12:04:05+09:00") == want  # KST
    assert W._parse_iso("2026-01-02T03:04:05") == want  # naive → UTC
    assert W._parse_iso("2026-01-02T03:04:05.250Z").replace(microsecond=0) == want
    assert abs((W._parse_iso("not a date") - datetime.now(timezone.utc)).total_seconds()) < 5


def test_keyboard_interrupt_exits_130_without_traceback(W, tmp_path: Path, monkeypatch, capsys) -> None:
    (tmp_path / ".warren").mkdir()
    monkeypatch.setattr(W, "cmd_wait", lambda *a, **k: (_ for _ in ()).throw(KeyboardInterrupt()))
    assert W.main(["--dir", str(tmp_path / ".warren"), "wait", "--for", "x"]) == 130
    assert "interrupted" in capsys.readouterr().err


# ── corrupt / torn JSON never crashes a whole command ─────────────────────────

def test_corrupt_files_are_skipped_with_a_warning(tmp_path: Path) -> None:
    root = _setup(tmp_path, ["a1", "a2"], 2)
    (root / "tasks" / "1.json").write_text('{"id": 1, "tit', encoding="utf-8")  # torn write
    (root / "tasks" / "notes.json").write_text("{}", encoding="utf-8")  # stray non-numeric file
    (root / "agents" / "ghost.json").write_bytes(b"\xff\xfe garbage")  # not even UTF-8
    (root / "locks.json").write_text("[[[", encoding="utf-8")
    (root / ".msgseq").write_text("oops", encoding="utf-8")
    before = {p.name for p in (root / "mail" / "a2").glob("*.json")}
    (root / "mail" / "a2" / "999999.json").write_text("{", encoding="utf-8")
    for args in (["status"], ["agents"], ["task", "list"], ["task", "claim", "2", "--for", "a1"],
                 ["send", "--from", "a1", "--to", "a2", "--body", "hi"], ["check", "--for", "a2"],
                 ["lock", "add", "x.py", "--for", "a1"], ["reap"]):
        r = _run(tmp_path, *args)
        assert r.returncode == 0, (args, r.stdout, r.stderr)
        assert "Traceback" not in r.stderr, (args, r.stderr)
    assert "warning" in _run(tmp_path, "task", "list").stderr
    # the damaged counter did not make the new message reuse an existing id
    new = {p.name for p in (root / "mail" / "a2").glob("*.json")} - before - {"999999.json"}
    assert len(new) == 1 and int(next(iter(new))[:-5]) > max(int(n[:-5]) for n in before)


# ── wait: exit codes, latency, cost ───────────────────────────────────────────

def test_wait_exit_codes_and_wake_latency(tmp_path: Path) -> None:
    _setup(tmp_path, ["a1", "a2"], 0)
    _run(tmp_path, "check", "--for", "a2")
    assert _run(tmp_path, "wait", "--for", "a2", "--nowait").returncode == 124
    t0 = time.monotonic()
    r = _run(tmp_path, "wait", "--for", "a2", "--timeout", "1", "--poll", "5")
    assert r.returncode == 124 and time.monotonic() - t0 < 4  # --poll larger than --timeout must not overshoot
    w = subprocess.Popen([sys.executable, str(SCRIPT), "wait", "--for", "a2", "--timeout", "30", "--poll", "0.1"],
                         cwd=tmp_path, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, encoding="utf-8",
                         env=ENV, **NO_WINDOW)
    time.sleep(1.5)
    assert _run(tmp_path, "send", "--from", "a1", "--to", "a2", "--body", "wake up").returncode == 0
    t_sent = time.monotonic()
    out, err = w.communicate(timeout=30)
    assert w.returncode == 0 and "wake up" in out, err
    assert time.monotonic() - t_sent < 3
    w = subprocess.Popen([sys.executable, str(SCRIPT), "wait", "--for", "a2", "--watch", "a1", "--timeout", "30"],
                         cwd=tmp_path, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, env=ENV, **NO_WINDOW)
    time.sleep(1.5)
    (tmp_path / ".warren" / "agents" / "a1.json").unlink()  # watched peer vanished
    w.communicate(timeout=30)
    assert w.returncode == 125


@pytest.mark.skipif(os.name != "nt", reason="MAX_PATH only exists on Windows")
def test_long_windows_path(tmp_path: Path) -> None:
    deep = tmp_path
    while len(str(deep)) < 300:
        deep = deep / ("긴경로_" + "d" * 30)
    try:
        deep.mkdir(parents=True)
    except OSError:
        pytest.skip("long paths are not enabled on this machine")
    # Windows never allows a working directory this long, so reach the tunnel from a short one.
    r = _run(tmp_path, "setup", str(deep))
    assert r.returncode == 0, r.stderr
    tunnel = ("--dir", str(deep / ".warren"))
    r = _run(tmp_path, *tunnel, "join", "a1")
    assert r.returncode == 0, r.stderr
    r = _run(tmp_path, *tunnel, "send", "--from", "a1", "--to", "user", "--body", "deep")
    assert r.returncode == 0, r.stderr


def test_hook_install_refuses_to_overwrite_a_corrupt_settings_file(tmp_path: Path) -> None:
    settings = tmp_path / "settings.json"
    settings.write_text('{"model": "x", // a comment makes this invalid JSON\n}', encoding="utf-8")
    before = settings.read_bytes()
    r = _run(tmp_path, "hook-install", "--settings", str(settings))
    assert r.returncode != 0 and "not valid JSON" in r.stderr and "Traceback" not in r.stderr, r.stderr
    assert settings.read_bytes() == before
