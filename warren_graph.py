"""wrn graph — one code graph shared by every agent in a Warren tunnel. Stdlib only.

Stored in <tunnel>/graph.db (SQLite, WAL). Parse results are keyed by the git blob id of the file
content, so a file that is identical in several worktrees is parsed once and shared by all:

  blobs(blob, lang, error)                         one row per distinct file content
  symbols(blob, qual, name, kind, line, end_line, sig, body_hash)
  refs(blob, src, name, hint, kind, line)          calls / instantiates / extends / decorates / imports
  views(view, path, indexed_at)                    'base' = main checkout, '<agent>' = that agent's worktree
  view_files(view, path, blob, mtime_ns, size)

An agent's delta is every view_files row whose blob differs from base. Views are refreshed
incrementally (stat first, hash only files whose mtime/size moved) before each query, so nobody
has to remember to sync. One writer at a time (<tunnel>/graph.lock); readers never wait (WAL).

Python is parsed with the stdlib `ast` module. JS/TS, Go, Java, Kotlin, C#, Rust, C/C++, PHP, Swift and Scala
go through a comment/string-aware scanner with per-language patterns. References are resolved by name, and
results say when a name has several definitions.
"""
from __future__ import annotations

import ast as pyast
import bisect
import hashlib
import os
import re
import sqlite3
import subprocess
import time
from collections import defaultdict, deque
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path

# Windows: start console children (git, taskkill, python) without a console window of their own.
# Without this, a process that has no visible console (the background watcher, hooks run by a GUI app)
# makes Windows pop up a new cmd window for every child, which flashes on screen.
NO_WINDOW: dict = {"creationflags": 0x08000000} if os.name == "nt" else {}  # CREATE_NO_WINDOW

EXTRACTOR_VERSION = "2"
MAX_FILE_BYTES = 1_000_000
REFRESH_THROTTLE_SEC = 2.0
LANGS = {
    ".py": "python", ".pyi": "python",
    ".js": "js", ".jsx": "js", ".mjs": "js", ".cjs": "js",
    ".ts": "ts", ".tsx": "ts", ".mts": "ts", ".cts": "ts",
    ".go": "go", ".java": "java", ".kt": "kotlin", ".kts": "kotlin", ".cs": "csharp", ".rs": "rust",
    ".c": "c", ".h": "cpp", ".cc": "cpp", ".cpp": "cpp", ".cxx": "cpp", ".hh": "cpp", ".hpp": "cpp", ".hxx": "cpp",
    ".php": "php", ".swift": "swift", ".scala": "scala", ".sc": "scala",
}
SKIP_DIRS = {".git", ".warren", ".ast", "node_modules", "__pycache__", ".venv", "venv", "env", "dist", "build", "target",
             ".next", ".nuxt", ".mypy_cache", ".pytest_cache", ".tox", ".idea", ".vscode", "vendor", "bin", "obj"}
GRAPH_IGNORE = ("graph.db", "graph.db-wal", "graph.db-shm", "graph.lock")
CONTAINERS = ("class", "interface", "impl")
SEVERITY_ORDER = {"높음": 0, "중간": 1, "낮음": 2}

SCHEMA = """
CREATE TABLE IF NOT EXISTS meta(k TEXT PRIMARY KEY, v TEXT);
CREATE TABLE IF NOT EXISTS blobs(blob TEXT PRIMARY KEY, lang TEXT, error TEXT);
CREATE TABLE IF NOT EXISTS symbols(blob TEXT, qual TEXT, name TEXT, kind TEXT, line INTEGER, end_line INTEGER, sig TEXT, body_hash TEXT);
CREATE INDEX IF NOT EXISTS sym_blob ON symbols(blob);
CREATE INDEX IF NOT EXISTS sym_name ON symbols(name);
CREATE TABLE IF NOT EXISTS refs(blob TEXT, src TEXT, name TEXT, hint TEXT, kind TEXT, line INTEGER);
CREATE INDEX IF NOT EXISTS ref_blob ON refs(blob);
CREATE INDEX IF NOT EXISTS ref_name ON refs(name);
CREATE TABLE IF NOT EXISTS views(view TEXT PRIMARY KEY, path TEXT, indexed_at TEXT);
CREATE TABLE IF NOT EXISTS view_files(view TEXT, path TEXT, blob TEXT, mtime_ns INTEGER, size INTEGER, PRIMARY KEY(view, path));
CREATE INDEX IF NOT EXISTS vf_blob ON view_files(blob);
"""

KEYWORDS = {
    "if", "else", "elif", "for", "foreach", "while", "do", "switch", "case", "catch", "try", "finally", "return",
    "function", "func", "fn", "fun", "def", "class", "new", "delete", "typeof", "instanceof", "sizeof", "await",
    "yield", "import", "export", "from", "require", "super", "this", "self", "match", "loop", "defer",
    "select", "in", "of", "let", "var", "const", "synchronized", "lock", "using", "when", "assert", "throw",
    "throws", "with", "is", "as", "where", "void", "and", "or", "not", "lambda", "struct", "enum", "interface",
    "impl", "trait", "type", "default", "static", "public", "private", "protected", "internal", "override",
    "async", "unsafe", "extern", "mod", "pub", "crate", "use", "package", "namespace", "object", "init",
}


def now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def blob_id(data: bytes) -> str:
    """Same id git gives the content (`git hash-object`), so commit blobs share the cache."""
    return hashlib.sha1(b"blob %d\0" % len(data) + data).hexdigest()


def _h(text: str) -> str:
    return hashlib.sha1(text.encode("utf-8", "replace")).hexdigest()[:16]


# ── extraction: python ────────────────────────────────────────────────────────

def _py_callee(func: pyast.AST) -> tuple[str | None, str]:
    if isinstance(func, pyast.Name):
        return func.id, func.id
    if isinstance(func, pyast.Attribute):
        try:
            hint = pyast.unparse(func)
        except Exception:
            hint = func.attr
        return func.attr, hint[:120]
    return None, ""


def extract_python(text: str) -> tuple[list[tuple], list[tuple]]:
    tree = pyast.parse(text)
    syms: list[tuple] = []
    refs: list[tuple] = []
    src_lines = text.splitlines()

    def body_hash(start: int, end: int) -> str:  # formatting, blank lines and comment lines do not count
        return _h("\n".join(s for s in (ln.strip() for ln in src_lines[start - 1: end]) if s and not s.startswith("#")))

    class V(pyast.NodeVisitor):
        def __init__(self) -> None:
            self.stack: list[tuple[str, str]] = []  # (qual, kind)

        def src(self) -> str:
            return self.stack[-1][0] if self.stack else "<module>"

        def _symbol(self, node, kind: str, sig: str) -> str:
            qual = f"{self.stack[-1][0]}.{node.name}" if self.stack else node.name
            end = getattr(node, "end_lineno", None) or node.lineno
            syms.append((qual, node.name, kind, node.lineno, end, sig[:200], body_hash(node.lineno, end)))
            for d in node.decorator_list:
                name, hint = _py_callee(d.func if isinstance(d, pyast.Call) else d)
                if name:
                    refs.append((qual, name, hint, "decorates", d.lineno))
            return qual

        def visit_ClassDef(self, node: pyast.ClassDef) -> None:
            bases = []
            for b in node.bases:
                name, hint = _py_callee(b.value if isinstance(b, pyast.Subscript) else b)
                if name:
                    bases.append(hint)
            qual = self._symbol(node, "class", f"class {node.name}({', '.join(bases)})")
            for b in node.bases:
                name, hint = _py_callee(b.value if isinstance(b, pyast.Subscript) else b)
                if name:
                    refs.append((qual, name, hint, "extends", b.lineno))
            self.stack.append((qual, "class"))
            for child in node.body:
                self.visit(child)
            self.stack.pop()

        def _func(self, node) -> None:
            kind = "method" if self.stack and self.stack[-1][1] == "class" else "function"
            try:
                args = pyast.unparse(node.args)
                ret = f" -> {pyast.unparse(node.returns)}" if node.returns else ""
            except Exception:
                args, ret = "...", ""
            prefix = "async def" if isinstance(node, pyast.AsyncFunctionDef) else "def"
            qual = self._symbol(node, kind, f"{prefix} {node.name}({args}){ret}")
            self.stack.append((qual, kind))
            for child in node.body:
                self.visit(child)
            self.stack.pop()

        visit_FunctionDef = _func
        visit_AsyncFunctionDef = _func

        def visit_Call(self, node: pyast.Call) -> None:
            name, hint = _py_callee(node.func)
            if name:
                refs.append((self.src(), name, hint, "instantiates" if name[:1].isupper() else "calls", node.lineno))
            self.generic_visit(node)

        def visit_Import(self, node: pyast.Import) -> None:
            for a in node.names:
                refs.append((self.src(), a.name.split(".")[-1], a.name, "imports", node.lineno))

        def visit_ImportFrom(self, node: pyast.ImportFrom) -> None:
            mod = "." * node.level + (node.module or "")
            for a in node.names:
                if a.name != "*":
                    refs.append((self.src(), a.name, f"{mod}.{a.name}", "imports", node.lineno))

    V().visit(tree)
    return syms, refs


