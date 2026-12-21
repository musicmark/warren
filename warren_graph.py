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
import stat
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
SCHEMA_VERSION = 1
MAX_FILE_BYTES = 1_000_000
REFRESH_THROTTLE_SEC = 2.0
BUSY_TIMEOUT_SEC = 30.0
RACY_NS = 2_000_000_000  # a file modified this recently may change again within the same mtime tick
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
TRACKED_SKIP_DIRS = {".git", ".warren", ".ast", "node_modules", "vendor"}
GRAPH_IGNORE = ("graph.db", "graph.db-wal", "graph.db-shm", "graph.lock")
CONTAINERS = ("class", "interface", "impl")
SEVERITY_ORDER = {"high": 0, "medium": 1, "low": 2}

# User-facing text, per tunnel language (see warren.py `t()` / `add_messages()`); keys are prefixed "graph.".
MESSAGES = {
    "en": {
        "graph.indexed": "[wrn graph] {view}: {files} files ({parsed} newly parsed)  {path}",
        "graph.indexed_total": "[wrn graph] done in {sec}s",
        "graph.indexed_errors": " · {n} files did not parse (`wrn graph stats` lists them)",
        "graph.err.no_view": "no view {view!r} (views: {views})",
        "graph.err.changes_needs_agent": "changes needs an agent with a worktree (--agent <name>); agents working in the main checkout have no separate delta",
        "graph.err.not_found": "symbol '{target}' not found (view {view}). Try `wrn graph search {target}`",
        "graph.stats.errors": "parse errors: {n}",
        "graph.stats.db": "graph.db: {mb} MB",
        "graph.search.none": "[wrn graph] no symbol matches '{pattern}' (view {view})",
        "graph.change.added": "added", "graph.change.removed": "removed", "graph.change.moved": "moved",
        "graph.change.sig": "signature", "graph.change.body": "body",
        "graph.changes.none": "[wrn graph] {agent}: no symbol differs from base",
        "graph.what.added": "added", "graph.what.removed": "removed", "graph.what.moved": "moved",
        "graph.what.sig": "changed the signature of", "graph.what.body": "changed the body of",
        "graph.sev.high": "high", "graph.sev.medium": "medium", "graph.sev.low": "low",
        "graph.conflict.same": "{a} and {b} both changed {path}:{qual}",
        "graph.conflict.uses": "{a} {what} {path}:{qual}, which {b} uses in {upath}:{line} ({src}), a file {b} is editing",
        "graph.conflict.locked": "{a} {what} {path}:{qual}, which is used in {upath}:{line}, locked by {b}",
        "graph.conflicts.none": "[wrn graph] no conflicts (agents with a worktree: {agents})",
        "graph.conflicts.notify": "[wrn graph conflict]",
        "graph.source.more_lines": "… {n} more lines (--max-lines)",
        "graph.source.more_defs": "[wrn graph] showing 3 of {n} symbols with that name; narrow it down with path:qual",
        "graph.callers.count": "{n} references",
        "graph.callers.ambiguous": "  ({n} definitions share this name: references are matched by name, so some may belong to another one)",
        "graph.callees.outside": "(outside the repo)",
        "graph.more": " +{n} more",
        "graph.impact.head": "── impact of {targets}  (view {view}, depth {depth})",
        "graph.impact.locked": "locked: {owner}",
        "graph.impact.editing": "being edited: {agents}",
        "graph.impact.foot": "files {files} · references {refs}",
        "graph.impact.ambiguous": " · note: {names} has several definitions with the same name, some results may belong to another one",
        "graph.lock.called_by": "{file}:{qual} is called from {path}:{line} ({src})",
        "graph.lock.calls": "{file}:{qual} calls {path}:{target}",
        "graph.lock.locked_by": "{text} — {path} is locked by {owner}",
        "graph.lock.edited_by": "{text} — {path} is being edited in {agent}'s worktree",
        "graph.lock.notify": "[wrn graph] {me} locked {keys}. That code is linked to your work:",
        "graph.review.head": "## Impact (wrn graph)",
        "graph.review.used": "used in {n} other files",
        "graph.review.ambiguous": " ({n} definitions share this name: some uses may be of another one)",
        "graph.review.more_symbols": "- … and {n} more symbols",
    },
    "ko": {
        "graph.indexed": "[wrn graph] {view}: {files} files (새로 파싱 {parsed}개)  {path}",
        "graph.indexed_total": "[wrn graph] {sec}초 걸림",
        "graph.indexed_errors": " · 파싱 못 한 파일 {n}개 (`wrn graph stats`에 목록)",
        "graph.err.no_view": "view {view!r} 없음 (views: {views})",
        "graph.err.changes_needs_agent": "changes는 worktree가 있는 에이전트가 필요해요 (--agent <이름>). 메인 체크아웃에서 일하는 에이전트는 따로 볼 변경분이 없어요",
        "graph.err.not_found": "'{target}' 심볼을 찾지 못했어요 (view {view}). `wrn graph search {target}`로 찾아보세요",
        "graph.stats.errors": "파싱 오류: {n}",
        "graph.stats.db": "graph.db: {mb} MB",
        "graph.search.none": "[wrn graph] '{pattern}' 없음 (view {view})",
        "graph.change.added": "추가", "graph.change.removed": "삭제", "graph.change.moved": "이동",
        "graph.change.sig": "시그니처 변경", "graph.change.body": "본문 변경",
        "graph.changes.none": "[wrn graph] {agent}: base와 다른 심볼 없음",
        "graph.what.added": "추가", "graph.what.removed": "삭제", "graph.what.moved": "이동",
        "graph.what.sig": "시그니처 변경", "graph.what.body": "본문 변경",
        "graph.sev.high": "높음", "graph.sev.medium": "중간", "graph.sev.low": "낮음",
        "graph.conflict.same": "{a}와 {b}가 같은 심볼 {path}:{qual}을(를) 둘 다 고침",
        "graph.conflict.uses": "{a}가 {path}:{qual}을(를) {what}했는데, {b}가 고친 {upath}:{line} ({src})에서 쓰고 있음",
        "graph.conflict.locked": "{a}가 {path}:{qual}을(를) {what}했는데, {b}가 잠근 {upath}:{line}에서 쓰고 있음",
        "graph.conflicts.none": "[wrn graph] 충돌 없음 (worktree 있는 에이전트: {agents})",
        "graph.conflicts.notify": "[wrn graph 충돌]",
        "graph.source.more_lines": "… {n}줄 더 있음 (--max-lines)",
        "graph.source.more_defs": "[wrn graph] 같은 이름 {n}개 중 3개만 표시. path:qual로 좁히세요",
        "graph.callers.count": "{n}곳",
        "graph.callers.ambiguous": "  (같은 이름의 정의 {n}개: 이름 기준으로 찾아서 다른 심볼의 호출이 섞일 수 있음)",
        "graph.callees.outside": "(저장소 밖)",
        "graph.more": " 외 {n}개",
        "graph.impact.head": "── {targets}의 영향 범위  (view {view}, 깊이 {depth})",
        "graph.impact.locked": "잠금: {owner}",
        "graph.impact.editing": "수정 중: {agents}",
        "graph.impact.foot": "파일 {files} · 참조 {refs}",
        "graph.impact.ambiguous": " · 주의: {names}은(는) 같은 이름의 정의가 여러 개라 일부는 다른 심볼일 수 있음",
        "graph.lock.called_by": "{file}:{qual}을(를) {path}:{line} ({src})가 호출",
        "graph.lock.calls": "{file}:{qual}이(가) {path}:{target}을(를) 호출",
        "graph.lock.locked_by": "{text} — {path}은(는) {owner}가 잠금 중",
        "graph.lock.edited_by": "{text} — {path}은(는) {agent}의 worktree에서 수정 중",
        "graph.lock.notify": "[wrn graph] {me}가 {keys}을(를) 잠갔습니다. 당신 작업과 코드로 연결돼 있어요:",
        "graph.review.head": "## 영향 범위 (wrn graph)",
        "graph.review.used": "다른 파일 {n}곳에서 사용",
        "graph.review.ambiguous": " (이름이 같은 정의 {n}개: 일부는 다른 심볼일 수 있음)",
        "graph.review.more_symbols": "- … 외 {n}개 심볼",
    },
}
_lang = "en"
_core = None


