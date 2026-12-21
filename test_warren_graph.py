"""Unit tests for warren_graph.py (wrn graph): extraction, indexing, queries. End-to-end CLI tests live in test_warren.py."""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
import warren_graph as g  # noqa: E402


def syms(lang: str, text: str) -> dict[str, tuple]:
    return {s[0]: s for s in g.extract(lang, text)[0]}


def refs(lang: str, text: str) -> list[tuple]:
    return g.extract(lang, text)[1]


def test_docstring_has_no_rename_artefacts() -> None:
    assert "stdlib `ast` module" in g.__doc__ and "stdlib `wrn`" not in g.__doc__


def test_ts_class_fields_arrow_methods_and_receiver_keywords() -> None:
    ts = ("export class Svc {\n  private handle = async (e: Event): Promise<void> => { this.run(e); };\n"
          "  run(e) { app.use(e); s.match(e); helper(e); }\n}\n")
    s = syms("ts", ts)
    assert s["Svc.handle"][2] == "method" and "Svc.run" in s
    names = {(r[0], r[1]) for r in refs("ts", ts)}
    assert ("Svc.handle", "run") in names
    assert {("Svc.run", "use"), ("Svc.run", "match"), ("Svc.run", "helper")} <= names  # keywords are fine after a dot


def test_kotlin_bodyless_and_expression_declarations_do_not_nest() -> None:
    kt = ("data class P(val x: Int = 1)\nclass Q : Base() {\n    fun f() = compute(1)\n    fun g(): Int { return f() }\n}\n"
          "fun top(a: Int): Int = a + 1\ninterface I {\n    fun a()\n    fun b()\n}\n")
    s = syms("kotlin", kt)
    assert {"P", "Q", "Q.f", "Q.g", "top", "I", "I.a", "I.b"} <= set(s), s
    assert s["P"][4] == 1 and s["Q.f"][4] == 3


def test_java_anonymous_class_is_not_a_method_and_declarations_are_not_calls() -> None:
    java = ("public class A {\n    void run() { Runnable r = new Runnable() { public void run() { go(); } }; }\n"
            "    abstract void decl();\n}\n")
    assert "A.Runnable" not in syms("java", java)
    names = [r[1] for r in refs("java", java)]
    assert "go" in names and "decl" not in names


def test_cpp_php_swift_scala() -> None:
    cpp = ("#include \"util/helper.h\"\nclass Foo : public Base {\npublic:\n    Foo(int x) : a(x) {}\n"
           "    int get() const { return helper(a); }\n    virtual void decl();\n};\n"
           "int Foo::compute(int y) {\n    return get();\n}\nFoo::~Foo() { cleanup(); }\n")
    s = syms("cpp", cpp)
    assert {"Foo", "Foo.Foo", "Foo.get", "Foo.compute", "Foo.~Foo"} <= set(s), s
    r = {(x[0], x[1], x[3]) for x in refs("cpp", cpp)}
    assert ("Foo", "Base", "extends") in r and ("<module>", "helper", "imports") in r
    assert not any(x[1] == "decl" for x in r)

    php = "<?php\nuse App\\Models\\User;\nclass Ctl extends Base {\n    public function index() { return $this->render(User::find(1)); }\n}\n"
    assert "Ctl.index" in syms("php", php)
    assert {"render", "find", "User"} <= {x[1] for x in refs("php", php)}

    swift = ("import Foundation\nprotocol Shape {\n    func area() -> Double\n    func name() -> String\n}\n"
             "struct Sq: Shape {\n    func area() -> Double { return side * side }\n}\nextension Sq {\n    func describe() { print(area()) }\n}\n")
    s = syms("swift", swift)
    assert {"Shape.area", "Shape.name", "Sq.area", "Sq.describe"} <= set(s), s
    assert ("<module>", "Foundation") in {(x[0], x[1]) for x in refs("swift", swift)}

    scala = "trait T { def a(): Int }\ncase class P(x: Int) extends T {\n  def a(): Int = compute(x)\n  def b(): Int = {\n    a() + 1\n  }\n}\n"
    s = syms("scala", scala)
    assert s["P.b"][3:5] == (4, 6) and s["P.a"][3:5] == (3, 3)


@pytest.mark.parametrize("ext,lang", [(".c", "c"), (".hpp", "cpp"), (".php", "php"), (".swift", "swift"), (".scala", "scala")])
def test_new_extensions_are_indexed(ext: str, lang: str) -> None:
    assert g.LANGS[ext] == lang and g._wanted(f"src/x{ext}")