# ── extraction: brace languages ───────────────────────────────────────────────

_ID = r"[A-Za-z_$][\w$]*"
_MOD = r"(?:(?:public|private|protected|internal|static|final|abstract|synchronized|override|virtual|async|native|default|sealed|extern|unsafe|new|partial|readonly)\s+)*"


def _pats(*items: tuple[str, str]) -> list[tuple[re.Pattern, str]]:
    return [(re.compile(p.replace("ID", _ID), re.M), k) for p, k in items]


# a definition starts a line, or follows `{` / `;` on the same line (`class A { run() { ... } }`)
_LEAD = r"(?:^|(?<=[{;]))[ \t]*"
_JS = _pats(
    (r"(?:^[ \t]*|(?<=[;{}()\[,=:?&|!]))\s*(?:export\s+)?(?:default\s+)?(?:declare\s+)?(?:async\s+)?function\b\s*\*?\s*(?P<name>ID)", "function"),
    (r"^[ \t]*(?:export\s+)?(?:default\s+)?(?:declare\s+)?(?:abstract\s+)?class\s+(?P<name>ID)(?:\s*<[^>{]*>)?(?P<rest>[^{]*)", "class"),
    (r"^[ \t]*(?:export\s+)?(?:declare\s+)?interface\s+(?P<name>ID)(?:\s*<[^>{]*>)?(?P<rest>[^{]*)", "interface"),
    (r"^[ \t]*(?:export\s+)?(?:const|let|var)\s+(?P<name>ID)\s*(?::[^=\n]+)?=\s*(?:async\s+)?(?:function\b|(?:<[^>]*>\s*)?\([^)]*\)\s*(?::[^=\n]+)?=>|ID\s*=>)", "function"),
    (_LEAD + r"(?:(?:public|private|protected|static|async|readonly|override|abstract|get|set)\s+)*\*?#?(?P<name>ID)\s*(?:<[^>()]*>)?\s*\([^)]*\)\s*(?::\s*[^{;=\n]+)?\{", "method?"),
    # class fields holding an arrow function: `handle = async (e: Event) => { ... }`
    (_LEAD + r"(?:(?:public|private|protected|static|readonly|override)\s+)*#?(?P<name>ID)[?!]?\s*(?::[^=\n;]+)?=\s*(?:async\s+)?(?:\([^)]*\)|ID)\s*(?::[^=\n;]+)?=>", "method?"),
)
_DECL_TYPE = r"(?!(?:new|return|throw|else|case|await|yield)\b)"  # `new Runnable() {` is not a method
_C_TYPE = r"(?!(?:return|else|if|while|for|switch|case|do|delete|new|throw|goto|sizeof)\b)"
_PATTERNS = {
    "js": _JS,
    "ts": _JS,
    "go": _pats(
        (r"^func\s+\(\s*(?:\w+\s+)?\*?(?P<recv>\w+)(?:\[[^\]]*\])?\s*\)\s*(?P<name>\w+)", "method"),
        (r"^func\s+(?P<name>\w+)", "function"),
        (r"^type\s+(?P<name>\w+)(?:\[[^\]]*\])?\s+struct\b", "class"),
        (r"^type\s+(?P<name>\w+)(?:\[[^\]]*\])?\s+interface\b", "interface"),
    ),
    "java": _pats(
        (r"^[ \t]*" + _MOD + r"(?:class|interface|enum|record|struct)\s+(?P<name>\w+)(?:\s*<[^>{]*>)?(?P<rest>[^{;]*)", "class"),
        (_LEAD + _MOD + r"(?:<[^>]+>\s+)?" + _DECL_TYPE + r"[\w<>\[\],.?]+(?:\s*<[^>()]*>)?\s+(?P<name>\w+)\s*\([^;{}]*\)\s*(?:throws\s+[\w.,\s]+)?(?=\s*\{)", "method?"),
    ),
    "kotlin": _pats(
        (r"^[ \t]*(?:\w+\s+)*(?:class|interface|object)\s+(?P<name>\w+)(?P<rest>[^{\n]*)", "class"),
        (r"^[ \t]*(?:\w+\s+)*fun\s+(?:<[^>]*>\s*)?(?:(?P<recv>\w+)(?:<[^>]*>)?\.)?(?P<name>\w+)\s*\(", "function"),
    ),
    "rust": _pats(
        (_LEAD + r"(?:pub(?:\([^)]*\))?\s+)?(?:(?:async|unsafe|const|extern(?:\s+\"[^\"]*\")?)\s+)*fn\s+(?P<name>\w+)", "function"),
        (r"^[ \t]*(?:pub(?:\([^)]*\))?\s+)?(?:struct|enum|union)\s+(?P<name>\w+)", "class"),
        (r"^[ \t]*(?:pub(?:\([^)]*\))?\s+)?trait\s+(?P<name>\w+)", "interface"),
        (r"^[ \t]*(?:unsafe\s+)?impl(?:\s*<[^>{]*>)?\s+(?:(?P<trait>[\w:]+)(?:<[^>{]*>)?\s+for\s+)?(?P<name>[\w:]+)", "impl"),
    ),
    "cpp": _pats(
        (r"^[ \t]*(?:template\s*<[^;{]*?>\s*)?(?:class|struct|union)\s+(?:\w+\s+)?(?P<name>\w+)(?P<rest>[^;{()]*)(?=\{)", "class"),
        (_LEAD + _C_TYPE + r"(?:[\w:<>,*&~]+[ \t]+[*&]*)+(?:(?P<recv>\w+)::)?(?P<name>~?\w+)\s*\([^;{}]*\)\s*(?:(?:const|noexcept|override|final)\b\s*)*(?:->[^;{]*)?(?=\{)", "function"),
        (_LEAD + r"(?P<recv>\w+)::(?P<name>~?\w+)\s*\([^;{}]*\)\s*(?::[^;{]*)?(?=\{)", "function"),  # constructors, destructors
        (_LEAD + r"(?:explicit\s+|virtual\s+)?(?P<name>~?\w+)\s*\([^;{}]*\)\s*(?:(?:const|noexcept|override)\b\s*)*(?::[^;{]*)?(?=\{)", "method?"),
    ),
    "php": _pats(
        (r"^[ \t]*(?:(?:abstract|final|readonly)\s+)*(?:class|trait|enum)\s+(?P<name>\w+)(?P<rest>[^{]*)", "class"),
        (r"^[ \t]*interface\s+(?P<name>\w+)(?P<rest>[^{]*)", "interface"),
        (_LEAD + r"(?:(?:public|private|protected|static|final|abstract)\s+)*function\s+&?(?P<name>\w+)", "function"),
    ),
    "swift": _pats(
        (r"^[ \t]*(?:@?\w+(?:\([^)\n]*\))?\s+)*(?:class|struct|enum|actor)\s+(?P<name>\w+)(?P<rest>[^{\n]*)", "class"),
        (r"^[ \t]*(?:@?\w+(?:\([^)\n]*\))?\s+)*protocol\s+(?P<name>\w+)(?P<rest>[^{\n]*)", "interface"),
        (r"^[ \t]*(?:@?\w+(?:\([^)\n]*\))?\s+)*extension\s+(?P<name>[\w.]+)(?P<rest>[^{\n]*)", "impl"),
        (_LEAD + r"(?:@?\w+(?:\([^)\n]*\))?\s+)*func\s+(?P<name>\w+)", "function"),
    ),
    "scala": _pats(
        (r"^[ \t]*(?:\w+\s+)*(?:class|object)\s+(?P<name>\w+)(?P<rest>[^{\n]*)", "class"),
        (r"^[ \t]*(?:\w+\s+)*trait\s+(?P<name>\w+)(?P<rest>[^{\n]*)", "interface"),
        (_LEAD + r"(?:\w+\s+)*def\s+(?P<name>\w+)", "function"),
    ),
}
_PATTERNS["csharp"] = _PATTERNS["java"]
_PATTERNS["c"] = _PATTERNS["cpp"]
# languages where a declaration may have no body or an `= expr` body, so it ends at a line break, not at `{...}`
_LINE_DECL = {"kotlin", "swift", "scala"}
# languages where `Type name(...)` with no body is a declaration; the text before the name on its line looks like a type
_TYPED_DECL = {"java", "csharp", "c", "cpp"}
_DECL_HEAD = re.compile(r"[ \t]*(?!(?:return|throw|else|case|await|yield|co_return|co_await|goto)\b)(?:[\w:<>,\[\]]+[ \t]+)*[\w:<>,\[\]]+[ \t*&]+")