def _use_lang(root: Path, core) -> None:
    """Pick the output language once per command. Uses warren.py's i18n (`add_messages` / `t`) when it has it;
    otherwise the same rule on its own: $WARREN_LANG / $AST_LANG, then .warren/config.json "lang", then Korean
    if the tunnel's PROTOCOL.md is Korean, else English."""
    global _lang, _core
    if hasattr(core, "add_messages") and hasattr(core, "t"):
        core.add_messages(MESSAGES)
        _core = core
        return
    _core = None
    lang = os.environ.get("WARREN_LANG") or os.environ.get("AST_LANG")
    if not lang:
        try:
            lang = (core._read_json(root / "config.json", {}) or {}).get("lang")
        except Exception:
            lang = None
    if not lang:
        try:
            lang = "ko" if re.search(r"[\uac00-\ud7a3]", (root / "PROTOCOL.md").read_text(encoding="utf-8")) else "en"
        except OSError:
            lang = "en"
    _lang = lang if lang in MESSAGES else "en"


def _t(key: str, **fmt) -> str:
    if _core is not None:
        return _core.t(key, **fmt)
    text = MESSAGES.get(_lang, {}).get(key) or MESSAGES["en"].get(key, key)
    return text.format(**fmt) if fmt else text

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
    r"(?<![\w$])(?P<new>new\s+)?(?P<recv>(?:[A-Za-z_$][\w$]*\s*(?:\.|::|\?\.|->)\s*)*)(?P<name>[A-Za-z_$][\w$]*)\s*(?:::<[^>]*>|<[\w$.,\s\[\]]*>)?\s*\(")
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
    """Open (and create or migrate) <tunnel>/graph.db. The graph is a cache: a file that is not a usable
    SQLite database is moved aside to graph.db.corrupt and rebuilt instead of failing every command."""
    _ensure_gitignore(root)
    db = root / "graph.db"
    try:
        return _connect(db)
    except sqlite3.OperationalError:
        raise  # locked, read-only, disk full: not a reason to throw the cache away
    except sqlite3.DatabaseError:
        for suffix in ("", "-wal", "-shm"):
            p = Path(str(db) + suffix)
            if p.exists():
                os.replace(p, Path(str(p) + ".corrupt"))
        return _connect(db)


