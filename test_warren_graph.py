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