_STR = r"\"(?:\\.|[^\"\\\n])*\"|'(?:\\.|[^'\\\n])*'"
_STRIP = {
    "js": r"//[^\n]*|/\*.*?\*/|" + _STR + r"|`(?:\\.|[^`\\])*`",
    "go": r"//[^\n]*|/\*.*?\*/|" + _STR + r"|`[^`]*`",
    "java": r"//[^\n]*|/\*.*?\*/|\"\"\".*?\"\"\"|" + _STR,
    "rust": r"//[^\n]*|/\*.*?\*/|\"(?:\\.|[^\"\\])*\"",
    "cpp": r"//[^\n]*|/\*.*?\*/|^[ \t]*#(?:\\\n|[^\n])*|" + _STR,  # preprocessor lines can hold unbalanced braces
    "php": r"//[^\n]*|#[^\n]*|/\*.*?\*/|\"(?:\\.|[^\"\\])*\"|'(?:\\.|[^'\\])*'",
}
_STRIP["ts"] = _STRIP["js"]
_STRIP["kotlin"] = _STRIP["csharp"] = _STRIP["swift"] = _STRIP["scala"] = _STRIP["java"]
_STRIP["c"] = _STRIP["cpp"]
_STRIP_RE = {k: re.compile(v, re.S | re.M) for k, v in _STRIP.items()}

_CALL_RE = re.compile(
    r"(?P<new>\bnew\s+)?(?P<recv>(?:[A-Za-z_$][\w$]*\s*(?:\.|::|\?\.|->)\s*)*)(?P<name>[A-Za-z_$][\w$]*)\s*(?:::<[^>]*>|<[\w$.,\s\[\]]*>)?\s*\(")
_IMPORTS = {
    "js": [re.compile(r"^\s*import\s+(?:type\s+)?(?P<what>[^'\";]*?)\s*from\s*['\"](?P<mod>[^'\"]+)['\"]", re.M),
           re.compile(r"^\s*import\s*['\"](?P<mod>[^'\"]+)['\"]", re.M),
           re.compile(r"\b(?:require|import)\(\s*['\"](?P<mod>[^'\"]+)['\"]\s*\)")],
    "go": [re.compile(r"^import\s+(?:\w+\s+)?\"(?P<mod>[^\"]+)\"", re.M)],
    "java": [re.compile(r"^\s*import\s+(?:static\s+)?(?P<mod>[\w.]+?)(?:\.\*)?\s*;", re.M)],
    "kotlin": [re.compile(r"^\s*import\s+(?P<mod>[\w.]+)", re.M)],
    "csharp": [re.compile(r"^\s*using\s+(?:static\s+)?(?P<mod>[\w.]+)\s*;", re.M)],
    "rust": [re.compile(r"^\s*(?:pub\s+)?use\s+(?P<mod>[^;]+);", re.M)],
    "cpp": [re.compile(r"^\s*#\s*include\s*[<\"](?P<mod>[^>\"]+)[>\"]", re.M)],
    "php": [re.compile(r"^\s*use\s+(?:function\s+|const\s+)?(?P<mod>[\w\\]+)(?:\s+as\s+\w+)?\s*;", re.M)],
    "swift": [re.compile(r"^[ \t]*(?:@\w+[ \t]+)?import[ \t]+(?:(?:typealias|struct|class|enum|protocol|let|var|func)[ \t]+)?(?P<mod>[\w.]+)", re.M)],
    "scala": [re.compile(r"^\s*import\s+(?P<mod>[\w.]+)", re.M)],
}
_IMPORTS["ts"] = _IMPORTS["js"]
_IMPORTS["c"] = _IMPORTS["cpp"]
_GO_IMPORT_BLOCK = re.compile(r"^import\s*\(([^)]*)\)", re.M)


def _blank(m: re.Match) -> str:
    s = m.group(0)
    if s[:1] in "\"'`" and len(s) >= 2:  # keep the quotes, blank the contents
        return s[0] + re.sub(r"[^\n]", " ", s[1:-1]) + s[-1]
    return re.sub(r"[^\n]", " ", s)


def _bases(rest: str) -> list[str]:
    rest = rest or ""
    for _ in range(3):
        rest = re.sub(r"\([^()]*\)", "", rest)
    rest = re.sub(r"<[^<>]*>", "", rest)
    m = re.search(r"(?:\bextends\b|\bimplements\b|:)(.*)", rest, re.S)
    if not m:
        return []
    words = re.findall(r"[A-Za-z_$][\w$.]*", m.group(1))
    skip = ("extends", "implements", "where", "class", "struct", "new", "with", "public", "private", "protected", "virtual", "final")
    return [w.split(".")[-1] for w in words if w not in skip]


def _import_names(lang: str, m: re.Match) -> list[tuple[str, str]]:
    mod = m.group("mod").strip()
    out = []
    if lang in ("js", "ts"):
        what = m.groupdict().get("what") or ""
        what = re.sub(r"\btype\b", " ", what)
        for part in re.split(r"[,{}]", what):
            part = part.strip()
            if not part or part.startswith("*"):
                continue
            out.append((part.split(" as ")[0].strip(), mod))
        base = re.sub(r"\.(?:[cm]?[jt]sx?)$", "", mod.rstrip("/").split("/")[-1])
        out.append((base, mod))
    elif lang in ("c", "cpp"):
        out.append((mod.split("/")[-1].split(".")[0], mod))
    elif lang == "php":
        out.append((mod.split("\\")[-1], mod))
    elif lang == "rust":
        for ident in re.findall(r"\b([A-Za-z_]\w*)\b(?!\s*::)", mod):
            if ident not in ("self", "super", "crate", "as"):
                out.append((ident, mod))
    else:
        out.append((mod.split("/")[-1].split(".")[-1], mod))
    return [(n, h) for n, h in out if re.fullmatch(r"[A-Za-z_$][\w$]*", n)]