def _connect(db: Path) -> sqlite3.Connection:
    conn = sqlite3.connect(str(db), timeout=BUSY_TIMEOUT_SEC, isolation_level=None)
    try:
        conn.execute(f"PRAGMA busy_timeout={int(BUSY_TIMEOUT_SEC * 1000)}")
        conn.execute("PRAGMA journal_mode=WAL")  # readers never wait for the writer; harmless if the FS refuses WAL
        conn.execute("PRAGMA synchronous=NORMAL")
        if conn.execute("PRAGMA user_version").fetchone()[0] != SCHEMA_VERSION:
            conn.execute("BEGIN IMMEDIATE")
            try:
                if conn.execute("PRAGMA user_version").fetchone()[0] != SCHEMA_VERSION:  # another process may have won
                    for stmt in SCHEMA.split(";"):
                        if stmt.strip():
                            conn.execute(stmt)
                    conn.execute(f"PRAGMA user_version={SCHEMA_VERSION}")
                conn.execute("COMMIT")
            except BaseException:
                conn.execute("ROLLBACK")
                raise
    except BaseException:
        conn.close()
        raise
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


def _decode(data: bytes) -> str:
    if data[:2] in (b"\xff\xfe", b"\xfe\xff"):  # UTF-16 with BOM (common for C# / C++ files saved by Visual Studio)
        return data.decode("utf-16", "replace")
    return data.decode("utf-8-sig", "replace")


def _ensure_blob(conn: sqlite3.Connection, blob: str, lang: str, data: bytes) -> bool:
    if conn.execute("SELECT 1 FROM blobs WHERE blob=?", (blob,)).fetchone():
        return False
    err = None
    try:
        syms, refs = extract(lang, _decode(data))
    except Exception as e:  # a file that does not parse still gets a row, so it is not retried every time
        syms, refs, err = [], [], f"{type(e).__name__}: {e}"[:200]
    conn.execute("INSERT INTO blobs(blob, lang, error) VALUES(?, ?, ?)", (blob, lang, err))
    conn.executemany("INSERT INTO symbols VALUES(?, ?, ?, ?, ?, ?, ?, ?)", [(blob, *s) for s in syms])
    conn.executemany("INSERT INTO refs VALUES(?, ?, ?, ?, ?, ?)", [(blob, *r) for r in refs])
    return True


def _list_files(path: Path) -> tuple[list[str], bool]:
    """Source files of a checkout, relative posix paths, and whether git listed them.
    git decides what belongs to the project (tracked + untracked-but-not-ignored); without git, a directory
    walk skips the usual dependency/build/cache directories."""
    r = subprocess.run(["git", "-C", str(path), "ls-files", "-co", "--exclude-standard", "-z"],
                       capture_output=True, check=False, **NO_WINDOW)
    is_git = r.returncode == 0
    if is_git:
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
        if _wanted(rel, tracked=is_git):
            out.add(rel)
    return sorted(out), is_git


def _wanted(rel: str, tracked: bool = False) -> bool:
    """Files git lists are the project's own (a tracked `src/bin/` or `build/` is source), so only the tunnel,
    dependency and vendored directories are skipped for them; a plain directory walk skips SKIP_DIRS too."""
    skip = TRACKED_SKIP_DIRS if tracked else SKIP_DIRS
    return Path(rel).suffix.lower() in LANGS and not any(p in skip for p in rel.split("/")[:-1])


def _stat_files(path: Path, rels: list[str]) -> dict[str, tuple[int, int]]:
    """rel -> (mtime_ns, size) for regular files, one directory listing per directory: on Windows os.scandir
    returns the stat data with the listing, which is several times faster than one stat() per file."""
    by_dir: dict[str, set[str]] = defaultdict(set)
    for rel in rels:
        d, _, f = rel.rpartition("/")
        by_dir[d].add(f)
    out: dict[str, tuple[int, int]] = {}
    for d, names in by_dir.items():
        try:
            with os.scandir(os.path.join(str(path), d) if d else str(path)) as it:
                for e in it:
                    if e.name not in names:
                        continue
                    try:
                        st = e.stat()  # follows symlinks, like reading the file would
                    except OSError:
                        continue
                    if stat.S_ISREG(st.st_mode):
                        out[f"{d}/{e.name}" if d else e.name] = (st.st_mtime_ns, st.st_size)
        except OSError:
            continue  # directory vanished
    return out


def _git_z(path: Path, *args: str) -> list[str] | None:
    r = subprocess.run(["git", "-C", str(path), *args], capture_output=True, check=False, **NO_WINDOW)
    return [x for x in r.stdout.decode("utf-8", "replace").split("\0") if x] if r.returncode == 0 else None


def _git_blobs(path: Path) -> dict[str, str] | None:
    """Tracked files whose working copy matches the index: path -> blob id, read from git without opening the
    files. None if this is not a git checkout."""
    staged = _git_z(path, "ls-files", "-s", "-z")
    dirty = _git_z(path, "diff-files", "--name-only", "--relative", "-z")
    if staged is None or dirty is None:
        return None
    clean: dict[str, str] = {}
    for entry in staged:
        meta, _, rel = entry.partition("\t")
        mode, blob, stage = meta.split(" ")
        if mode in ("100644", "100755") and stage == "0" and _wanted(rel, tracked=True):
            clean[rel] = blob
    for d in dirty:
        clean.pop(d, None)
    return clean


def _git_hash(path: Path, rels: list[str]) -> dict[str, str] | None:
    """Blob ids as git computes them for these working files, i.e. after git's clean filters (core.autocrlf,
    .gitattributes eol). Hashing the raw bytes instead would give a CRLF checkout of an LF blob a different id, so
    a file that was only touched would look changed against base forever."""
    rels = [r for r in rels if "\n" not in r]
    if not rels:
        return {}
    r = subprocess.run(["git", "-C", str(path), "hash-object", "--stdin-paths"], input=("\n".join(rels) + "\n").encode("utf-8"),
                       capture_output=True, check=False, **NO_WINDOW)
    ids = r.stdout.decode("ascii", "replace").split()
    if r.returncode != 0 or len(ids) != len(rels):
        return None
    return dict(zip(rels, ids))


