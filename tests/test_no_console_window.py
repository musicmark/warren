"""Windows: every child process Warren starts must be created without a console window.

A console program started from a windowless parent (the watcher, a hook run by an IDE, the app) gets a brand-new
console unless it is created with CREATE_NO_WINDOW, so the user sees cmd windows flash. These tests guard that
from two sides: statically (every subprocess call site passes NO_WINDOW / creationflags) and at run time (the
flags really reach Popen while real commands run).
"""
from __future__ import annotations

import ast
import os
import subprocess
import sys
from pathlib import Path

import pytest

from wrnlib import ROOT, git_repo, wrn, wrn_inproc

CREATE_NO_WINDOW = 0x08000000
DETACHED_PROCESS = 0x00000008
MODULES = sorted(p for p in ROOT.glob("*.py") if p.name.startswith("warren"))
SPAWNERS = {"run", "Popen", "call", "check_call", "check_output"}
# Call sites allowed to skip the flags, as (module, enclosing function). GUI programs do not belong here: they
# may be reached through a console shim (a .cmd on PATH), and CREATE_NO_WINDOW is harmless for real GUI executables.
# An extension typed as `wrn foo` shares the console it was typed in, so it opens no window and may be interactive.
GUI_LAUNCHES: set = {("warren.py", "_run_extension")}


def _calls(tree: ast.AST):
    """(innermost enclosing function or module, call node) for each subprocess.<spawner>(...) call."""
    owner: dict[ast.AST, ast.AST] = {}

    def visit(node: ast.AST, fn: ast.AST) -> None:
        for child in ast.iter_child_nodes(node):
            inner = child if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef)) else fn
            owner[child] = inner
            visit(child, inner)

    visit(tree, tree)
    for node, fn in owner.items():
        if (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr in SPAWNERS
                and isinstance(node.func.value, ast.Name) and node.func.value.id == "subprocess"):
            yield fn, node


def _hides_window(fn: ast.AST, call: ast.Call) -> bool:
    for kw in call.keywords:
        if kw.arg == "creationflags":
            return True
        if kw.arg is None:  # **something
            if isinstance(kw.value, ast.Name) and kw.value.id == "NO_WINDOW":
                return True
            if isinstance(kw.value, ast.Name):  # **kw built in the same function: it must set creationflags
                src = ast.unparse(fn) if hasattr(ast, "unparse") else ""
                if f'{kw.value.id}["creationflags"]' in src or f"{kw.value.id}['creationflags']" in src \
                        or "NO_WINDOW" in src:
                    return True
    return False


@pytest.mark.parametrize("module", MODULES, ids=lambda p: p.name)
def test_every_subprocess_call_hides_its_window(module: Path) -> None:
    if sys.version_info < (3, 9):
        pytest.skip("ast.unparse needs 3.9")
    tree = ast.parse(module.read_text(encoding="utf-8"))
    bad = []
    for fn, call in _calls(tree):
        if (module.name, getattr(fn, "name", "")) in GUI_LAUNCHES:
            continue
        if not _hides_window(fn, call):
            bad.append(f"{module.name}:{call.lineno}")
    assert not bad, "subprocess call without **NO_WINDOW / creationflags: " + ", ".join(bad)


def _code_only(text: str) -> str:
    """Source without comments and string literals."""
    import io
    import tokenize
    keep = [tok.string for tok in tokenize.generate_tokens(io.StringIO(text).readline)
            if tok.type not in (tokenize.COMMENT, tokenize.STRING)]
    return " ".join(keep)


@pytest.mark.parametrize("module", MODULES, ids=lambda p: p.name)
def test_no_detached_process_flag(module: Path) -> None:
    """DETACHED_PROCESS gives the child no console at all, so every console grandchild (git) opens a new window."""
    code = _code_only(module.read_text(encoding="utf-8"))
    assert "DETACHED_PROCESS" not in code and "0x00000008" not in code, module.name


def test_no_window_constant_matches_platform() -> None:
    from wrnlib import sibling, warren_module
    for mod in (warren_module(), sibling("warren_activity"), sibling("warren_graph"), sibling("warren_helper"),
                sibling("warren_app")):
        nw = getattr(mod, "NO_WINDOW", None)
        assert nw is not None, mod.__name__
        assert nw == ({"creationflags": CREATE_NO_WINDOW} if os.name == "nt" else {}), mod.__name__


def test_real_commands_pass_no_window_to_every_child(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Run commands that start git / shells in-process and look at what actually reached Popen."""
    git_repo(tmp_path, {"a.py": "def f():\n    return 1\n", "b.py": "from a import f\n\ndef g():\n    return f()\n"})
    assert wrn(tmp_path, "setup").returncode == 0
    assert wrn(tmp_path, "join", "claude").returncode == 0
    seen: list[tuple[list, dict]] = []
    real = subprocess.Popen

    class Recording(real):  # type: ignore[misc,valid-type]
        def __init__(self, args, *a, **kw):
            seen.append((args if isinstance(args, list) else [args], kw))
            super().__init__(args, *a, **kw)

    monkeypatch.setattr(subprocess, "Popen", Recording)
    shell = "cmd" if os.name == "nt" else "sh"
    assert wrn_inproc(tmp_path, "graph", "index").returncode == 0
    assert wrn_inproc(tmp_path, "worktree", "add", "--for", "claude").returncode == 0
    assert wrn_inproc(tmp_path, "worktree", "list").returncode == 0
    assert wrn_inproc(tmp_path, "shell", "--for", "claude", "--shell", shell, input_text="echo hi\n").returncode == 0
    monkeypatch.setattr(subprocess, "Popen", real)
    assert len(seen) >= 4
    if os.name == "nt":
        for args, kw in seen:
            flags = kw.get("creationflags", 0)
            assert flags & CREATE_NO_WINDOW and not flags & DETACHED_PROCESS, (args, kw)


def test_checker_catches_a_bare_call() -> None:
    bad = ast.parse("import subprocess\ndef f():\n    subprocess.run(['git', 'status'])\n")
    good = ast.parse("import subprocess\nNO_WINDOW = {}\ndef f():\n    subprocess.run(['git'], **NO_WINDOW)\n"
                     "def g():\n    kw = {}\n    kw['creationflags'] = 1\n    subprocess.Popen(['x'], **kw)\n")
    assert [_hides_window(fn, c) for fn, c in _calls(bad)] == [False]
    assert all(_hides_window(fn, c) for fn, c in _calls(good)) and len(list(_calls(good))) == 2