# ── indexing and CLI behaviour (runs warren.py in a throwaway repo) ──────────

import os  # noqa: E402
import sqlite3  # noqa: E402
import subprocess  # noqa: E402
import threading  # noqa: E402

SCRIPT = Path(__file__).resolve().parent / "warren.py"
ENV = {**{k: v for k, v in os.environ.items() if not k.startswith(("AST_", "WARREN_", "CLAUDE_CODE_SESSION_ID", "ANTIGRAVITY_"))},
       "PYTHONUTF8": "1", "WARREN_NO_WATCH": "1"}


def wrn(cwd: Path, *args: str, env: dict | None = None) -> subprocess.CompletedProcess[str]:
    return subprocess.run([sys.executable, str(SCRIPT), *args], cwd=cwd, capture_output=True, text=True, encoding="utf-8",
                          errors="replace", check=False, timeout=60, env={**ENV, **(env or {})})


def git(cwd: Path, *args: str) -> str:
    return subprocess.run(["git", "-c", "user.email=t@t", "-c", "user.name=t", *args], cwd=cwd, capture_output=True,
                          text=True, encoding="utf-8", check=True).stdout.strip()


def rows(repo: Path, sql: str, *args) -> list[tuple]:
    conn = sqlite3.connect(str(repo / ".warren" / "graph.db"))
    try:
        return conn.execute(sql, args).fetchall()
    finally:
        conn.close()


@pytest.fixture()
def repo(tmp_path: Path) -> Path:
    git(tmp_path, "init", "-q")
    (tmp_path / "config.py").write_text("def parse_config(path):\n    return {'path': path}\n", encoding="utf-8")
    (tmp_path / "app.py").write_text("from config import parse_config\n\n\ndef main():\n    return parse_config('a')\n", encoding="utf-8")
    (tmp_path / "util.py").write_text("def f12_3():\n    pass\n\n\ndef f1213_0():\n    pass\n", encoding="utf-8")
    (tmp_path / "src" / "bin").mkdir(parents=True)
    (tmp_path / "src" / "bin" / "tool.rs").write_text("fn main() { run(); }\nfn run() {}\n", encoding="utf-8")
    git(tmp_path, "add", "-A")
    git(tmp_path, "commit", "-q", "-m", "base")
    assert wrn(tmp_path, "setup").returncode == 0
    for name in ("claude", "gemini"):
        assert wrn(tmp_path, "join", name, "--kind", name).returncode == 0
    return tmp_path


def test_search_wildcards_and_tracked_bin_dirs(repo: Path) -> None:
    assert wrn(repo, "graph", "index").returncode == 0
    out = wrn(repo, "graph", "search", "f12_3").stdout
    assert "f12_3" in out and "f1213_0" not in out, out  # _ is not a wildcard
    assert "f1213_0" in wrn(repo, "graph", "search", "f12*").stdout
    assert "src/bin/tool.rs" in wrn(repo, "graph", "search", "run").stdout  # tracked bin/ is source


def test_deleted_and_renamed_files_leave_the_graph(repo: Path) -> None:
    assert wrn(repo, "graph", "index").returncode == 0
    (repo / "util.py").unlink()
    (repo / "config.py").rename(repo / "settings.py")
    assert wrn(repo, "graph", "index").returncode == 0
    out = wrn(repo, "graph", "search", "parse_config").stdout
    assert "settings.py" in out and "config.py:" not in out.replace("settings.py", ""), out
    assert "f12_3" not in wrn(repo, "graph", "search", "f12").stdout
    files = rows(repo, "SELECT COUNT(DISTINCT blob) FROM view_files")[0][0]
    assert rows(repo, "SELECT COUNT(*) FROM blobs")[0][0] == files  # parse results of vanished files are gone


def test_crlf_checkout_keeps_git_blob_ids(tmp_path: Path) -> None:
    git(tmp_path, "init", "-q")
    git(tmp_path, "config", "core.autocrlf", "true")
    (tmp_path / "a.py").write_bytes(b"def a():\r\n    return 1\r\n")  # stored as LF in git, CRLF on disk
    git(tmp_path, "add", "-A")
    git(tmp_path, "commit", "-q", "-m", "base")
    assert wrn(tmp_path, "setup").returncode == 0
    assert wrn(tmp_path, "graph", "index").returncode == 0
    want = git(tmp_path, "rev-parse", "HEAD:a.py")
    assert rows(tmp_path, "SELECT blob FROM view_files WHERE path='a.py'") == [(want,)]
    (tmp_path / "a.py").write_bytes(b"def a():\r\n    return 1\r\n")  # touched, same content: must not look changed
    os.utime(tmp_path / "a.py", (1_000_000_000, 1_000_000_000))
    assert wrn(tmp_path, "graph", "index").returncode == 0
    assert rows(tmp_path, "SELECT blob FROM view_files WHERE path='a.py'") == [(want,)]