def _cat_blobs(path: Path, blobs: list[str]) -> dict[str, bytes]:
    """Read many blobs with one `git cat-file --batch`."""
    if not blobs:
        return {}
    r = subprocess.run(["git", "-C", str(path), "cat-file", "--batch"], input="\n".join(blobs).encode() + b"\n",
                       capture_output=True, check=False, **NO_WINDOW)
    out, data, i = {}, r.stdout, 0
    while i < len(data):
        nl = data.find(b"\n", i)
        if nl < 0:
            break
        head = data[i:nl].decode("utf-8", "replace").split(" ")
        i = nl + 1
        if len(head) < 3 or head[1] == "missing":
            continue
        size = int(head[2])
        out[head[0]] = data[i:i + size]
        i += size + 1
    return out


def _index_view(conn: sqlite3.Connection, view: str, path: Path) -> tuple[int, int, set[str]]:
    """Bring one view up to date with its checkout. Returns (files, newly parsed blobs, blobs it stopped using).
    Unchanged files cost one stat (mtime_ns + size); only files that moved are read and hashed, and only rows
    that differ are written, so a refresh with nothing to do writes nothing."""
    old = {p: (b, m, s) for p, b, m, s in conn.execute("SELECT path, blob, mtime_ns, size FROM view_files WHERE view=?", (view,))}
    rels, is_git = _list_files(path)
    stats = _stat_files(path, rels)  # before asking git or reading: an edit after this point shows up next time
    racy_ns = time.time_ns() - RACY_NS
    parsed = 0
    new: dict[str, tuple[str, int, int]] = {}

    def keep(rel: str, blob: str) -> None:
        m, s = stats[rel]
        new[rel] = (blob, m if m < racy_ns else -1, s)  # -1: mtime too fresh to trust, re-hash next time

    if is_git and not old:  # first index of a checkout: unmodified tracked files take their blob id from git's index
        clean = {r: b for r, b in (_git_blobs(path) or {}).items() if r in stats and stats[r][1] <= MAX_FILE_BYTES}
        lang_of = {b: LANGS[Path(r).suffix.lower()] for r, b in clean.items()}
        need = [b for b in lang_of if not conn.execute("SELECT 1 FROM blobs WHERE blob=?", (b,)).fetchone()]
        for i in range(0, len(need), 500):
            for blob, data in _cat_blobs(path, need[i:i + 500]).items():
                parsed += _ensure_blob(conn, blob, lang_of[blob], data)
        for rel, blob in clean.items():
            if conn.execute("SELECT 1 FROM blobs WHERE blob=?", (blob,)).fetchone():
                keep(rel, blob)
    todo: dict[str, bytes] = {}
    for rel, (m, s) in stats.items():
        if rel in new or s > MAX_FILE_BYTES:
            continue
        prev = old.get(rel)
        if prev and prev[1] == m and prev[2] == s:
            new[rel] = prev
            continue
        try:
            todo[rel] = (path / rel).read_bytes()
        except OSError:
            continue
    ids = _git_hash(path, list(todo)) if is_git and todo else None
    for rel, data in todo.items():
        blob = (ids or {}).get(rel) or blob_id(data)
        parsed += _ensure_blob(conn, blob, LANGS[Path(rel).suffix.lower()], data)
        keep(rel, blob)

    gone = [r for r in old if r not in new]
    changed = [(view, r, *v) for r, v in new.items() if old.get(r) != v]
    if gone:
        conn.executemany("DELETE FROM view_files WHERE view=? AND path=?", [(view, r) for r in gone])
    if changed:
        conn.executemany("INSERT OR REPLACE INTO view_files VALUES(?, ?, ?, ?, ?)", changed)
    if gone or changed or not old:
        conn.execute("INSERT OR REPLACE INTO views(view, path, indexed_at) VALUES(?, ?, ?)", (view, str(path), now_iso()))
    dropped = {old[r][0] for r in gone} | {old[r][0] for _, r, b, *_ in changed if r in old and old[r][0] != b}
    return len(new), parsed, dropped


def _gc(conn: sqlite3.Connection, blobs: set[str] | None) -> None:
    """Forget parse results no view uses any more: only the given candidates, or everything when None."""
    if blobs is None:
        for t in ("symbols", "refs", "blobs"):
            conn.execute(f"DELETE FROM {t} WHERE blob NOT IN (SELECT blob FROM view_files)")
        return
    unused = [(b,) for b in blobs if not conn.execute("SELECT 1 FROM view_files WHERE blob=? LIMIT 1", (b,)).fetchone()]
    for t in ("symbols", "refs", "blobs"):
        conn.executemany(f"DELETE FROM {t} WHERE blob=?", unused)


def all_views(root: Path, core) -> dict[str, Path]:
    views = {"base": root.parent.resolve()}
    for name, a in core._agents(root).items():
        wt = (a or {}).get("worktree")
        if wt and Path(wt).is_dir():
            views[name] = Path(wt).resolve()
    return views