def _decl_end(code: str, i: int) -> tuple[int, int, bool]:
    """Kotlin/Swift/Scala: where the declaration that continues at offset i stops.
    Returns (sig_end, stop, has_block): a `{` at bracket depth 0 opens the body; an `=` gives an expression
    body that runs to the end of the line (or the next line if nothing follows the `=`); a line break that
    is not continued by `{ : , . =` or `where`, or a `;` / `}`, ends a declaration that has no body."""
    depth, j, n = 0, i, min(len(code), i + 2000)

    def eol(k: int) -> int:
        e = code.find("\n", k)
        return len(code) - 1 if e < 0 else e - 1

    while j < n:
        c = code[j]
        if c in "([":
            depth += 1
        elif c in ")]":
            depth = max(0, depth - 1)
        elif depth == 0:
            if c == "{":
                return j, j, True
            if c in ";}":
                return j, j - 1, False
            if c == "=" and code[j + 1: j + 2] not in ("=", ">") and code[j - 1: j] not in ("=", "!", "<", ">"):
                k = j + 1
                while k < n and code[k] in " \t\r\n":
                    k += 1
                if code[k: k + 1] == "{":  # Scala `def f() = { ... }`
                    return j, k, True
                end = eol(j)
                if not code[j + 1: end + 1].strip():
                    end = eol(end + 2)
                return j, end, False
            if c == "\n":
                rest = code[j + 1: n].lstrip()
                if not (rest[:1] in ("{", ":", ",", ".", "=") or re.match(r"where\b", rest)):
                    return j, j - 1, False
        j += 1
    return n, n, False


def extract_brace(text: str, lang: str) -> tuple[list[tuple], list[tuple]]:
    code = _STRIP_RE[lang].sub(_blank, text)
    starts = [0] + [m.end() for m in re.finditer(r"\n", code)]

    def line_of(pos: int) -> int:
        return bisect.bisect_right(starts, pos)

    match: dict[int, int] = {}
    stack: list[int] = []
    for m in re.finditer(r"[{}]", code):
        if m.group(0) == "{":
            stack.append(m.start())
        elif stack:
            match[stack.pop()] = m.start()

    defs = []  # dict(name, kind, line, end, pos, stop, recv, bases, sig); pos/stop are offsets in code
    seen = set()
    for pat, kind in _PATTERNS[lang]:
        for m in pat.finditer(code):
            name = m.group("name")
            if not name or name in KEYWORDS:
                continue
            pos = m.start("name")
            if pos in seen:
                continue
            seen.add(pos)
            if lang in _LINE_DECL:
                sig_end, stop, block = _decl_end(code, m.end("name"))
                if block and stop in match:
                    stop = match[stop]
            else:
                window = code[m.end("name"): m.end("name") + 600]
                hit = re.search(r"[{};]", window)
                sig_end = stop = m.end("name") + (hit.start() if hit else len(window))
                if hit and hit.group(0) == "{" and stop in match:
                    stop = match[stop]
                elif hit and hit.group(0) == "}":  # a body-less declaration right before its container closes
                    stop -= 1
            gd = m.groupdict()
            bases = _bases(gd.get("rest") or "")
            if gd.get("trait"):
                bases.append(gd["trait"].split("::")[-1])
            defs.append({"name": name.split("::")[-1], "kind": kind, "line": line_of(pos), "end": line_of(stop), "pos": pos,
                         "stop": stop, "recv": gd.get("recv"), "bases": bases,
                         "sig": " ".join(code[m.start(): sig_end].split())[:200]})
    defs.sort(key=lambda d: (d["pos"], -d["stop"]))

    # one sweep over nested-or-disjoint ranges: the stack holds the defs that enclose the current position
    kept: list[dict] = []
    stack: list[dict] = []
    for d in defs:
        while stack and stack[-1]["stop"] < d["pos"]:
            stack.pop()
        p = stack[-1] if stack and stack[-1]["stop"] >= d["stop"] else None
        if d["kind"] == "method?":
            if not p or p["kind"] not in CONTAINERS:
                continue
            d["kind"] = "method"
        if d["recv"]:
            d["qual"], d["kind"] = f"{d['recv']}.{d['name']}", "method"
        elif p is not None:
            d["qual"] = f"{p['qual']}.{d['name']}" if p["kind"] != "impl" else f"{p['name']}.{d['name']}"
            if p["kind"] in CONTAINERS and d["kind"] == "function":
                d["kind"] = "method"
        else:
            d["qual"] = d["name"]
        kept.append(d)
        stack.append(d)

    syms, refs = [], []
    for d in kept:
        body = " ".join(code[d["pos"]: d["stop"] + 1].split())
        if d["kind"] != "impl":
            syms.append((d["qual"], d["name"], d["kind"], d["line"], d["end"], d["sig"], _h(body)))
        for b in d["bases"]:
            refs.append((d["qual"], b, b, "extends", d["line"]))

    def_pos = {d["pos"] for d in defs}
    scope: list[dict] = []
    nxt = 0
    for m in _CALL_RE.finditer(code):  # calls come in offset order, so the enclosing def is found with the same sweep
        name = m.group("name")
        at = m.start("name")
        while nxt < len(kept) and kept[nxt]["pos"] <= at:
            while scope and scope[-1]["stop"] < kept[nxt]["pos"]:
                scope.pop()
            scope.append(kept[nxt])
            nxt += 1
        while scope and scope[-1]["stop"] < at:
            scope.pop()
        if at in def_pos or code[at - 1: at] == "~":
            continue
        before = code[max(0, m.start() - 12): m.start()]
        if re.search(r"\b(?:function|fn|func|fun|def)\s*$", before):
            continue
        recv = re.sub(r"\s+", "", m.group("recv") or "")
        if not recv and re.search(r"(?:\.|\?\.|::|->)\s*$", code[max(0, m.start() - 4): m.start()]):
            recv = "."  # chained call on an expression, e.g. new X().start()
        if name in KEYWORDS and (not recv or name in ("super", "this", "self")):  # `app.use(...)`, `s.match(...)` are calls
            continue
        if not recv and not m.group("new") and lang in _TYPED_DECL:  # `virtual void stop();` declares, it does not call
            head = code[code.rfind("\n", 0, m.start()) + 1: m.start()]
            if _DECL_HEAD.fullmatch(head):
                continue
        kind = "instantiates" if m.group("new") or (lang == "kotlin" and name[:1].isupper()) else "calls"
        src = next((d["qual"] for d in reversed(scope) if d["kind"] != "impl"), "<module>")
        refs.append((src, name, (recv + name)[:120], kind, line_of(at)))
    for pat in _IMPORTS[lang]:
        for m in pat.finditer(text):
            for name, hint in _import_names(lang, m):
                refs.append(("<module>", name, hint[:120], "imports", line_of(m.start())))
    if lang == "go":
        for m in _GO_IMPORT_BLOCK.finditer(text):
            line0 = text.count("\n", 0, m.start()) + 1
            for q in re.finditer(r"\"([^\"]+)\"", m.group(1)):
                refs.append(("<module>", q.group(1).split("/")[-1], q.group(1), "imports", line0 + m.group(1).count("\n", 0, q.start())))
    return syms, refs


def extract(lang: str, text: str) -> tuple[list[tuple], list[tuple]]:
    if lang == "python":
        return extract_python(text)
    return extract_brace(text, lang)


# ── storage ───────────────────────────────────────────────────────────────────