def test_fresh_mtime_is_rehashed_next_time(tmp_path: Path) -> None:
    (tmp_path / "x.py").write_text("def x():\n    pass\n", encoding="utf-8")
    conn = g._connect(tmp_path / "graph.db")
    try:
        conn.execute("BEGIN")
        g._index_view(conn, "base", tmp_path)
        conn.execute("COMMIT")
        assert conn.execute("SELECT mtime_ns FROM view_files").fetchone()[0] == -1  # just written: not trusted yet
        os.utime(tmp_path / "x.py", (1_000_000_000, 1_000_000_000))
        conn.execute("BEGIN")
        g._index_view(conn, "base", tmp_path)
        conn.execute("COMMIT")
        assert conn.execute("SELECT mtime_ns FROM view_files").fetchone()[0] == 1_000_000_000 * 10**9
    finally:
        conn.close()


def test_corrupt_graph_db_is_rebuilt(repo: Path) -> None:
    (repo / ".warren" / "graph.db").write_bytes(b"this is not a database" * 100)
    r = wrn(repo, "graph", "index")
    assert r.returncode == 0, r.stderr
    assert (repo / ".warren" / "graph.db.corrupt").exists()
    assert "parse_config" in wrn(repo, "graph", "search", "parse").stdout


def test_parallel_queries_while_files_change(repo: Path) -> None:
    assert wrn(repo, "graph", "index").returncode == 0
    results: list[subprocess.CompletedProcess] = []

    def query(i: int) -> None:
        (repo / f"extra{i}.py").write_text(f"def extra{i}():\n    parse_config('x')\n", encoding="utf-8")
        results.append(wrn(repo, "graph", "index" if i % 2 else "callers", *([] if i % 2 else ["parse_config"])))

    ts = [threading.Thread(target=query, args=(i,)) for i in range(6)]
    [t.start() for t in ts]
    [t.join() for t in ts]
    assert all(r.returncode == 0 for r in results), [r.stderr for r in results if r.returncode]
    out = wrn(repo, "graph", "index").stdout
    assert "base: 10 files" in out, out


def test_target_paths_relative_to_cwd_and_absolute(repo: Path) -> None:
    assert wrn(repo, "graph", "index").returncode == 0
    for spec in ("./config.py:parse_config", str(repo / "config.py") + ":parse_config", "config.py"):
        out = wrn(repo, "graph", "callers", spec).stdout
        assert "app.py:5  main" in out, (spec, out)
    sub = repo / "src" / "bin"
    assert "tool.rs:1  main" in wrn(sub, "graph", "callers", "tool.rs:run").stdout
    assert g.normalize_spec("src\\x.py:f", [repo], cwd=repo) == "src/x.py:f"


def test_moved_symbol_flags_importers_only(repo: Path) -> None:
    for name in ("claude", "gemini"):
        assert wrn(repo, "worktree", "add", "--for", name).returncode == 0
    wt = repo / ".warren" / "worktrees"
    git(wt / "claude", "mv", "config.py", "settings.py")
    (wt / "gemini" / "app.py").write_text((repo / "app.py").read_text(encoding="utf-8") + "\n\ndef again():\n    return main()\n",
                                          encoding="utf-8")
    assert wrn(repo, "graph", "index").returncode == 0
    out = wrn(repo, "graph", "changes", "--agent", "claude", env={"WARREN_LANG": "en"}).stdout
    assert "moved" in out and "settings.py" in out and "removed" not in out, out
    out = wrn(repo, "graph", "conflicts", env={"WARREN_LANG": "en"}).stdout
    assert "[high] claude moved settings.py:parse_config" in out and "app.py:1" in out, out


def test_english_output(repo: Path) -> None:
    env = {"WARREN_LANG": "en"}
    assert "base: 4 files" in wrn(repo, "graph", "index", env=env).stdout
    assert "no symbol matches 'zzz'" in wrn(repo, "graph", "search", "zzz", env=env).stdout
    r = wrn(repo, "graph", "callers", "nope", env=env)
    assert r.returncode == 2 and "not found" in r.stderr
    out = wrn(repo, "graph", "stats", env=env).stdout
    assert "languages (base): python 3, rust 1" in out and "parse errors: 0" in out, out