def refresh(root: Path, core, conn: sqlite3.Connection, views: dict[str, Path], *, force: bool = False) -> dict[str, tuple[int, int]]:
    """Re-index every view whose files moved. Throttled to once per REFRESH_THROTTLE_SEC across all agents
    unless force; one writer at a time (graph.lock), readers keep reading the previous state meanwhile (WAL)."""
    last = _meta(conn, "refreshed_at")
    known = {v for (v,) in conn.execute("SELECT view FROM views")}
    if not force and last and time.time() - float(last) < REFRESH_THROTTLE_SEC and known == set(views):
        return {}
    out = {}
    with _writer(root, core):
        conn.execute("BEGIN IMMEDIATE")
        try:
            full_gc = force
            if _meta(conn, "extractor") != EXTRACTOR_VERSION:  # parser changed: reparse everything
                for t in ("blobs", "symbols", "refs", "view_files", "views"):
                    conn.execute(f"DELETE FROM {t}")
                _set_meta(conn, "extractor", EXTRACTOR_VERSION)
            known = {v for (v,) in conn.execute("SELECT view FROM views")}
            dropped: set[str] = set()
            for gone in known - set(views):  # agent left or its worktree was removed
                dropped |= {b for (b,) in conn.execute("SELECT blob FROM view_files WHERE view=?", (gone,))}
                conn.execute("DELETE FROM view_files WHERE view=?", (gone,))
                conn.execute("DELETE FROM views WHERE view=?", (gone,))
            for name, path in views.items():
                n, parsed, d = _index_view(conn, name, path)
                out[name] = (n, parsed)
                dropped |= d
            _gc(conn, None if full_gc else dropped)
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
    return _sym_rows(conn, "vf.view=? AND s.qual LIKE ? ESCAPE '\\' ORDER BY vf.path, s.line", (view, "%." + _like(spec)[1:-1]))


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


def pair_moves(changes: list[dict]) -> list[dict]:
    """A symbol removed from one file and added, unchanged, to another (a renamed file, or code moved between
    modules) is one 'moved' change, not a delete plus an add: callers keep working, only importers must follow."""
    added: dict[tuple, list[dict]] = defaultdict(list)
    for c in changes:
        if c["change"] == "added":
            added[(c["qual"], c["kind"], c["sig"], c["body_hash"])].append(c)
    out, used = [], set()
    for c in changes:
        if c["change"] != "removed":
            continue
        cands = [x for x in added.get((c["qual"], c["kind"], c["sig"], c["body_hash"]), []) if id(x) not in used and x["path"] != c["path"]]
        if cands:
            used.add(id(cands[0]))
            out.append({**cands[0], "change": "moved", "sig_changed": False, "from_path": c["path"]})
            used.add(id(c))
    return [c for c in changes if id(c) not in used] + out


def view_changes(conn: sqlite3.Connection, view: str) -> list[dict]:
    base, mine = _view_map(conn, "base"), _view_map(conn, view)
    out = []
    for path in sorted(set(base) | set(mine)):
        if base.get(path) != mine.get(path):
            out.extend(diff_blobs(conn, path, base.get(path), mine.get(path)))
    return sorted(pair_moves(out), key=lambda c: (c["path"], c["line"]))


def changed_paths(conn: sqlite3.Connection, views: dict[str, Path]) -> dict[str, list[str]]:
    """path -> agents whose worktree has a different version of it than base (or deleted it)."""
    base = _view_map(conn, "base")
    out: dict[str, list[str]] = defaultdict(list)
    for v in views:
        if v == "base":
            continue
        mine = _view_map(conn, v)
        for path, blob in mine.items():
            if base.get(path) != blob:
                out[path].append(v)
        for path in set(base) - set(mine):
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


def _what(c: dict) -> str:
    if c["change"] in ("removed", "moved", "added"):
        return _t(f"graph.what.{c['change']}")
    return _t("graph.what.sig" if c["sig_changed"] else "graph.what.body")


def conflicts(conn: sqlite3.Connection, root: Path, core, views: dict[str, Path]) -> list[dict]:
    """Pairs of agents whose work collides: both changed the same symbol, or one changed (or removed, or moved)
    a symbol that code the other is editing or has locked depends on. 'sev' is high / medium / low."""
    agents = [v for v in views if v != "base"]
    changes = {v: view_changes(conn, v) for v in agents}
    touched = {v: set(changed_paths(conn, {v: views[v]})) for v in agents}
    locks = core._read_json(root / "locks.json", {}) or {}
    lock_only: dict[str, set[str]] = defaultdict(set)  # locks held by agents that work in the main checkout
    for path, info in locks.items():
        owner = (info or {}).get("owner")
        if owner and owner not in agents:
            lock_only[owner].add(path)

    def users(view: str, c: dict, paths: set[str]) -> list[dict]:
        out = []
        for u in callers(conn, view, c, paths):
            if u["path"] in (c["path"], c.get("from_path")):
                continue
            if c["change"] == "moved" and u["kind"] != "imports":
                continue  # calls by name still resolve; only imports of the old location break
            if u["kind"] == "imports" and c["change"] not in ("removed", "moved"):
                continue  # an import only breaks if the name is gone
            out.append(u)
        return out

    out = []
    for a in agents:
        keys_a = {(c["path"], c["qual"]) for c in changes[a]}
        for b in agents:
            if b == a:
                continue
            if a < b:
                for c in changes[b]:
                    if (c["path"], c["qual"]) in keys_a:
                        out.append({"sev": "high", "a": a, "b": b, "path": c["path"], "qual": c["qual"],
                                    "why": _t("graph.conflict.same", a=a, b=b, path=c["path"], qual=c["qual"])})
            for c in changes[a]:
                if c["change"] == "added":
                    continue
                for u in users(b, c, touched[b]):
                    sev = "high" if c["sig_changed"] or c["change"] == "moved" else "low"
                    out.append({"sev": sev, "a": a, "b": b, "path": c["path"], "qual": c["qual"],
                                "why": _t("graph.conflict.uses", a=a, b=b, what=_what(c), path=c["path"], qual=c["qual"],
                                          upath=u["path"], line=u["line"], src=u["src"])})
        for owner, paths in lock_only.items():
            for c in changes[a]:
                if c["change"] == "added" or owner == a:
                    continue
                for u in users("base", c, paths):
                    sev = "medium" if c["sig_changed"] or c["change"] == "moved" else "low"
                    out.append({"sev": sev, "a": a, "b": owner, "path": c["path"], "qual": c["qual"],
                                "why": _t("graph.conflict.locked", a=a, b=owner, what=_what(c), path=c["path"], qual=c["qual"],
                                          upath=u["path"], line=u["line"])})
    uniq = {(o["sev"], o["why"]): o for o in out}
    return sorted(uniq.values(), key=lambda o: (SEVERITY_ORDER[o["sev"]], o["path"], o["qual"]))