def open_db(root: Path) -> sqlite3.Connection:
    _ensure_gitignore(root)
    conn = sqlite3.connect(str(root / "graph.db"), timeout=30, isolation_level=None)
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA synchronous=NORMAL")
    conn.executescript(SCHEMA)
    return conn


def _ensure_gitignore(root: Path) -> None:
    gi = root / ".gitignore"
    have = gi.read_text(encoding="utf-8").splitlines() if gi.exists() else []
    missing = [x for x in GRAPH_IGNORE if x not in have]
    if missing:
        gi.write_text("\n".join(have + missing) + "\n", encoding="utf-8")


@contextmanager
def _writer(root: Path, core):
    with open(root / "graph.lock", "a+b") as fh:
        core._flock_acquire(fh.fileno(), shared=False, nonblocking=False)
        try:
            yield
        finally:
            core._flock_release(fh.fileno())


def _meta(conn: sqlite3.Connection, k: str) -> str | None:
    row = conn.execute("SELECT v FROM meta WHERE k=?", (k,)).fetchone()
    return row[0] if row else None


def _set_meta(conn: sqlite3.Connection, k: str, v: str) -> None:
    conn.execute("INSERT OR REPLACE INTO meta(k, v) VALUES(?, ?)", (k, v))


def _ensure_blob(conn: sqlite3.Connection, blob: str, lang: str, data: bytes) -> bool:
    if conn.execute("SELECT 1 FROM blobs WHERE blob=?", (blob,)).fetchone():
        return False
    err = None
    try:
        syms, refs = extract(lang, data.decode("utf-8", "replace"))
    except Exception as e:  # a file that does not parse still gets a row, so it is not retried every time
        syms, refs, err = [], [], f"{type(e).__name__}: {e}"[:200]
    conn.execute("INSERT INTO blobs(blob, lang, error) VALUES(?, ?, ?)", (blob, lang, err))
    conn.executemany("INSERT INTO symbols VALUES(?, ?, ?, ?, ?, ?, ?, ?)", [(blob, *s) for s in syms])
    conn.executemany("INSERT INTO refs VALUES(?, ?, ?, ?, ?, ?)", [(blob, *r) for r in refs])
    return True


def _list_files(path: Path) -> list[str]:
    r = subprocess.run(["git", "-C", str(path), "ls-files", "-co", "--exclude-standard", "-z"],
                       capture_output=True, check=False, **NO_WINDOW)
    if r.returncode == 0:
        rels = [x for x in r.stdout.decode("utf-8", "replace").split("\0") if x]
    else:
        rels = []
        for d, dirs, files in os.walk(path):
            dirs[:] = [x for x in dirs if x not in SKIP_DIRS and not x.startswith(".")]
            rel_d = Path(d).relative_to(path)
            rels.extend((rel_d / f).as_posix() for f in files)
    out = set()
    for rel in rels:
        rel = rel.replace("\\", "/")
        if rel.startswith("./"):
            rel = rel[2:]
        if _wanted(rel):
            out.add(rel)
    return sorted(out)


def _wanted(rel: str) -> bool:
    parts = rel.split("/")
    return Path(rel).suffix.lower() in LANGS and not any(p in SKIP_DIRS for p in parts[:-1])


def _git_z(path: Path, *args: str) -> list[str] | None:
    r = subprocess.run(["git", "-C", str(path), *args], capture_output=True, check=False, **NO_WINDOW)
    return [x for x in r.stdout.decode("utf-8", "replace").split("\0") if x] if r.returncode == 0 else None


def _git_blobs(path: Path) -> tuple[dict[str, str], set[str]] | None:
    """Tracked files whose working copy matches the index: path -> blob id, read from git without opening the files.
    Returns (clean, dirty) where dirty are tracked paths that must be read from disk; None if not a git checkout."""
    staged = _git_z(path, "ls-files", "-s", "-z")
    dirty = _git_z(path, "diff-files", "--name-only", "--relative", "-z")
    if staged is None or dirty is None:
        return None
    clean: dict[str, str] = {}
    for entry in staged:
        meta, _, rel = entry.partition("\t")
        mode, blob, stage = meta.split(" ")
        if mode in ("100644", "100755") and stage == "0" and _wanted(rel):
            clean[rel] = blob
    dirty_set = {d for d in dirty if d in clean}
    for d in dirty_set:
        clean.pop(d)
    return clean, dirty_set


def _cat_blobs(path: Path, blobs: list[str]) -> dict[str, bytes]:
    """Read many blobs with one `git cat-file --batch`."""
    if not blobs:
        return {}
    r = subprocess.run(["git", "-C", str(path), "cat-file", "--batch"], input="\n".join(blobs).encode() + b"\n",
                       capture_output=True, check=False, **NO_WINDOW)
    out, data, i = {}, r.stdout, 0
    while i < len(data):
        nl = data.index(b"\n", i)
        head = data[i:nl].decode("utf-8", "replace").split(" ")
        i = nl + 1
        if len(head) < 3 or head[1] == "missing":
            continue
        size = int(head[2])
        out[head[0]] = data[i:i + size]
        i += size + 1
    return out


def _index_view(conn: sqlite3.Connection, view: str, path: Path) -> tuple[int, int]:
    old = {p: (b, m, s) for p, b, m, s in conn.execute("SELECT path, blob, mtime_ns, size FROM view_files WHERE view=?", (view,))}
    rows, parsed = [], 0
    files = _list_files(path)
    pre_stat: dict[str, os.stat_result] = {}
    if not old:  # stat before asking git: a file edited after this point shows up dirty or with a newer mtime
        for rel in files:
            try:
                pre_stat[rel] = (path / rel).stat()
            except OSError:
                pass
    git = _git_blobs(path) if not old else None  # first index of a checkout: let git tell us the blob ids
    if git is not None:  # unmodified tracked files take their blob id from git's index, no file is opened
        clean, _ = git
        lang_of = {b: LANGS[Path(r).suffix.lower()] for r, b in clean.items()}
        need = [b for b in lang_of if not conn.execute("SELECT 1 FROM blobs WHERE blob=?", (b,)).fetchone()]
        for i in range(0, len(need), 500):
            for blob, data in _cat_blobs(path, need[i:i + 500]).items():
                if len(data) <= MAX_FILE_BYTES:
                    parsed += _ensure_blob(conn, blob, lang_of[blob], data)
        have = {b for (b,) in conn.execute("SELECT blob FROM blobs")} if clean else set()
        taken = set()
        for rel, blob in clean.items():
            st = pre_stat.get(rel)
            if st is None:
                continue
            if blob in have:  # remember mtime/size so later refreshes stay on the cheap stat path
                rows.append((view, rel, blob, st.st_mtime_ns, st.st_size))
                taken.add(rel)
        files = [f for f in files if f not in taken]
    for rel in files:
        fp = path / rel
        try:
            st = fp.stat()
        except OSError:
            continue  # tracked but deleted in this checkout
        if st.st_size > MAX_FILE_BYTES:
            continue
        prev = old.get(rel)
        if prev and prev[1] == st.st_mtime_ns and prev[2] == st.st_size:
            blob = prev[0]
        else:
            try:
                data = fp.read_bytes()
            except OSError:
                continue
            blob = blob_id(data)
            parsed += _ensure_blob(conn, blob, LANGS[fp.suffix.lower()], data)
        rows.append((view, rel, blob, st.st_mtime_ns, st.st_size))
    conn.execute("DELETE FROM view_files WHERE view=?", (view,))
    conn.executemany("INSERT INTO view_files VALUES(?, ?, ?, ?, ?)", rows)
    conn.execute("INSERT OR REPLACE INTO views(view, path, indexed_at) VALUES(?, ?, ?)", (view, str(path), now_iso()))
    return len(rows), parsed