# ── integrations ──────────────────────────────────────────────────────────────

def view_for(me: str | None, views: dict[str, Path]) -> str:
    return me if me and me in views else "base"


def lock_warnings(root: Path, core, me: str, keys: list[str]) -> list[str]:
    """Called after `wrn lock add`: who else is working on code these files call or are called by."""
    _use_lang(root, core)
    conn = open_db(root)
    try:
        views = all_views(root, core)
        refresh(root, core, conn, views)
        view = view_for(me, views)
        locks = core._read_json(root / "locks.json", {}) or {}
        other_lock = {p: v["owner"] for p, v in locks.items() if (v or {}).get("owner") not in (None, me)}
        other_delta = {p: [a for a in who if a != me] for p, who in changed_paths(conn, views).items()}
        files = _view_map(conn, view)
        lines: list[str] = []
        notify: dict[str, list[str]] = defaultdict(list)

        def flag(related: str, text: str) -> None:
            if related in other_lock:
                msg = _t("graph.lock.locked_by", text=text, path=related, owner=other_lock[related])
                lines.append(msg)
                notify[other_lock[related]].append(msg)
            for agent in other_delta.get(related, []):
                msg = _t("graph.lock.edited_by", text=text, path=related, agent=agent)
                lines.append(msg)
                notify[agent].append(msg)

        for key in keys:
            if key not in files:
                continue
            syms = _sym_rows(conn, "vf.view=? AND vf.path=? AND s.kind NOT IN ('class','interface')", (view, key))
            for s in syms:
                for c in callers(conn, view, s):
                    if c["path"] != key:
                        flag(c["path"], _t("graph.lock.called_by", file=key, qual=s["qual"], path=c["path"], line=c["line"], src=c["src"]))
                for c in callees(conn, view, s):
                    if len(c["defs"]) == 1 and c["defs"][0]["path"] != key:
                        d = c["defs"][0]
                        flag(d["path"], _t("graph.lock.calls", file=key, qual=s["qual"], path=d["path"], target=d["qual"]))
        lines = list(dict.fromkeys(lines))
        for owner, msgs in notify.items():
            body = (_t("graph.lock.notify", me=me, keys=", ".join(keys)) + "\n"
                    + "\n".join(f"- {m}" for m in list(dict.fromkeys(msgs))[:10]))
            core._notify(root, me, [owner], body, "message", "graph")
        return lines
    finally:
        conn.close()


def _commit_blobs(repo: Path, commit: str) -> list[tuple[str, str | None, str | None]] | None:
    """(path, blob before, blob after) for the source files a commit changed, from one `git diff-tree --raw`."""
    if not commit or commit.startswith("-"):  # never let a commit argument become a git option
        return None
    r = subprocess.run(["git", "-C", str(repo), "diff-tree", "--no-commit-id", "-r", "--root", "--raw", "-z", commit, "--"],
                       capture_output=True, check=False, **NO_WINDOW)
    if r.returncode != 0:
        return None
    parts = r.stdout.decode("utf-8", "replace").split("\0")
    out, i = [], 0
    while i + 1 < len(parts):
        head, path = parts[i], parts[i + 1]
        i += 2
        f = head.lstrip(":").split(" ")
        if len(f) < 5 or Path(path).suffix.lower() not in LANGS:
            continue
        old, new = (None if set(x) == {"0"} else x for x in (f[2], f[3]))
        out.append((path, old, new))
    return out