def all_views(root: Path, core) -> dict[str, Path]:
    views = {"base": root.parent.resolve()}
    for name, a in core._agents(root).items():
        wt = (a or {}).get("worktree")
        if wt and Path(wt).is_dir():
            views[name] = Path(wt).resolve()
    return views


def refresh(root: Path, core, conn: sqlite3.Connection, views: dict[str, Path], *, force: bool = False) -> dict[str, tuple[int, int]]:
    last = _meta(conn, "refreshed_at")
    known = {v for (v,) in conn.execute("SELECT view FROM views")}
    if not force and last and time.time() - float(last) < REFRESH_THROTTLE_SEC and known == set(views):
        return {}
    out = {}
    with _writer(root, core):
        conn.execute("BEGIN IMMEDIATE")
        try:
            if _meta(conn, "extractor") != EXTRACTOR_VERSION:  # parser changed: reparse everything
                for t in ("blobs", "symbols", "refs", "view_files", "views"):
                    conn.execute(f"DELETE FROM {t}")
                _set_meta(conn, "extractor", EXTRACTOR_VERSION)
            for gone in known - set(views):
                conn.execute("DELETE FROM view_files WHERE view=?", (gone,))
                conn.execute("DELETE FROM views WHERE view=?", (gone,))
            for name, path in views.items():
                out[name] = _index_view(conn, name, path)
            conn.execute("DELETE FROM symbols WHERE blob NOT IN (SELECT blob FROM view_files)")
            conn.execute("DELETE FROM refs WHERE blob NOT IN (SELECT blob FROM view_files)")
            conn.execute("DELETE FROM blobs WHERE blob NOT IN (SELECT blob FROM view_files)")
            _set_meta(conn, "refreshed_at", str(time.time()))
            conn.execute("COMMIT")
        except BaseException:
            conn.execute("ROLLBACK")
            raise
    return out


# ── queries ───────────────────────────────────────────────────────────────────

def _view_map(conn: sqlite3.Connection, view: str) -> dict[str, str]:
    return dict(conn.execute("SELECT path, blob FROM view_files WHERE view=?", (view,)))


def _sym_rows(conn: sqlite3.Connection, where: str, args: tuple) -> list[dict]:
    q = ("SELECT vf.path, s.qual, s.name, s.kind, s.line, s.end_line, s.sig, s.body_hash, s.blob "
         "FROM symbols s JOIN view_files vf ON vf.blob = s.blob WHERE " + where)
    keys = ("path", "qual", "name", "kind", "line", "end", "sig", "body_hash", "blob")
    return [dict(zip(keys, r)) for r in conn.execute(q, args)]


def resolve(conn: sqlite3.Connection, view: str, spec: str) -> list[dict]:
    spec = spec.strip().replace("\\", "/")
    files = _view_map(conn, view)
    if spec in files:  # a whole file
        return _sym_rows(conn, "vf.view=? AND vf.path=? AND s.kind NOT IN ('class','interface') ORDER BY s.line", (view, spec))
    if ":" in spec:
        path, qual = spec.rsplit(":", 1)
        if path in files:
            return _sym_rows(conn, "vf.view=? AND vf.path=? AND (s.qual=? OR s.name=?)", (view, path, qual, qual))
    for where in ("s.qual=?", "s.name=?"):
        rows = _sym_rows(conn, f"vf.view=? AND {where} ORDER BY vf.path, s.line", (view, spec))
        if rows:
            return rows
    return _sym_rows(conn, "vf.view=? AND s.qual LIKE ? ORDER BY vf.path, s.line", (view, f"%.{spec}"))


def _def_count(conn: sqlite3.Connection, view: str, name: str) -> int:
    return conn.execute("SELECT COUNT(*) FROM symbols s JOIN view_files vf ON vf.blob=s.blob "
                        "WHERE vf.view=? AND s.name=? AND s.kind NOT IN ('class','interface')", (view, name)).fetchone()[0]


def _ref_matches(sym: dict, path: str, src: str, hint: str, kind: str) -> bool:
    if path == sym["path"] and src == sym["qual"] and kind != "imports":
        return False  # recursion is not a caller
    if sym["kind"] == "method" and kind in ("calls", "instantiates"):
        has_recv = any(sep in hint for sep in (".", "::", "->"))
        cls = sym["qual"].rsplit(".", 1)[0]
        return has_recv or (path == sym["path"] and src.startswith(cls + "."))
    return True


def callers(conn: sqlite3.Connection, view: str, sym: dict, paths: set[str] | None = None) -> list[dict]:
    rows = conn.execute("SELECT vf.path, r.src, r.kind, r.line, r.hint FROM refs r JOIN view_files vf ON vf.blob=r.blob "
                        "WHERE vf.view=? AND r.name=? ORDER BY vf.path, r.line", (view, sym["name"]))
    out = []
    for path, src, kind, line, hint in rows:
        if paths is not None and path not in paths:
            continue
        if _ref_matches(sym, path, src, hint, kind):
            out.append({"path": path, "src": src, "kind": kind, "line": line, "hint": hint})
    return out


def callees(conn: sqlite3.Connection, view: str, sym: dict) -> list[dict]:
    rows = conn.execute("SELECT name, hint, kind, line FROM refs WHERE blob=? AND src=? ORDER BY line", (sym["blob"], sym["qual"]))
    out = []
    for name, hint, kind, line in rows:
        defs = _sym_rows(conn, "vf.view=? AND s.name=? AND s.kind NOT IN ('impl')", (view, name))
        out.append({"name": name, "hint": hint, "kind": kind, "line": line, "defs": defs})
    return out


def _symbols_by_qual(conn: sqlite3.Connection, blob: str | None) -> dict[str, dict]:
    if not blob:
        return {}
    keys = ("qual", "name", "kind", "line", "end", "sig", "body_hash")
    return {r[0]: dict(zip(keys, r)) for r in conn.execute(
        "SELECT qual, name, kind, line, end_line, sig, body_hash FROM symbols WHERE blob=?", (blob,))}


def diff_blobs(conn: sqlite3.Connection, path: str, old: str | None, new: str | None) -> list[dict]:
    a, b = _symbols_by_qual(conn, old), _symbols_by_qual(conn, new)
    out = []
    for qual in sorted(set(a) | set(b)):
        x, y = a.get(qual), b.get(qual)
        if x and not y:
            out.append({**x, "path": path, "change": "removed", "sig_changed": True})
        elif y and not x:
            out.append({**y, "path": path, "change": "added", "sig_changed": False})
        elif x["sig"] != y["sig"]:
            out.append({**y, "path": path, "change": "modified", "sig_changed": True, "old_sig": x["sig"]})
        elif x["body_hash"] != y["body_hash"] and y["kind"] not in CONTAINERS:
            out.append({**y, "path": path, "change": "modified", "sig_changed": False})
    return out


def view_changes(conn: sqlite3.Connection, view: str) -> list[dict]:
    base, mine = _view_map(conn, "base"), _view_map(conn, view)
    out = []
    for path in sorted(set(base) | set(mine)):
        if base.get(path) != mine.get(path):
            out.extend(diff_blobs(conn, path, base.get(path), mine.get(path)))
    return out


def changed_paths(conn: sqlite3.Connection, views: dict[str, Path]) -> dict[str, list[str]]:
    """path -> agents whose worktree has a different version of it than base."""
    base = _view_map(conn, "base")
    out: dict[str, list[str]] = defaultdict(list)
    for v in views:
        if v == "base":
            continue
        for path, blob in _view_map(conn, v).items():
            if base.get(path) != blob:
                out[path].append(v)
        for path in set(base) - set(_view_map(conn, v)):
            out[path].append(v)
    return out


def impact(conn: sqlite3.Connection, view: str, targets: list[dict], depth: int, limit: int = 300) -> list[dict]:
    seen = {(t["path"], t["qual"]) for t in targets}
    queue = deque((t, 0) for t in targets)
    out = []
    while queue and len(out) < limit:
        sym, d = queue.popleft()
        if d >= depth:
            continue
        for c in callers(conn, view, sym):
            key = (c["path"], c["src"])
            if key in seen:
                continue
            seen.add(key)
            out.append({**c, "depth": d + 1, "via": sym["qual"]})
            if c["src"] != "<module>":
                nxt = _sym_rows(conn, "vf.view=? AND vf.path=? AND s.qual=?", (view, c["path"], c["src"]))
                if nxt:
                    queue.append((nxt[0], d + 1))
    return out


def conflicts(conn: sqlite3.Connection, root: Path, core, views: dict[str, Path]) -> list[dict]:
    agents = [v for v in views if v != "base"]
    changes = {v: view_changes(conn, v) for v in agents}
    touched = {v: {p for p, who in changed_paths(conn, {v: views[v]}).items()} for v in agents}
    locks = core._read_json(root / "locks.json", {}) or {}
    lock_only: dict[str, set[str]] = defaultdict(set)
    for path, info in locks.items():
        if info.get("owner") not in agents:
            lock_only[info.get("owner")].add(path)
    out = []
    for a in agents:
        keys_a = {(c["path"], c["qual"]): c for c in changes[a]}
        for b in agents:
            if b == a:
                continue
            if a < b:
                for c in changes[b]:
                    if (c["path"], c["qual"]) in keys_a:
                        out.append({"sev": "높음", "a": a, "b": b, "path": c["path"], "qual": c["qual"],
                                    "why": f"{a}와 {b}가 같은 심볼 {c['path']}:{c['qual']}을(를) 둘 다 고침"})
            for c in changes[a]:
                if c["change"] == "added":
                    continue
                uses = [u for u in callers(conn, b, c, touched[b]) if u["path"] != c["path"]
                        and (u["kind"] != "imports" or c["change"] == "removed")]  # an import only breaks if the name is gone
                for u in uses:
                    sev = "높음" if c["sig_changed"] else "낮음"
                    what = "삭제" if c["change"] == "removed" else ("시그니처 변경" if c["sig_changed"] else "본문 변경")
                    out.append({"sev": sev, "a": a, "b": b, "path": c["path"], "qual": c["qual"],
                                "why": f"{a}가 {c['path']}:{c['qual']}을(를) {what}했는데, {b}가 고친 {u['path']}:{u['line']} ({u['src']})에서 쓰고 있음"})
        for owner, paths in lock_only.items():
            for c in changes[a]:
                if c["change"] == "added" or owner == a:
                    continue
                for u in callers(conn, "base", c, paths):
                    if u["path"] == c["path"] or (u["kind"] == "imports" and c["change"] != "removed"):
                        continue
                    sev = "중간" if c["sig_changed"] else "낮음"
                    out.append({"sev": sev, "a": a, "b": owner, "path": c["path"], "qual": c["qual"],
                                "why": f"{a}가 {c['path']}:{c['qual']}을(를) 바꿨는데, {owner}가 잠근 {u['path']}:{u['line']}에서 쓰고 있음"})
    uniq = {(o["sev"], o["why"]): o for o in out}
    return sorted(uniq.values(), key=lambda o: (SEVERITY_ORDER[o["sev"]], o["path"], o["qual"]))


# ── integrations ──────────────────────────────────────────────────────────────

def view_for(me: str | None, views: dict[str, Path]) -> str:
    return me if me and me in views else "base"


def lock_warnings(root: Path, core, me: str, keys: list[str]) -> list[str]:
    """Called after `wrn lock add`: who else is working on code these files call or are called by."""
    conn = open_db(root)
    try:
        views = all_views(root, core)
        refresh(root, core, conn, views)
        view = view_for(me, views)
        locks = core._read_json(root / "locks.json", {}) or {}
        other_lock = {p: v["owner"] for p, v in locks.items() if v.get("owner") != me}
        other_delta = {p: [a for a in who if a != me] for p, who in changed_paths(conn, views).items()}
        files = _view_map(conn, view)
        lines: list[str] = []
        notify: dict[str, list[str]] = defaultdict(list)

        def flag(related: str, text: str) -> None:
            if related in other_lock:
                msg = f"{text} — {related}은(는) {other_lock[related]}가 잠금 중"
                lines.append(msg)
                notify[other_lock[related]].append(msg)
            for agent in other_delta.get(related, []):
                msg = f"{text} — {related}은(는) {agent}의 worktree에서 수정 중"
                lines.append(msg)
                notify[agent].append(msg)

        for key in keys:
            if key not in files:
                continue
            syms = _sym_rows(conn, "vf.view=? AND vf.path=? AND s.kind NOT IN ('class','interface')", (view, key))
            for s in syms:
                for c in callers(conn, view, s):
                    if c["path"] != key:
                        flag(c["path"], f"{key}:{s['qual']}을(를) {c['path']}:{c['line']} ({c['src']})가 호출")
                for c in callees(conn, view, s):
                    if len(c["defs"]) == 1 and c["defs"][0]["path"] != key:
                        d = c["defs"][0]
                        flag(d["path"], f"{key}:{s['qual']}이(가) {d['path']}:{d['qual']}을(를) 호출")
        lines = list(dict.fromkeys(lines))
        for owner, msgs in notify.items():
            body = (f"[wrn graph] {me}가 {', '.join(keys)}을(를) 잠갔습니다. 당신 작업과 코드로 연결돼 있어요:\n"
                    + "\n".join(f"- {m}" for m in list(dict.fromkeys(msgs))[:10]))
            core._notify(root, me, [owner], body, "message", "graph")
        return lines
    finally:
        conn.close()


def review_impact(root: Path, core, me: str, commit: str) -> str:
    """Markdown section for `wrn review request --commit`: changed symbols and who uses them."""
    views = all_views(root, core)
    repo = views.get(me, root.parent.resolve())

    def git(*args: str) -> subprocess.CompletedProcess:
        return subprocess.run(["git", "-C", str(repo), *args], capture_output=True, check=False, **NO_WINDOW)

    r = git("diff-tree", "--no-commit-id", "-r", "--root", "--name-only", "-z", commit)
    if r.returncode != 0:
        return ""
    paths = [p for p in r.stdout.decode("utf-8", "replace").split("\0") if p and Path(p).suffix.lower() in LANGS]
    if not paths:
        return ""
    conn = open_db(root)
    try:
        refresh(root, core, conn, views)
        pairs = []
        with _writer(root, core):
            conn.execute("BEGIN IMMEDIATE")
            try:
                for p in paths:
                    ids = []
                    for rev in (f"{commit}^:{p}", f"{commit}:{p}"):
                        q = git("rev-parse", "--verify", "--quiet", rev)
                        blob = q.stdout.decode().strip() if q.returncode == 0 else None
                        if blob:
                            data = git("cat-file", "blob", blob).stdout
                            _ensure_blob(conn, blob, LANGS[Path(p).suffix.lower()], data)
                        ids.append(blob)
                    pairs.append((p, *ids))
                conn.execute("COMMIT")
            except BaseException:
                conn.execute("ROLLBACK")
                raise
        changes = [c for p, old, new in pairs for c in diff_blobs(conn, p, old, new)]
        if not changes:
            return ""
        out = ["", "## 영향 범위 (wrn graph)"]
        label = {"added": "추가", "removed": "삭제"}
        for c in changes[:15]:
            what = label.get(c["change"]) or ("시그니처 변경" if c["sig_changed"] else "본문 변경")
            if c["change"] == "added":
                out.append(f"- {c['path']}:{c['qual']} [{what}]")
                continue
            users = [u for u in callers(conn, "base", c) if u["path"] != c["path"]]
            files = sorted({u["path"] for u in users})
            amb = _def_count(conn, "base", c["name"])
            note = f" (이름이 같은 정의 {amb}개: 일부는 다른 심볼일 수 있음)" if amb > 1 else ""
            shown = ", ".join(files[:5]) + (f" 외 {len(files) - 5}개" if len(files) > 5 else "")
            out.append(f"- {c['path']}:{c['qual']} [{what}] → 다른 파일 {len(files)}곳에서 사용{': ' + shown if files else ''}{note}")
        if len(changes) > 15:
            out.append(f"- … 외 {len(changes) - 15}개 심볼")
        return "\n".join(out)
    finally:
        conn.close()