def review_impact(root: Path, core, me: str, commit: str) -> str:
    """Markdown section for `wrn review request --commit`: changed symbols and who uses them."""
    _use_lang(root, core)
    views = all_views(root, core)
    repo = views.get(me, root.parent.resolve())
    triples = _commit_blobs(repo, commit)
    if not triples:
        return ""
    conn = open_db(root)
    try:
        refresh(root, core, conn, views)
        with _writer(root, core):
            conn.execute("BEGIN IMMEDIATE")
            try:
                want = {b: LANGS[Path(p).suffix.lower()] for p, *bs in triples for b in bs if b}
                missing = [b for b in want if not conn.execute("SELECT 1 FROM blobs WHERE blob=?", (b,)).fetchone()]
                for blob, data in _cat_blobs(repo, missing).items():
                    if len(data) <= MAX_FILE_BYTES:
                        _ensure_blob(conn, blob, want[blob], data)
                conn.execute("COMMIT")
            except BaseException:
                conn.execute("ROLLBACK")
                raise
        changes = pair_moves([c for p, old, new in triples for c in diff_blobs(conn, p, old, new)])
        if not changes:
            return ""
        out = ["", _t("graph.review.head")]
        for c in changes[:15]:
            what = _t(f"graph.change.{c['change']}") if c["change"] in ("added", "removed", "moved") else \
                _t("graph.change.sig" if c["sig_changed"] else "graph.change.body")
            if c["change"] == "added":
                out.append(f"- {c['path']}:{c['qual']} [{what}]")
                continue
            users = [u for u in callers(conn, "base", c) if u["path"] not in (c["path"], c.get("from_path"))]
            files = sorted({u["path"] for u in users})
            amb = _def_count(conn, "base", c["name"])
            note = _t("graph.review.ambiguous", n=amb) if amb > 1 else ""
            shown = ", ".join(files[:5]) + (_t("graph.more", n=len(files) - 5) if len(files) > 5 else "")
            src = f" ({c['from_path']} →)" if c.get("from_path") else ""
            out.append(f"- {c['path']}:{c['qual']}{src} [{what}] → " + _t("graph.review.used", n=len(files))
                       + (f": {shown}" if files else "") + note)
        if len(changes) > 15:
            out.append(_t("graph.review.more_symbols", n=len(changes) - 15))
        return "\n".join(out)
    finally:
        conn.close()


# ── cli ───────────────────────────────────────────────────────────────────────

def _fmt_sym(s: dict) -> str:
    return f"{s['kind']:9s} {s['path']}:{s['line']}  {s['qual']}"


def _like(pattern: str) -> str:
    """`wrn graph search` pattern -> LIKE pattern: * is the only wildcard; % and _ (common in names) are literal."""
    esc = pattern.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_").replace("*", "%")
    return esc if "*" in pattern else f"%{esc}%"


def normalize_spec(spec: str, roots: list[Path], cwd: Path | None = None) -> str:
    """Accept file paths the way a shell gives them (relative to the cwd, absolute, ./x, back slashes) and turn
    them into the repo-relative posix paths the graph stores. `path:qual` keeps its qualifier."""
    spec = spec.strip().replace("\\", "/")
    path, qual = spec, ""
    if ":" in spec:
        left, right = spec.rsplit(":", 1)
        if left and "/" not in right:
            path, qual = left, right
    if Path(path).suffix.lower() in LANGS:
        cand = Path(path)
        if not cand.is_absolute():
            cand = (cwd or Path.cwd()) / cand
        try:
            cand = cand.resolve()
        except OSError:
            cand = None
        for r in roots if cand else ():
            try:
                path = cand.relative_to(r.resolve()).as_posix()
                break
            except ValueError:
                continue
        else:
            path = path[2:] if path.startswith("./") else path
    return f"{path}:{qual}" if qual else path