# ── cli ───────────────────────────────────────────────────────────────────────

def _fmt_sym(s: dict) -> str:
    return f"{s['kind']:9s} {s['path']}:{s['line']}  {s['qual']}"


def cmd_graph(root: Path, a, core) -> int:
    act = a.action
    me = getattr(a, "me", None)
    if me:
        me = core._require(root, me, as_actor=False)
        core._touch(root, me)
    conn = open_db(root)
    try:
        views = all_views(root, core)
        if act == "index":
            stats = refresh(root, core, conn, views, force=True)
            for v, (n, parsed) in stats.items():
                print(f"[wrn graph] {v}: {n} files ({parsed} newly parsed)  {views[v]}")
            return 0
        refresh(root, core, conn, views)
        view = getattr(a, "view", None) or view_for(me, views)
        if view not in views:
            raise core.AstError(f"no view {view!r} (views: {', '.join(views)})")

        if act == "stats":
            for v, path in views.items():
                n = conn.execute("SELECT COUNT(*) FROM view_files WHERE view=?", (v,)).fetchone()[0]
                print(f"view {v:12s} {n:6d} files  {path}")
            for t in ("blobs", "symbols", "refs"):
                print(f"{t:8s} {conn.execute(f'SELECT COUNT(*) FROM {t}').fetchone()[0]}")
            errs = conn.execute("SELECT COUNT(*) FROM blobs WHERE error IS NOT NULL").fetchone()[0]
            print(f"parse errors: {errs}")
            return 0

        if act == "search":
            pat = a.pattern.replace("*", "%")
            like = pat if "%" in pat else f"%{pat}%"
            rows = _sym_rows(conn, "vf.view=? AND (s.name LIKE ? OR s.qual LIKE ?) AND s.kind != 'impl' "
                             "ORDER BY (s.name = ?) DESC, length(s.qual), vf.path LIMIT ?", (view, like, like, a.pattern, a.limit))
            for s in rows:
                print(_fmt_sym(s))
            if not rows:
                print(f"[wrn graph] '{a.pattern}' 없음 (view {view})")
            return 0

        if act == "changes":
            target = a.agent or me
            if not target or target not in views or target == "base":
                raise core.AstError("changes needs an agent with a worktree (--agent <name>); agents working in the main checkout have no separate delta")
            rows = view_changes(conn, target)
            label = {"added": "추가", "removed": "삭제"}
            for c in rows:
                what = label.get(c["change"]) or ("시그니처 변경" if c["sig_changed"] else "본문 변경")
                print(f"{what:8s} {c['path']}:{c['line']}  {c['qual']}")
            if not rows:
                print(f"[wrn graph] {target}: base와 다른 심볼 없음")
            return 0

        if act == "conflicts":
            rows = conflicts(conn, root, core, views)
            for o in rows:
                print(f"[{o['sev']}] {o['why']}")
            if not rows:
                agents = [v for v in views if v != "base"]
                print(f"[wrn graph] 충돌 없음 (worktree 있는 에이전트: {', '.join(agents) or '-'})")
            if a.notify and rows:
                sender = me or core.USER
                if sender == core.USER:
                    core._guard_user_action()
                per: dict[str, list[str]] = defaultdict(list)
                for o in rows:
                    per[o["a"]].append(f"[{o['sev']}] {o['why']}")
                    per[o["b"]].append(f"[{o['sev']}] {o['why']}")
                for agent, msgs in per.items():
                    if agent and agent != sender and (root / "agents" / f"{agent}.json").exists():
                        core._notify(root, sender, [agent], "[wrn graph 충돌]\n" + "\n".join(msgs[:15]), "message", "graph")
            return 0

        targets = resolve(conn, view, a.target)
        if not targets:
            raise core.AstError(f"'{a.target}' 심볼을 찾지 못했어요 (view {view}). `wrn graph search {a.target}`로 찾아보세요")

        if act == "source":
            base_path = views[view]
            for s in targets[:3]:
                lines = (base_path / s["path"]).read_text(encoding="utf-8", errors="replace").splitlines()
                end = min(s["end"], s["line"] + a.max_lines - 1)
                print(f"── {s['path']}:{s['line']}-{s['end']}  {s['kind']} {s['qual']}")
                for i in range(s["line"] - 1, min(end, len(lines))):
                    print(f"{i + 1:5d}  {lines[i]}")
                if end < s["end"]:
                    print(f"      … {s['end'] - end} more lines (--max-lines)")
            if len(targets) > 3:
                print(f"[wrn graph] 같은 이름 {len(targets)}개 중 3개만 표시. path:qual로 좁히세요")
            return 0

        if act == "callers":
            for s in targets:
                rows = callers(conn, view, s)
                amb = _def_count(conn, view, s["name"])
                note = f"  (같은 이름의 정의 {amb}개: 이름 기준으로 찾아서 다른 심볼의 호출이 섞일 수 있음)" if amb > 1 else ""
                print(f"── {_fmt_sym(s)}  ← {len(rows)}곳{note}")
                for c in rows:
                    print(f"   {c['kind']:12s} {c['path']}:{c['line']}  {c['src']}")
            return 0

        if act == "callees":
            for s in targets:
                rows = callees(conn, view, s)
                print(f"── {_fmt_sym(s)}  → {len(rows)}개")
                for c in rows:
                    if c["defs"]:
                        where = ", ".join(f"{d['path']}:{d['line']}" for d in c["defs"][:3])
                        more = f" 외 {len(c['defs']) - 3}" if len(c["defs"]) > 3 else ""
                    else:
                        where, more = "(저장소 밖)", ""
                    print(f"   {c['kind']:12s} L{c['line']:<5d} {c['hint']} → {where}{more}")
            return 0

        if act == "impact":
            rows = impact(conn, view, targets, a.depth)
            locks = core._read_json(root / "locks.json", {}) or {}
            delta = changed_paths(conn, views)
            print(f"── impact of {', '.join(s['path'] + ':' + s['qual'] for s in targets[:5])}  (view {view}, depth {a.depth})")
            by_file: dict[str, list[dict]] = defaultdict(list)
            for r in rows:
                by_file[r["path"]].append(r)
            for path in sorted(by_file, key=lambda p: (min(r["depth"] for r in by_file[p]), p)):
                tags = []
                if path in locks:
                    tags.append(f"잠금: {locks[path]['owner']}")
                if delta.get(path):
                    tags.append(f"수정 중: {', '.join(delta[path])}")
                print(f"  {path}" + (f"  [{' · '.join(tags)}]" if tags else ""))
                for r in sorted(by_file[path], key=lambda r: (r["depth"], r["line"])):
                    print(f"     d{r['depth']} {r['kind']:12s} L{r['line']:<5d} {r['src']}  (→ {r['via']})")
            names = {s["name"] for s in targets}
            amb = [n for n in names if _def_count(conn, view, n) > 1]
            print(f"files {len(by_file)} · references {len(rows)}"
                  + (f" · 주의: {', '.join(amb)}은(는) 같은 이름의 정의가 여러 개라 일부는 다른 심볼일 수 있음" if amb else ""))
            return 0
        raise core.AstError(f"unknown graph action {act}")
    finally:
        conn.close()