def cmd_graph(root: Path, a, core) -> int:
    _use_lang(root, core)
    act = a.action
    me = getattr(a, "me", None)
    if me:
        me = core._require(root, me, as_actor=False)
        core._touch(root, me)
    conn = open_db(root)
    try:
        views = all_views(root, core)
        if act == "index":
            t0 = time.time()
            stats = refresh(root, core, conn, views, force=True)
            for v, (n, parsed) in stats.items():
                print(_t("graph.indexed", view=v, files=n, parsed=parsed, path=views[v]))
            errs = conn.execute("SELECT COUNT(*) FROM blobs WHERE error IS NOT NULL").fetchone()[0]
            print(_t("graph.indexed_total", sec=f"{time.time() - t0:.1f}") + (_t("graph.indexed_errors", n=errs) if errs else ""))
            return 0
        refresh(root, core, conn, views)
        view = getattr(a, "view", None) or view_for(me, views)
        if view not in views:
            raise core.AstError(_t("graph.err.no_view", view=view, views=", ".join(views)))

        if act == "stats":
            for v, path in views.items():
                n = conn.execute("SELECT COUNT(*) FROM view_files WHERE view=?", (v,)).fetchone()[0]
                print(f"view {v:12s} {n:6d} files  {path}")
            langs = conn.execute("SELECT b.lang, COUNT(*) FROM view_files vf JOIN blobs b ON b.blob=vf.blob "
                                 "WHERE vf.view=? GROUP BY b.lang ORDER BY COUNT(*) DESC", (view,)).fetchall()
            print(f"languages ({view}): " + (", ".join(f"{lang} {n}" for lang, n in langs) or "-"))
            for t in ("blobs", "symbols", "refs"):
                print(f"{t:8s} {conn.execute(f'SELECT COUNT(*) FROM {t}').fetchone()[0]}")
            bad = conn.execute("SELECT vf.path, b.error FROM view_files vf JOIN blobs b ON b.blob=vf.blob "
                               "WHERE vf.view=? AND b.error IS NOT NULL ORDER BY vf.path", (view,)).fetchall()
            print(_t("graph.stats.errors", n=len(bad)))
            for path, err in bad[:10]:
                print(f"   {path}: {err}")
            if len(bad) > 10:
                print("  " + _t("graph.more", n=len(bad) - 10))
            size = sum(p.stat().st_size for p in root.glob("graph.db*") if p.is_file() and not p.name.endswith(".corrupt"))
            print(_t("graph.stats.db", mb=f"{size / 1e6:.1f}"))
            return 0

        if act == "search":
            rows = _sym_rows(conn, "vf.view=? AND (s.name LIKE ? ESCAPE '\\' OR s.qual LIKE ? ESCAPE '\\') AND s.kind != 'impl' "
                             "ORDER BY (s.name = ?) DESC, length(s.qual), vf.path LIMIT ?",
                             (view, _like(a.pattern), _like(a.pattern), a.pattern, a.limit))
            for s in rows:
                print(_fmt_sym(s))
            if not rows:
                print(_t("graph.search.none", pattern=a.pattern, view=view))
            return 0

        if act == "changes":
            target = a.agent or me
            if not target or target not in views or target == "base":
                raise core.AstError(_t("graph.err.changes_needs_agent"))
            rows = view_changes(conn, target)
            for c in rows:
                what = _t(f"graph.change.{c['change']}") if c["change"] in ("added", "removed", "moved") else \
                    _t("graph.change.sig" if c["sig_changed"] else "graph.change.body")
                src = f"  (← {c['from_path']})" if c.get("from_path") else ""
                print(f"{what:8s} {c['path']}:{c['line']}  {c['qual']}{src}")
            if not rows:
                print(_t("graph.changes.none", agent=target))
            return 0

        if act == "conflicts":
            rows = conflicts(conn, root, core, views)
            for o in rows:
                print(f"[{_t('graph.sev.' + o['sev'])}] {o['why']}")
            if not rows:
                agents = [v for v in views if v != "base"]
                print(_t("graph.conflicts.none", agents=", ".join(agents) or "-"))
            if a.notify and rows:
                sender = me or core.USER
                if sender == core.USER:
                    core._guard_user_action()
                per: dict[str, list[str]] = defaultdict(list)
                for o in rows:
                    line = f"[{_t('graph.sev.' + o['sev'])}] {o['why']}"
                    per[o["a"]].append(line)
                    per[o["b"]].append(line)
                for agent, msgs in per.items():
                    if agent and agent != sender and (root / "agents" / f"{agent}.json").exists():
                        core._notify(root, sender, [agent], _t("graph.conflicts.notify") + "\n" + "\n".join(msgs[:15]), "message", "graph")
            return 0

        spec = normalize_spec(a.target, list(views.values()))
        targets = resolve(conn, view, spec)
        if not targets:
            raise core.AstError(_t("graph.err.not_found", target=a.target, view=view))

        if act == "source":
            base_path = views[view]
            for s in targets[:3]:
                try:
                    lines = (base_path / s["path"]).read_text(encoding="utf-8", errors="replace").splitlines()
                except OSError as e:
                    print(f"── {s['path']}: {e}")
                    continue
                end = min(s["end"], s["line"] + a.max_lines - 1)
                print(f"── {s['path']}:{s['line']}-{s['end']}  {s['kind']} {s['qual']}")
                for i in range(s["line"] - 1, min(end, len(lines))):
                    print(f"{i + 1:5d}  {lines[i]}")
                if end < s["end"]:
                    print("      " + _t("graph.source.more_lines", n=s["end"] - end))
            if len(targets) > 3:
                print(_t("graph.source.more_defs", n=len(targets)))
            return 0

        if act == "callers":
            for s in targets:
                rows = callers(conn, view, s)
                amb = _def_count(conn, view, s["name"])
                note = _t("graph.callers.ambiguous", n=amb) if amb > 1 else ""
                print(f"── {_fmt_sym(s)}  ← " + _t("graph.callers.count", n=len(rows)) + note)
                for c in rows:
                    print(f"   {c['kind']:12s} {c['path']}:{c['line']}  {c['src']}")
            return 0

        if act == "callees":
            for s in targets:
                rows = callees(conn, view, s)
                print(f"── {_fmt_sym(s)}  → {len(rows)}")
                for c in rows:
                    if c["defs"]:
                        where = ", ".join(f"{d['path']}:{d['line']}" for d in c["defs"][:3])
                        more = _t("graph.more", n=len(c["defs"]) - 3) if len(c["defs"]) > 3 else ""
                    else:
                        where, more = _t("graph.callees.outside"), ""
                    print(f"   {c['kind']:12s} L{c['line']:<5d} {c['hint']} → {where}{more}")
            return 0

        if act == "impact":
            rows = impact(conn, view, targets, a.depth)
            locks = core._read_json(root / "locks.json", {}) or {}
            delta = changed_paths(conn, views)
            print(_t("graph.impact.head", targets=", ".join(s["path"] + ":" + s["qual"] for s in targets[:5]), view=view, depth=a.depth))
            by_file: dict[str, list[dict]] = defaultdict(list)
            for r in rows:
                by_file[r["path"]].append(r)
            for path in sorted(by_file, key=lambda p: (min(r["depth"] for r in by_file[p]), p)):
                tags = []
                if path in locks:
                    tags.append(_t("graph.impact.locked", owner=locks[path].get("owner")))
                if delta.get(path):
                    tags.append(_t("graph.impact.editing", agents=", ".join(delta[path])))
                print(f"  {path}" + (f"  [{' · '.join(tags)}]" if tags else ""))
                for r in sorted(by_file[path], key=lambda r: (r["depth"], r["line"])):
                    print(f"     d{r['depth']} {r['kind']:12s} L{r['line']:<5d} {r['src']}  (→ {r['via']})")
            names = {s["name"] for s in targets}
            amb = [n for n in names if _def_count(conn, view, n) > 1]
            print(_t("graph.impact.foot", files=len(by_file), refs=len(rows))
                  + (_t("graph.impact.ambiguous", names=", ".join(sorted(amb))) if amb else ""))
            return 0
        raise core.AstError(f"unknown graph action {act}")
    finally:
        conn.close()
