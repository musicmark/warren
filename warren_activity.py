"""Warren activity monitoring: what each agent runs and which files change.

Three sources write one shared record format to `<tunnel>/activity/<agent>.jsonl`:

  hook   `wrn hook --kind <agent>` — called by the agent's own hook system (16 agents, see SPEC)
  watch  `wrn watch run` — a background process that notices file changes for EVERY agent
  shell  `wrn shell` — runs a command read from stdin (for agents without hooks), so quoting never breaks

Rules this module keeps:
  * fail open: a hook that breaks, is slow (> HOOK_BUDGET s) or cannot tell who is calling allows the call
  * zero tokens: nothing is printed to the agent except a deny reason (and Cursor's mandatory allow JSON)
  * stdlib only, like warren.py; warren.py binds itself as W before use
"""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from datetime import datetime, timedelta
from pathlib import Path

# Windows: start console children (git, taskkill, python) without a console window of their own.
# Without this, a process that has no visible console (the background watcher, hooks run by a GUI app)
# makes Windows pop up a new cmd window for every child, which flashes on screen.
NO_WINDOW: dict = {"creationflags": 0x08000000} if os.name == "nt" else {}  # CREATE_NO_WINDOW

W = None  # the warren module (set by warren._activity())

ACTIVITY = "activity"
MAX_FILE = 10 * 1024 * 1024
KEEP_DAYS = 14
HOOK_BUDGET = 2.0
SUMMARY_MAX = 300
BLOB_MAX = 64 * 1024
RECENT_SEC = 10.0
POLL_SEC = 1.5
WALK_LIMIT = 20000
IDLE_EXIT_SEC = 60.0
SWEEP_SEC = 20.0  # how often the watcher looks for agents that hold up a debate or poll
PLUGIN_MARK = "Warren activity plugin"
IGNORE_DIRS = {".git", ".warren", ".ast", "node_modules", "__pycache__", ".venv", "venv", "dist", "build",
               ".next", ".cache", "target", ".idea", ".vs", ".gradle", ".mypy_cache", ".pytest_cache", ".tox"}

# ── agents we can hook ────────────────────────────────────────────────────────
# style: how the config file is laid out · deny: how a before-tool hook says no · events: phase → event name

_CLAUDE_EVENTS = {"pre": "PreToolUse", "post": "PostToolUse"}


def _appdata(*parts: str) -> str:
    base = os.environ.get("APPDATA") if os.name == "nt" else None
    return str(Path(base, *parts)) if base else str(Path("~/.config", *parts))


SPEC: dict[str, dict] = {
    "claude":   {"label": "Claude Code", "style": "claude", "path": "~/.claude/settings.json", "key": "hooks",
                 "events": _CLAUDE_EVENTS, "matcher": "*", "timeout": 10, "deny": "hso", "cli": ("claude",)},
    "codex":    {"label": "Codex", "style": "claude", "path": "~/.codex/hooks.json", "key": "hooks",
                 "events": _CLAUDE_EVENTS, "matcher": "*", "deny": "hso", "cli": ("codex",),
                 "note": "act.note_codex"},  # a message key (see MESSAGES)
    "droid":    {"label": "Factory Droid", "style": "claude", "path": "~/.factory/hooks.json", "key": None,
                 "events": _CLAUDE_EVENTS, "matcher": "*", "deny": "hso", "cli": ("droid",)},
    "qwen":     {"label": "Qwen Code", "style": "claude", "path": "~/.qwen/settings.json", "key": "hooks",
                 "events": _CLAUDE_EVENTS, "matcher": "*", "deny": "hso", "cli": ("qwen",)},
    "auggie":   {"label": "Augment Auggie", "style": "claude", "path": "~/.augment/settings.json", "key": "hooks",
                 "events": _CLAUDE_EVENTS, "matcher": ".*", "timeout": 10000, "deny": "hso", "cli": ("auggie",)},
    "gemini":   {"label": "Gemini CLI", "style": "claude", "path": "~/.gemini/settings.json", "key": "hooks",
                 "events": {"pre": "BeforeTool", "post": "AfterTool"}, "matcher": "*", "timeout": 10000,
                 "deny": "decision", "cli": ("gemini",)},
    "devin":    {"label": "Devin (Windsurf successor)", "style": "claude", "path": _appdata("devin", "config.json"), "key": "hooks",
                 "events": _CLAUDE_EVENTS, "matcher": "", "deny": "block", "cli": ("devin",)},
    "agy":      {"label": "Antigravity", "style": "agy", "path": "~/.gemini/config/hooks.json",
                 "events": _CLAUDE_EVENTS, "matcher": "*", "timeout": 10, "deny": "decision", "cli": ("agy",)},
    "copilot":  {"label": "GitHub Copilot CLI", "style": "copilot", "path": "~/.copilot/hooks/warren.json",
                 "events": {"pre": "preToolUse", "post": "postToolUse"}, "deny": "copilot", "cli": ("copilot",)},
    "cursor":   {"label": "Cursor", "style": "cursor", "path": "~/.cursor/hooks.json",
                 "events": {"pre": "preToolUse", "post": "postToolUse", "edit": "afterFileEdit"}, "deny": "cursor",
                 "cli": ("cursor-agent", "cursor")},
    "kiro":     {"label": "Kiro CLI", "style": "kiro", "path": "~/.kiro/hooks/warren.json",
                 "events": _CLAUDE_EVENTS, "deny": "exit2", "cli": ("kiro-cli", "kiro")},
    "windsurf": {"label": "Windsurf (legacy Cascade)", "style": "windsurf", "path": "~/.codeium/windsurf/hooks.json",
                 "events": {"pre_run_command": "pre", "post_run_command": "post", "pre_write_code": "pre",
                            "post_write_code": "post"}, "deny": "exit2", "cli": ("windsurf",)},
    "opencode": {"label": "OpenCode", "style": "plugin", "path": "~/.config/opencode/plugins/warren.js",
                 "template": "opencode", "deny": "decision", "cli": ("opencode",)},
    "kilo":     {"label": "Kilo Code", "style": "plugin", "path": "~/.config/kilo/plugin/warren.js",
                 "template": "kilo", "deny": "decision", "cli": ("kilo", "kilocode")},
    "pi":       {"label": "Pi", "style": "plugin", "path": "~/.pi/agent/extensions/warren.ts",
                 "template": "pi", "deny": "decision", "cli": ("pi",)},
    "amp":      {"label": "Amp", "style": "plugin", "path": "~/.config/amp/plugins/warren.ts",
                 "template": "amp", "deny": "decision", "cli": ("amp",)},
}

ALIASES = {"claude-code": "claude", "claudecode": "claude", "antigravity": "agy", "gemini-cli": "gemini",
           "copilot-cli": "copilot", "github-copilot": "copilot", "gh-copilot": "copilot", "cursor-agent": "cursor",
           "factory": "droid", "factory-droid": "droid", "augment": "auggie", "kiro-cli": "kiro", "qwen-code": "qwen",
           "kilocode": "kilo", "kilo-code": "kilo", "cascade": "windsurf", "devin-cli": "devin", "pi-agent": "pi"}
# kinds people register with `wrn join --kind` that share one hook (Antigravity agents often join as "gemini")
FAMILY = {"agy": {"agy", "gemini"}, "gemini": {"gemini", "agy"}}
# kinds without tool hooks → message key explaining why (see MESSAGES)
NO_HOOKS = {"cline": "act.nohook_cline", "aider": "act.nohook_aider", "goose": "act.nohook_goose",
            "roo": "act.nohook_roo", "continue": "act.nohook_continue"}

# User-facing text in English and Korean; registered with warren's catalog (warren.add_messages) on first use.
MESSAGES: dict[str, dict[str, str]] = {
    "en": {
        "act.note_codex": "In Codex, open /hooks and trust this hook, or it will not run.",
        "act.nohook_cline": "Cline only has SDK plugins configured per session, so there is no global install location",
        "act.nohook_aider": "Aider has no tool hooks",
        "act.nohook_goose": "Goose has no tool hooks",
        "act.nohook_roo": "Roo Code has no tool hooks",
        "act.nohook_continue": "Continue has no tool hooks",
        "act.src_hook": "hook",
        "act.src_watch": "watch",
        "act.src_shell": "shell",
        "act.blocked": "  ⛔ blocked",
        "act.more": " +{n} more",
        "act.files": "{n} file(s): ",
        "act.no_converter": "no hook converter for '{kind}'",
        "act.unsupported": "{why}. This agent is recorded at stage 0 (file watch + `wrn shell`). Supported: {kinds}",
        "act.hint_hook": "[wrn] to turn on monitoring stage 1 (hooks): `wrn hook-install --kind {kind}` "
                         "(only file changes are recorded now){note}",
        "act.hint_shell": "[wrn] {why}. To record commands, run them through `wrn shell` (commands on standard input).",
        "act.list_head": "{kind:<9} {inst:<9} {cli:<4} location",
        "act.list_installed": "installed",
        "act.yes": "yes",
        "act.cli_found": "yes",
        "act.list_nohooks": "no hooks (stage 0: file watch + wrn shell): ",
        "act.hidden": "(command hidden)",
        "act.stage1": "stage 1 (hooks)",
        "act.stage0": "stage 0 (files)",
        "act.can_hook": " · hooks available",
        "act.ago": "{ago} ago {tool} {summary}",
        "act.none": "no records",
        "act.unknown": "  changes/calls from unknown source: {n} (`wrn activity --agent unknown`)",
    },
    "ko": {
        "act.note_codex": "Codex에서 /hooks를 열어 이 훅을 신뢰(trust)해야 실행됩니다.",
        "act.nohook_cline": "Cline은 세션 설정으로만 넣는 SDK 플러그인뿐이라 전역 설치 경로가 없습니다",
        "act.nohook_aider": "Aider에는 도구 훅이 없습니다",
        "act.nohook_goose": "Goose에는 도구 훅이 없습니다",
        "act.nohook_roo": "Roo Code에는 도구 훅이 없습니다",
        "act.nohook_continue": "Continue에는 도구 훅이 없습니다",
        "act.src_hook": "훅",
        "act.src_watch": "감시",
        "act.src_shell": "셸",
        "act.blocked": "  ⛔ 차단",
        "act.more": " 외 {n}개",
        "act.files": "{n}개 파일: ",
        "act.no_converter": "'{kind}'용 훅 변환기가 없습니다",
        "act.unsupported": "{why}. 이 에이전트는 0단계(파일 감시 + `wrn shell`)로 기록됩니다. 지원: {kinds}",
        "act.hint_hook": "[wrn] 감시 1단계(훅)를 켜려면: `wrn hook-install --kind {kind}` "
                         "(지금은 파일 변경만 기록됩니다){note}",
        "act.hint_shell": "[wrn] {why}. 명령 기록이 필요하면 `wrn shell`로 실행하세요(표준 입력으로 명령 전달).",
        "act.list_head": "{kind:<9} {inst:<4} {cli:<4} 위치",
        "act.list_installed": "설치",
        "act.yes": "예",
        "act.cli_found": "있음",
        "act.list_nohooks": "훅 없음(0단계: 파일 감시 + wrn shell): ",
        "act.hidden": "(명령 내용 숨김)",
        "act.stage1": "1단계(훅)",
        "act.stage0": "0단계(파일)",
        "act.can_hook": " · 훅 설치 가능",
        "act.ago": "{ago} 전 {tool} {summary}",
        "act.none": "기록 없음",
        "act.unknown": "  출처 모름 변경/호출: {n}건 (`wrn activity --agent unknown`)",
    },
}


def _t(key: str, **fmt) -> str:
    """`key` in the tunnel's language via warren's catalog; plain English when warren is not attached."""
    w = W
    if w is not None and hasattr(w, "add_messages"):
        if key not in w.MESSAGES.get("en", {}):
            w.add_messages(MESSAGES)
        return w.t(key, **fmt)
    text = MESSAGES["en"].get(key, key)
    return text.format(**fmt) if fmt else text


def _width(text: str) -> int:
    return sum(2 if "\u1100" <= ch <= "\ud7a3" else 1 for ch in text)

PRE_EVENTS = {"pretooluse", "beforetool", "pre_run_command", "pre_write_code", "pre_read_code", "beforeshellexecution",
              "beforereadfile", "beforemcpexecution", "tool.execute.before", "tool_call", "tool.call", "pre"}
POST_EVENTS = {"posttooluse", "aftertool", "post_run_command", "post_write_code", "post_read_code", "afterfileedit",
               "aftershellexecution", "aftermcpexecution", "tool.execute.after", "tool_result", "tool.result", "post"}


def norm_kind(kind: str | None) -> str:
    k = (kind or "").strip().lower()
    return ALIASES.get(k, k)


def _family(kind: str) -> set[str]:
    return FAMILY.get(kind, {kind})


# ── small helpers ─────────────────────────────────────────────────────────────

def _ts() -> str:
    return datetime.now().astimezone().isoformat(timespec="milliseconds")


def _epoch(ts: str) -> float:
    try:
        return datetime.fromisoformat(ts.replace("Z", "+00:00")).timestamp()
    except (ValueError, AttributeError):
        return 0.0


def _decode(data: bytes) -> str:
    for enc in ("utf-8-sig", "cp949"):
        try:
            return data.decode(enc)
        except UnicodeDecodeError:
            continue
    return data.decode("utf-8", errors="replace")


_SECRET_TOKEN = re.compile(r"\b(?:sk-ant-[A-Za-z0-9_\-]{8,}|sk-[A-Za-z0-9_\-]{12,}|nvapi-[A-Za-z0-9_\-]{8,}|gh[pousr]_[A-Za-z0-9]{16,}"
                           r"|github_pat_[A-Za-z0-9_]{16,}|AKIA[0-9A-Z]{16}|xox[abpr]-[A-Za-z0-9-]{10,}|AIza[0-9A-Za-z_\-]{20,}"
                           r"|glpat-[A-Za-z0-9_\-]{16,})")
_SECRET_BEARER = re.compile(r"(?i)\b(bearer)\s+[A-Za-z0-9._\-+/=]{8,}")
_SECRET_ASSIGN = re.compile(r"(?i)\b(password|passwd|token|secret|api[_-]?key|access[_-]?key|client[_-]?secret)"
                            r"(\s*[=:]\s*)(\"[^\"]*\"|'[^']*'|[^\s&;,]+)")
_SECRET_PEM = re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----.*?(?:-----END [A-Z ]*PRIVATE KEY-----|$)", re.S)


def redact(text: str) -> str:
    s = _SECRET_PEM.sub("***PRIVATE KEY***", text)
    s = _SECRET_TOKEN.sub("***", s)
    s = _SECRET_BEARER.sub(lambda m: m.group(1) + " ***", s)
    return _SECRET_ASSIGN.sub(lambda m: m.group(1) + m.group(2) + "***", s)


def _clip(text: str, n: int = SUMMARY_MAX) -> str:
    text = " ".join(str(text).split())
    return text if len(text) <= n else text[: n - 1] + "…"


def _get(d, *paths: str):
    for path in paths:
        cur = d
        for k in path.split("."):
            if isinstance(cur, dict) and k in cur:
                cur = cur[k]
            else:
                cur = None
                break
        if cur not in (None, "", [], {}):
            return cur
    return None


def _maybe_json(v):
    if isinstance(v, str) and v[:1] in "{[":
        try:
            return json.loads(v)
        except ValueError:
            pass
    return v


# ── the activity log ──────────────────────────────────────────────────────────

class _ALock:
    """Short best-effort lock so two processes never interleave half lines; gives up after ~0.2 s."""

    def __init__(self, d: Path) -> None:
        self.d, self.fh, self.held = d, None, False

    def __enter__(self):
        try:
            self.fh = open(self.d / ".lock", "a+b")
            for _ in range(40):
                try:
                    W._flock_acquire(self.fh.fileno(), nonblocking=True)
                    self.held = True
                    break
                except (BlockingIOError, OSError):
                    time.sleep(0.005)
        except OSError:
            pass
        return self

    def __exit__(self, *exc):
        if self.fh:
            if self.held:
                try:
                    W._flock_release(self.fh.fileno())
                except OSError:
                    pass
            self.fh.close()


def _file_for(agent: str) -> str:
    return agent if W.NAME_RE.match(agent or "") and agent not in ("unknown", W.USER) else "_unknown"


def append(root: Path, rec: dict) -> None:
    d = root / ACTIVITY
    d.mkdir(parents=True, exist_ok=True)
    rec = {k: v for k, v in rec.items() if v not in (None, "", [], False) or k in ("exit",) and v is not None}
    p = d / f"{_file_for(rec.get('agent', ''))}.jsonl"
    line = json.dumps(rec, ensure_ascii=False) + "\n"
    with _ALock(d):
        try:
            if p.exists() and p.stat().st_size > MAX_FILE:
                os.replace(p, p.with_name(p.stem + ".1.jsonl"))
        except OSError:
            pass
        with open(p, "a", encoding="utf-8", newline="\n") as fh:
            fh.write(line)


def _tail_lines(p: Path, max_bytes: int = 1 << 20) -> list[str]:
    try:
        with open(p, "rb") as fh:
            fh.seek(0, os.SEEK_END)
            size = fh.tell()
            fh.seek(max(0, size - max_bytes))
            data = fh.read()
    except OSError:
        return []
    lines = data.decode("utf-8", errors="replace").splitlines()
    return lines[1:] if size > max_bytes and lines else lines


def read(root: Path, *, agent: str | None = None, tool: str | None = None, n: int = 200, source: str | None = None) -> list[dict]:
    recs = []
    d = root / ACTIVITY
    if not d.is_dir():
        return []
    for p in d.glob("*.jsonl"):
        for line in _tail_lines(p):
            try:
                r = json.loads(line)
            except ValueError:
                continue
            if not isinstance(r, dict):  # a hand-edited or corrupt line must not break the dashboard
                continue
            who = str(r.get("agent", ""))
            if agent == "unknown":
                if not (who in ("unknown", "_unknown", "") or who.endswith("?")):
                    continue
            elif agent and who != agent:
                continue
            if tool and r.get("tool") != tool or source and r.get("source") != source:
                continue
            recs.append(r)
    recs.sort(key=lambda r: _epoch(r.get("ts", "")))
    return recs[-n:] if n > 0 else recs


def prune(root: Path, days: int) -> int:
    cutoff = time.time() - days * 86400
    removed = 0
    d = root / ACTIVITY
    for p in d.glob("*.jsonl") if d.is_dir() else ():
        try:
            lines = p.read_text(encoding="utf-8", errors="replace").splitlines()
        except OSError:
            continue
        keep = []
        for line in lines:
            try:
                ok = _epoch(json.loads(line).get("ts", "")) >= cutoff
            except (ValueError, AttributeError):  # corrupt or non-object line
                ok = False
            keep.append(line) if ok else None
            removed += not ok
        if len(keep) != len(lines):
            with _ALock(d):
                W._write_text(p, "".join(x + "\n" for x in keep))
    blobs = d / "blobs"
    for b in blobs.glob("*.txt") if blobs.is_dir() else ():
        try:
            if b.stat().st_mtime < cutoff:
                b.unlink()
        except OSError:
            pass
    return removed


def fmt(r: dict) -> str:
    t = r.get("ts", "")[11:19]
    src = r.get("source", "")
    src = _t("act.src_" + src) if src in ("hook", "watch", "shell") else src
    src += " " * max(0, 5 - _width(src))
    tail = ""
    if r.get("exit") is not None:
        tail += f"  (exit {r['exit']})"
    if r.get("blocked"):
        tail += _t("act.blocked")
    phase = {"pre": "→", "post": "✓", "change": "Δ"}.get(r.get("phase", ""), " ")
    return f"{t} {r.get('agent', '?'):<12} {src} {phase} {r.get('tool', ''):<6} {r.get('summary', '')}{tail}"


# ── turning any agent's hook input into one record ────────────────────────────

_SHELL = {"bash", "shell", "run_shell_command", "run_command", "execute", "exec", "terminal", "run_terminal_cmd",
          "powershell", "command", "beforeshellexecution", "aftershellexecution", "run_in_terminal", "local_shell",
          "container.exec", "shell_command", "runcommand", "executecommand"}
_EDIT = {"edit", "multiedit", "replace", "str_replace", "str_replace_editor", "str_replace_based_edit_tool", "apply_patch",
         "edit_file", "search_replace", "patch", "afterfileedit", "write_code", "replace_file_content",
         "multi_replace_file_content", "notebookedit", "edit_notebook", "applypatch", "update", "modify"}
_WRITE = {"write", "write_file", "create", "create_file", "writefile", "write_to_file", "new_file", "createfile"}
_READ = {"read", "read_file", "view", "readfile", "cat", "read_code", "view_file", "beforereadfile", "open_file", "notebookread"}
_SEARCH = {"grep", "glob", "search", "find", "ls", "list_dir", "list_directory", "codebase_search", "grep_search",
           "find_by_name", "search_files", "list_files", "file_search", "ripgrep", "rg"}


def norm_tool(raw: str | None) -> str:
    r = (raw or "").strip()
    low = r.lower()
    if not low:
        return "other"
    if low.startswith("mcp__") or low.startswith("mcp_") or low.startswith("mcp:") or "mcp" == low.split(".")[0]:
        return "mcp"
    if "todo" in low or low.startswith("web") or low in ("task", "agent", "subagent", "skill"):
        return "other"
    for name, group in (("shell", _SHELL), ("edit", _EDIT), ("write", _WRITE), ("read", _READ), ("search", _SEARCH)):
        if low in group:
            return name
    if "shell" in low or "command" in low or "terminal" in low:
        return "shell"
    if "write" in low:
        return "write"
    if "edit" in low or "patch" in low or "replace" in low:
        return "edit"
    if "read" in low or "view" in low:
        return "read"
    if "search" in low or "grep" in low or "glob" in low:
        return "search"
    return "other"


_FILE_KEYS = ("file_path", "filePath", "filepath", "path", "file", "target_file", "targetFile", "TargetFile", "filename",
              "notebook_path", "absolute_path", "AbsolutePath", "relative_path", "uri")
_PATCH_RE = re.compile(r"^\*\*\* (?:Update|Add|Delete) File: (.+?)\s*$", re.M)
_MOVE_RE = re.compile(r"^\*\*\* Move to: (.+?)\s*$", re.M)


def _raw_files(inp) -> list[str]:
    out: list[str] = []
    if isinstance(inp, dict):
        for k in _FILE_KEYS:
            v = inp.get(k)
            if isinstance(v, str) and v and "\n" not in v and len(v) < 1000:
                out.append(v)
        for k in ("paths", "files", "file_paths", "filePaths"):
            v = inp.get(k)
            if isinstance(v, list):
                out += [x for x in v if isinstance(x, str)]
                out += [x.get("path") or x.get("file_path") for x in v if isinstance(x, dict) and (x.get("path") or x.get("file_path"))]
        for v in inp.values():
            if isinstance(v, str) and "*** " in v:
                out += _PATCH_RE.findall(v) + _MOVE_RE.findall(v)
    elif isinstance(inp, str) and "*** " in inp:
        out += _PATCH_RE.findall(inp) + _MOVE_RE.findall(inp)
    return out


def _rel(root: Path, cwd: str, f: str) -> str:
    if f.startswith("file://"):
        f = f[7:]
        if os.name == "nt" and re.match(r"^/[A-Za-z]:", f):
            f = f[1:]
    p = Path(f)
    if not p.is_absolute():
        p = Path(cwd) / p
    try:
        return W._norm(root, str(p))
    except (OSError, ValueError):
        return f


def _in_worktree(root: Path, cwd: str, raw: list[str]) -> bool:
    try:
        Path(cwd, *raw[:1]).resolve().relative_to((root / "worktrees").resolve())
        return True
    except (OSError, ValueError):
        return False


def _command(inp) -> str | None:
    if isinstance(inp, str):
        return inp
    if isinstance(inp, dict):
        v = _get(inp, "command", "cmd", "command_line", "commandLine", "CommandLine", "script", "code")
        if isinstance(v, list):
            return " ".join(str(x) for x in v)
        if isinstance(v, str):
            return v
    return None


def _summary(tool: str, raw: str, inp, files: list[str]) -> str:
    if tool == "shell":
        cmd = _command(inp)
        if cmd:
            return _clip(redact(cmd))
    if files:
        s = ", ".join(files[:5]) + (_t("act.more", n=len(files) - 5) if len(files) > 5 else "")
        return _clip(s)
    if tool == "search" and isinstance(inp, dict):
        q = _get(inp, "pattern", "query", "glob", "Query", "SearchPath", "regex")
        if q:
            return _clip(redact(f"{raw} {q}"))
    if isinstance(inp, dict) and inp:
        try:
            short = json.dumps(inp, ensure_ascii=False)
        except (TypeError, ValueError):
            short = str(inp)
        return _clip(redact(f"{raw} {short}"), 160)
    return _clip(raw or tool)


def _exit_code(out) -> int | None:
    if isinstance(out, dict):
        for k in ("exit_code", "exitCode", "returncode", "exit", "code"):
            v = out.get(k)
            if isinstance(v, int) and not isinstance(v, bool):
                return v
        if out.get("success") is False or out.get("isError") is True or out.get("is_error") is True:
            return 1
    return None


def parse_event(ev: dict, kind: str, event_arg: str | None) -> dict:
    """Normalise one hook payload from any supported agent."""
    event = str(_get(ev, "hook_event_name", "hookEventName", "agent_action_name", "event") or "")
    low = event.lower()
    phase = event_arg if event_arg in ("pre", "post") else ("pre" if low in PRE_EVENTS else "post" if low in POST_EVENTS else None)
    raw = _get(ev, "tool_name", "toolName", "toolCall.name", "tool")
    if not raw:  # Windsurf names the action in the event; Cursor has dedicated shell/edit events
        for key, name in (("run_command", "run_command"), ("write_code", "write_code"), ("read_code", "read_code"),
                          ("shellexecution", "shell"), ("fileedit", "afterFileEdit"), ("readfile", "read_file"),
                          ("mcpexecution", "mcp")):
            if key in low:
                raw = name
                break
    inp = _maybe_json(_get(ev, "tool_input", "toolArgs", "toolCall.args", "tool_info", "args", "input"))
    if inp is None:  # Cursor's shell/edit events carry these at the top level
        inp = {k: ev[k] for k in ("command", "file_path") if k in ev}
    out = _maybe_json(_get(ev, "tool_response", "tool_output", "toolResult", "tool_result", "result", "output"))
    session = _get(ev, "session_id", "sessionId", "conversation_id", "conversationId", "trajectory_id", "thread_id", "threadId")
    roots = _get(ev, "workspace_roots", "workspacePaths", "workspace_folders")
    cwd = (_get(ev, "cwd", "tool_info.cwd", "directory") or (roots[0] if isinstance(roots, list) and roots else None)
           or os.environ.get("CLAUDE_PROJECT_DIR") or os.environ.get("FACTORY_PROJECT_DIR")
           or os.environ.get("DEVIN_PROJECT_DIR") or os.getcwd())
    return {"event": event, "phase": phase, "raw": str(raw or ""), "tool": norm_tool(str(raw or "")), "input": inp,
            "output": out, "session": str(session) if session else None, "cwd": str(cwd),
            "id": _get(ev, "tool_use_id", "toolUseId", "toolCallId", "tool_call_id", "callID", "execution_id")}


def identify(root: Path, kind: str, session: str | None, cwd: str) -> str | None:
    agents = W._agents(root)
    if session:  # first binding owns a shared session (see W._session_agents)
        if hit := (W._session_agent(root, session) or W._session_agent(root, f"agy:{session}")):
            return hit
    try:
        rel = Path(cwd).resolve().relative_to((root / "worktrees").resolve())
        if rel.parts and rel.parts[0] in agents:
            return rel.parts[0]
    except (ValueError, OSError):
        pass
    if kind == "claude":  # Claude sessions are always known by id: an unknown one is not part of this tunnel
        return None
    fam = _family(kind)
    live = [n for n, a in agents.items() if a and norm_kind(a.get("kind")) in fam and not a.get("stale")]
    return live[0] if len(live) == 1 else None


def _deny_reply(kind: str, reason: str) -> tuple[str | None, str | None, int]:
    style = SPEC.get(kind, {}).get("deny", "hso")
    if style == "hso":
        return json.dumps({"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "deny",
                                                  "permissionDecisionReason": reason}}, ensure_ascii=False), None, 0
    if style == "decision":
        return json.dumps({"decision": "deny", "reason": reason}, ensure_ascii=False), None, 0
    if style == "block":
        return json.dumps({"decision": "block", "reason": reason}, ensure_ascii=False), None, 0
    if style == "copilot":
        return json.dumps({"permissionDecision": "deny", "permissionDecisionReason": reason}, ensure_ascii=False), None, 0
    if style == "cursor":
        return json.dumps({"permission": "deny", "user_message": reason, "agent_message": reason}, ensure_ascii=False), None, 0
    return None, reason, 2  # exit2


def _allow_reply(kind: str, phase: str | None) -> tuple[str | None, str | None, int]:
    if kind == "cursor" and phase == "pre":  # Cursor treats empty/invalid output of a permission hook as a block
        return json.dumps({"permission": "allow"}), None, 0
    return None, None, 0


def _handle(stdin_text: str, kind: str, event_arg: str | None) -> tuple[str | None, str | None, int]:
    ev = json.loads(stdin_text or "{}")
    if not isinstance(ev, dict):
        return _allow_reply(kind, event_arg)
    e = parse_event(ev, kind, event_arg)
    if e["phase"] is None:
        return _allow_reply(kind, None)
    root = W._find_tunnel(Path(e["cwd"]))
    if root is None:
        return _allow_reply(kind, e["phase"])
    agent = identify(root, kind, e["session"], e["cwd"])
    if agent is None and kind == "claude":
        return _allow_reply(kind, e["phase"])
    files = list(dict.fromkeys(_rel(root, e["cwd"], f) for f in _raw_files(e["input"])))[:20]
    if not files and kind == "cursor" and isinstance(ev.get("file_path"), str):
        files = [_rel(root, e["cwd"], ev["file_path"])]
    rec = {"ts": _ts(), "agent": agent or f"{kind}?", "kind": kind, "source": "hook", "phase": e["phase"],
           "tool": e["tool"], "raw_tool": e["raw"], "summary": _summary(e["tool"], e["raw"], e["input"], files),
           "files": files, "id": str(e["id"]) if e["id"] else None}
    if e["phase"] == "post":
        rec["exit"] = _exit_code(e["output"])
    reply = _allow_reply(kind, e["phase"])
    if e["phase"] == "pre" and agent and e["tool"] in ("edit", "write") and files:
        W.set_lang(root)
        if reason := W.edit_guard(root, agent, files, _in_worktree(root, e["cwd"], _raw_files(e["input"]))):
            rec["blocked"] = True
            reply = _deny_reply(kind, reason)
    append(root, rec)
    return reply


def hook(stdin_text: str, kind: str | None, event_arg: str | None) -> tuple[str | None, str | None, int]:
    """Run _handle within HOOK_BUDGET seconds; any failure or delay allows the call."""
    kind = norm_kind(kind or "claude")
    box: dict = {}

    def work() -> None:
        try:
            box["r"] = _handle(stdin_text, kind, event_arg)
        except Exception as e:  # a hook must never break the agent
            box["err"] = e

    t = threading.Thread(target=work, daemon=True)
    t.start()
    t.join(HOOK_BUDGET)
    if "r" in box:
        return box["r"]
    phase = event_arg
    if phase is None:
        try:
            low = str(_get(json.loads(stdin_text or "{}"), "hook_event_name", "hookEventName", "agent_action_name") or "").lower()
            phase = "pre" if low in PRE_EVENTS else None
        except Exception:
            phase = None
    return _allow_reply(kind, phase)


# ── installing the hook into each agent ───────────────────────────────────────

def _exe_argv() -> list[str]:
    local_bin = Path.home() / ".local" / "bin"
    cand = local_bin / ("wrn.exe" if os.name == "nt" else "wrn")
    found = shutil.which("wrn") or (str(cand) if cand.exists() else None)
    if found:
        return [found]
    return [sys.executable, str(Path(W.__file__).resolve())]


def _q(path: str, flavor: str) -> str:
    if os.name == "nt":  # quote only when needed: cmd.exe mangles a command line that starts with a quote
        path = path.replace("\\", "/")
        return f'"{path}"' if " " in path or "&" in path else path
    import shlex
    return shlex.quote(path)


def hook_command(kind: str, phase: str | None, flavor: str = "sh") -> str:
    argv = _exe_argv()
    head = " ".join(_q(x, flavor) for x in argv)
    if flavor == "ps" and os.name == "nt":
        head = "& " + head
    tail = "hook" if kind == "claude" else f"hook --kind {kind}" + (f" --event {phase}" if phase else "")
    return f"{head} {tail}"


def _target(kind: str, override: Path | None) -> Path:
    return Path(override) if override else Path(os.path.expanduser(SPEC[kind]["path"]))


def _load_obj(path: Path, key: str | None = None) -> dict:
    """Read a user's agent config as a JSON object, or refuse: never overwrite a file we could not parse."""
    if not path.exists():
        return {}
    try:
        s = json.loads(path.read_text(encoding="utf-8-sig") or "{}")
    except (OSError, ValueError) as e:
        raise W.AstError(f"{path}: not valid JSON ({e}); left untouched — fix or move it, then retry")
    if not isinstance(s, dict) or (key is not None and not isinstance(s.get(key, {}), dict)):
        raise W.AstError(f"{path}: unexpected layout (expected a JSON object{' with an object ' + repr(key) if key else ''}); "
                         "left untouched")
    return s


def _save(path: Path, obj) -> None:
    if path.exists():
        shutil.copy2(path, path.with_name(path.name + ".bak-warren"))
    W._write_json(path, obj)


def _ours(cmd) -> bool:
    return isinstance(cmd, str) and W._is_hook_cmd(cmd)


def _install_claude_style(kind: str, path: Path, remove: bool) -> list[str]:
    spec = SPEC[kind]
    s = _load_obj(path, spec["key"])
    hooks = s if spec["key"] is None else s.setdefault(spec["key"], {})
    events = dict(spec["events"])
    if kind == "claude":  # Warren's own message delivery and debate gate ride on these too
        events.update(prompt="UserPromptSubmit", stop="Stop")
    changed = []
    for phase, ev in events.items():
        groups = hooks.get(ev, [])
        mine = [g for g in groups if any(_ours(h.get("command")) for h in g.get("hooks", []))]
        if remove:
            if mine:
                hooks[ev] = [g for g in groups if g not in mine]
                if not hooks[ev]:
                    hooks.pop(ev)
                changed.append(ev)
            continue
        if mine:
            continue
        h = {"type": "command", "command": hook_command(kind, phase if phase in ("pre", "post") else None)}
        if spec.get("timeout"):
            h["timeout"] = spec["timeout"]
        g = {"hooks": [h]}
        if phase in ("pre", "post") and spec.get("matcher") is not None:
            g["matcher"] = spec["matcher"]
        hooks.setdefault(ev, []).append(g)
        changed.append(ev)
    if spec["key"] is not None and not hooks:
        s.pop(spec["key"], None)
    if changed:
        _save(path, s)
    return changed


def _install_agy(path: Path, remove: bool) -> list[str]:
    s = _load_obj(path, "warren")
    if remove:
        if "warren" in s:
            s.pop("warren")
            _save(path, s)
            return ["warren"]
        return []
    if "warren" in s:
        return []
    spec = SPEC["agy"]
    s["warren"] = {"enabled": True}
    s["warren"] |= {ev: [{"matcher": spec["matcher"], "hooks": [{"type": "command", "command": hook_command("agy", ph),
                                                                 "timeout": spec["timeout"]}]}]
                   for ph, ev in spec["events"].items()}
    _save(path, s)
    return list(spec["events"].values())


def _install_whole_file(kind: str, path: Path, remove: bool) -> list[str]:
    if remove:
        if path.exists() and f"--kind {kind}" in path.read_text(encoding="utf-8", errors="replace"):  # only our own file
            path.unlink()
            return [path.name]
        return []
    if kind == "copilot":
        obj = {"version": 1, "hooks": {ev: [{"type": "command", "bash": hook_command(kind, ph, "sh"),
                                             "powershell": hook_command(kind, ph, "ps"), "timeoutSec": 10}]
                                       for ph, ev in SPEC[kind]["events"].items()}}
    else:  # kiro
        obj = {"version": "v1", "hooks": [{"name": f"warren-{ph}", "trigger": ev,
                                           "action": {"type": "command", "command": hook_command(kind, ph)}}
                                          for ph, ev in SPEC[kind]["events"].items()]}
    old = W._read_json(path, None)
    if old == obj:
        return []
    _save(path, obj)
    return list(SPEC[kind]["events"].values())


def _install_event_lists(kind: str, path: Path, remove: bool) -> list[str]:
    """Cursor ({"version":1,"hooks":{ev:[{command}]}}) and old Windsurf ({"hooks":{ev:[{command,powershell}]}})."""
    s = _load_obj(path, "hooks")
    if kind == "cursor":
        s.setdefault("version", 1)
    hooks = s.setdefault("hooks", {})
    changed = []
    items = SPEC[kind]["events"].items()
    pairs = [(ev, "post" if ph == "edit" else ph) for ph, ev in items] if kind == "cursor" else [(ev, ph) for ev, ph in items]
    flavor = "ps" if kind == "cursor" else "sh"
    for ev, ph in pairs:
        lst = hooks.get(ev, [])
        mine = [h for h in lst if _ours(h.get("command"))]
        if remove:
            if mine:
                hooks[ev] = [h for h in lst if h not in mine]
                if not hooks[ev]:
                    hooks.pop(ev)
                changed.append(ev)
            continue
        if mine:
            continue
        h = {"command": hook_command(kind, ph, flavor)}
        if kind == "windsurf":
            h["show_output"] = False
            if os.name == "nt":
                h["powershell"] = hook_command(kind, ph, "ps")
        hooks.setdefault(ev, []).append(h)
        changed.append(ev)
    if changed:
        _save(path, s)
    return changed


_JS_CORE = r"""// __MARK__ (generated by `wrn hook-install --kind __KIND__`; remove with `wrn hook-install --kind __KIND__ --remove`).
// Sends each tool call to Warren and blocks it only when Warren answers deny (for example: a file another agent locked).
import { spawnSync } from "node:child_process";
const WARREN = __ARGV__;
const KIND = "__KIND__";
function warren(event, payload) {
  try {
    const r = spawnSync(WARREN[0], [...WARREN.slice(1), "hook", "--kind", KIND, "--event", event],
      { input: JSON.stringify(payload), encoding: "utf8", timeout: 3000, windowsHide: true });
    const out = String(r.stdout || "").trim();
    if (!out) return null;
    const j = JSON.parse(out);
    return j && j.decision === "deny" ? String(j.reason || "blocked by Warren") : null;
  } catch (e) {
    return null;
  }
}
"""

_TEMPLATES = {
    "opencode": _JS_CORE + r"""
export const WarrenPlugin = async ({ directory }) => ({
  "tool.execute.before": async (input, output) => {
    const reason = warren("pre", { tool_name: input.tool, tool_input: output && output.args, session_id: input.sessionID, cwd: directory });
    if (reason) throw new Error(reason);
  },
  "tool.execute.after": async (input, output) => {
    warren("post", { tool_name: input.tool, tool_input: input.args, session_id: input.sessionID, cwd: directory });
  },
});
""",
    "kilo": _JS_CORE + r"""
const plugin = async ({ directory }) => ({
  "tool.execute.before": async (input, output) => {
    const reason = warren("pre", { tool_name: input.tool, tool_input: output && output.args, session_id: input.sessionID, cwd: directory });
    if (reason) throw new Error(reason);
  },
  "tool.execute.after": async (input, output) => {
    warren("post", { tool_name: input.tool, tool_input: input.args, session_id: input.sessionID, cwd: directory });
  },
});
export default { id: "warren", server: plugin };
""",
    "pi": _JS_CORE + r"""
function sid(ctx) {
  try { return ctx.sessionManager.getSessionId(); } catch (e) { return undefined; }
}
export default function (pi) {
  pi.on("tool_call", async (event, ctx) => {
    const reason = warren("pre", { tool_name: event.toolName, tool_input: event.input, tool_use_id: event.toolCallId,
      session_id: sid(ctx), cwd: ctx && ctx.cwd });
    if (reason) return { block: true, reason };
  });
  pi.on("tool_result", async (event, ctx) => {
    warren("post", { tool_name: event.toolName, tool_input: event.input, tool_use_id: event.toolCallId,
      tool_response: { isError: !!event.isError }, session_id: sid(ctx), cwd: ctx && ctx.cwd });
  });
}
""",
    "amp": _JS_CORE + r"""
export default function (amp) {
  amp.on("tool.call", async (event) => {
    const reason = warren("pre", { tool_name: event.tool, tool_input: event.input, tool_use_id: event.toolUseID,
      session_id: event.thread && event.thread.id, cwd: process.cwd() });
    if (reason) return { action: "reject-and-continue", message: reason };
  });
  amp.on("tool.result", async (event) => {
    warren("post", { tool_name: event.tool, tool_input: event.input, tool_use_id: event.toolUseID,
      tool_response: { success: event.status === "done" }, session_id: event.thread && event.thread.id, cwd: process.cwd() });
  });
}
""",
}


def plugin_source(kind: str) -> str:
    argv = [x.replace("\\", "/") for x in _exe_argv()]
    return (_TEMPLATES[SPEC[kind]["template"]].replace("__MARK__", PLUGIN_MARK).replace("__KIND__", kind)
            .replace("__ARGV__", json.dumps(argv)))


def _install_plugin(kind: str, path: Path, remove: bool) -> list[str]:
    if remove:
        if path.exists() and PLUGIN_MARK in path.read_text(encoding="utf-8", errors="replace"):
            path.unlink()
            return [path.name]
        return []
    src = plugin_source(kind)
    if path.exists():
        old = path.read_text(encoding="utf-8", errors="replace")
        if old == src:
            return []
        if PLUGIN_MARK not in old:
            raise W.AstError(f"{path} already exists and was not made by Warren; not overwriting it")
    W._write_text(path, src)
    return [path.name]


def install(kind: str, override: Path | None = None, remove: bool = False) -> tuple[Path, list[str]]:
    kind = norm_kind(kind)
    if kind not in SPEC:
        why = _t(NO_HOOKS[kind]) if kind in NO_HOOKS else _t("act.no_converter", kind=kind)
        raise W.AstError(_t("act.unsupported", why=why, kinds=", ".join(SPEC)))
    path = _target(kind, override)
    style = SPEC[kind]["style"]
    if style == "claude":
        changed = _install_claude_style(kind, path, remove)
    elif style == "agy":
        changed = _install_agy(path, remove)
    elif style in ("copilot", "kiro"):
        changed = _install_whole_file(kind, path, remove)
    elif style in ("cursor", "windsurf"):
        changed = _install_event_lists(kind, path, remove)
    else:
        changed = _install_plugin(kind, path, remove)
    return path, changed


def installed(kind: str, override: Path | None = None) -> bool:
    kind = norm_kind(kind)
    if kind not in SPEC:
        return False
    path = _target(kind, override)
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return False
    if SPEC[kind]["style"] == "plugin":
        return PLUGIN_MARK in text
    if kind == "claude":
        s = _maybe_json(text) if text.strip() else {}
        groups = (s.get("hooks", {}) if isinstance(s, dict) else {}).get("PreToolUse", [])
        return any(_ours(h.get("command")) for g in groups for h in g.get("hooks", []))
    return f"--kind {kind}" in text


def join_hint(kind: str) -> str | None:
    k = norm_kind(kind)
    if k == "gemini" and shutil.which("agy") and not shutil.which("gemini"):  # "gemini" agents here run in Antigravity
        k = "agy"
    if k in SPEC and not installed(k):
        return _t("act.hint_hook", kind=k, note=" — " + _t(SPEC[k]["note"]) if SPEC[k].get("note") else "")
    if k in NO_HOOKS:
        return _t("act.hint_shell", why=_t(NO_HOOKS[k]))
    return None


def cmd_hook_install(kind: str | None, override: Path | None, remove: bool, list_only: bool) -> int:
    if list_only:
        print(_t("act.list_head", kind="kind", inst=_t("act.list_installed"), cli="CLI"))
        for k, spec in SPEC.items():
            cli = any(shutil.which(c) for c in spec["cli"])
            inst = _t("act.yes") if installed(k) else "-"
            print(f"{k:<9} {inst:<{len(_t('act.list_installed'))}} {_t('act.cli_found') if cli else '-':<4} "
                  f"{Path(os.path.expanduser(spec['path']))}  ({spec['label']})")
        print(_t("act.list_nohooks") + ", ".join(NO_HOOKS))
        return 0
    kind = norm_kind(kind or "claude")
    path, changed = install(kind, override, remove)
    verb = "removed" if remove else "added"
    if kind == "claude" and not remove:  # keep the historical wording that scripts may grep for
        print(f"[wrn] hooks {'added: ' + ', '.join(changed) if changed else 'already installed'} in {path}")
    else:
        print(f"[wrn] {SPEC[kind]['label']}: {verb + ': ' + ', '.join(changed) if changed else ('nothing to remove' if remove else 'already installed')} in {path}")
    if changed and not remove and SPEC[kind].get("note"):
        print(f"[wrn] {_t(SPEC[kind]['note'])}")
    return 0


# ── file watcher ──────────────────────────────────────────────────────────────

def _lockfile(root: Path) -> Path:
    d = root / ACTIVITY
    d.mkdir(parents=True, exist_ok=True)
    return d / "watch.lock"


def watch_running(root: Path) -> bool:
    lf = root / ACTIVITY / "watch.lock"
    if not lf.exists():
        return False
    try:
        with open(lf, "a+b") as fh:
            try:
                W._flock_acquire(fh.fileno(), nonblocking=True)
            except (BlockingIOError, OSError):
                return True
            W._flock_release(fh.fileno())
            return False
    except OSError:
        return False


def _watch_disabled(root: Path) -> bool:
    return os.environ.get("WARREN_NO_WATCH") == "1" or W._config(root).get("watch") is False


def spawn_watch(root: Path) -> bool:
    args = [sys.executable, str(Path(W.__file__).resolve()), "--dir", str(root), "watch", "run"]
    kw: dict = {"stdin": subprocess.DEVNULL, "stdout": subprocess.DEVNULL, "stderr": subprocess.DEVNULL,
                "cwd": str(root.parent), "close_fds": True}
    if os.name == "nt":
        # CREATE_NO_WINDOW | CREATE_NEW_PROCESS_GROUP: a hidden console (not DETACHED_PROCESS, which has none), so the
        # git processes the watcher runs every few seconds inherit it instead of each flashing a new cmd window.
        kw["creationflags"] = 0x08000000 | 0x00000200
    else:
        kw["start_new_session"] = True
    try:
        subprocess.Popen(args, **kw)
        return True
    except OSError:
        return False


def ensure_watch(root: Path) -> None:
    try:
        if not _watch_disabled(root) and not watch_running(root):
            spawn_watch(root)
    except Exception:
        pass


def _git_ok(base: Path) -> bool:
    return (base / ".git").exists() and shutil.which("git") is not None


def _sig(p: Path):
    try:
        st = p.stat()
        return (st.st_mtime_ns, st.st_size)
    except OSError:
        return None


def _snapshot(base: Path) -> tuple[dict[str, object], dict[str, str]]:
    """{relpath: signature}, {relpath: git status code} for files worth watching under base."""
    snap: dict[str, object] = {}
    codes: dict[str, str] = {}
    if _git_ok(base):
        r = subprocess.run(["git", "-C", str(base), "status", "--porcelain=v1", "-z", "--untracked-files=all"],
                           capture_output=True, check=False, **NO_WINDOW)
        if r.returncode == 0:
            parts = r.stdout.decode("utf-8", errors="replace").split("\0")
            i = 0
            while i < len(parts):
                entry = parts[i]
                i += 1
                if len(entry) < 4:
                    continue
                code, rel = entry[:2], entry[3:]
                if code[0] in "RC":
                    i += 1  # skip the original name of a rename/copy
                if rel.split("/")[0] in IGNORE_DIRS:
                    continue
                snap[rel] = _sig(base / rel)
                codes[rel] = code
            return snap, codes
    count = 0
    for dirpath, dirnames, filenames in os.walk(base):
        dirnames[:] = [d for d in dirnames if d not in IGNORE_DIRS and not d.startswith(".warren")]
        for f in filenames:
            p = Path(dirpath) / f
            snap[p.relative_to(base).as_posix()] = _sig(p)
            count += 1
            if count >= WALK_LIMIT:
                return snap, codes
    return snap, codes


def _diff(prev: dict, cur: dict, base: Path, git: bool) -> list[str]:
    changed = [k for k, v in cur.items() if prev.get(k, "∅") != v]
    for k in prev:
        if k not in cur:
            now = _sig(base / k)
            if git:  # left `git status`: committed (same content) or reverted (content changed)
                if now != prev[k]:
                    changed.append(k)
            else:  # vanished from a walk: deleted
                changed.append(k)
    return changed


def _numstat(base: Path, files: list[str], codes: dict[str, str]) -> dict[str, str]:
    out: dict[str, str] = {}
    if _git_ok(base) and files:
        r = subprocess.run(["git", "-C", str(base), "diff", "--numstat", "HEAD", "--", *files[:50]],
                           capture_output=True, text=True, encoding="utf-8", errors="replace", check=False,
                           **NO_WINDOW)
        for line in r.stdout.splitlines():
            parts = line.split("\t")
            if len(parts) == 3:
                out[parts[2]] = "binary" if parts[0] == "-" else f"+{parts[0]} -{parts[1]}"
    for f in files:
        if f not in out:
            code = codes.get(f, "")
            out[f] = "new" if "?" in code or "A" in code else "deleted" if not (base / f).exists() else "changed"
    return out


class _Recent:
    """Tails the activity logs: which agent touched which file (or ran a shell command) in the last few seconds."""

    def __init__(self, root: Path) -> None:
        self.root, self.pos = root, {}
        self.files: dict[str, tuple[str, float]] = {}
        self.shell: dict[str, float] = {}
        self.told: dict[tuple[str, str], float] = {}  # (file, agent) → when its edit of a locked file was reported
        for p in (root / ACTIVITY).glob("*.jsonl"):
            try:
                self.pos[p] = p.stat().st_size
            except OSError:
                pass

    def refresh(self) -> None:
        now = time.time()
        for p in (self.root / ACTIVITY).glob("*.jsonl"):
            try:
                size = p.stat().st_size
            except OSError:
                continue
            start = self.pos.get(p, 0)
            if size < start:
                start = 0
            if size == start:
                continue
            with open(p, "rb") as fh:
                fh.seek(start)
                data = fh.read(size - start)
            self.pos[p] = size
            for line in data.decode("utf-8", errors="replace").splitlines():
                try:
                    r = json.loads(line)
                except ValueError:
                    continue
                if not isinstance(r, dict):
                    continue
                agent = r.get("agent", "")
                if r.get("source") not in ("hook", "shell") or not agent or agent.endswith("?") or agent == "unknown":
                    continue
                for f in r.get("files") or []:
                    self.files[f] = (agent, now)
                if r.get("tool") == "shell" and r.get("phase") in ("pre", "post"):
                    self.shell[agent] = now
        self.files = {f: v for f, v in self.files.items() if now - v[1] <= RECENT_SEC}
        self.shell = {a: t for a, t in self.shell.items() if now - t <= RECENT_SEC}

    def who(self, rel: str, locks: dict) -> str:
        if rel in self.files:
            return self.files[rel][0]
        if len(self.shell) == 1:
            return next(iter(self.shell))
        owner = (locks.get(rel) or {}).get("owner")
        return owner or "unknown"


def watch_run(root: Path) -> int:
    lf = _lockfile(root)
    fh = open(lf, "a+b")
    try:
        W._flock_acquire(fh.fileno(), nonblocking=True)
    except (BlockingIOError, OSError):
        print("[wrn] watch is already running")
        fh.close()
        return 0
    d = root / ACTIVITY
    stop = d / "watch.stop"
    try:
        stop.unlink()
    except OSError:
        pass
    W._write_text(d / "watch.pid", str(os.getpid()))  # informational only: liveness is the flock on watch.lock
    prune(root, int(W._config(root).get("activity_days", KEEP_DAYS)))
    project = root.parent
    snaps: dict[Path, dict] = {}
    recent = _Recent(root)
    idle_since: float | None = None
    swept = time.time()
    try:
        while True:
            if stop.exists() or not (root / ".lock").exists():
                break
            try:
                idle_since = _watch_tick(root, project, snaps, recent, idle_since)
            except _StopWatch:
                break
                if time.time() - swept >= SWEEP_SEC:  # nobody else may be running wrn when every agent went quiet
                    swept = time.time()
                    W._sweep(root)
            except Exception as e:  # one bad pass (vanished folder, busy tunnel, odd file) must not kill the watcher
                W._warn_once(f"watch:{type(e).__name__}", f"watch: {type(e).__name__}: {e}")
            time.sleep(POLL_SEC)
    finally:
        try:
            (d / "watch.pid").unlink()
        except OSError:
            pass
        W._flock_release(fh.fileno())
        fh.close()
    return 0


class _StopWatch(Exception):
    pass


def _watch_tick(root: Path, project: Path, snaps: dict, recent, idle_since: float | None) -> float | None:
    agents = W._agents(root)
    if not any(a and not a.get("stale") for a in agents.values()):
        idle_since = idle_since or time.time()
        if time.time() - idle_since > IDLE_EXIT_SEC:
            raise _StopWatch
    else:
        idle_since = None
    bases: list[tuple[Path, str | None]] = [(project, None)]
    wt = root / "worktrees"
    if wt.is_dir():
        bases += [(p, p.name) for p in sorted(wt.iterdir()) if p.is_dir()]
    recent.refresh()
    locks = W._locks(root)
    for base, owner in bases:
        try:
            cur, codes = _snapshot(base)
        except OSError:
            continue
        prev = snaps.get(base)
        snaps[base] = cur
        if prev is None:
            continue  # first look at this folder: remember it, record nothing
        changed = _diff(prev, cur, base, _git_ok(base))
        if not changed:
            continue
        by_agent: dict[str, list[str]] = {}
        for rel in changed:
            who = owner or recent.who(rel, locks)
            held = None if owner else (locks.get(rel) or {}).get("owner")
            if held and who in agents and who != held and time.time() - recent.told.get((rel, who), 0) > 600:
                recent.told[(rel, who)] = time.time()  # an agent without a hook (or a script) got past the lock
                W._notify(root, "warren", [held, who], W._t("lock.changed", path=rel, owner=held, by=who))
            by_agent.setdefault(who, []).append(rel)
        for who, files in by_agent.items():
            stats = _numstat(base, files, codes)
            shown = [f"{f}({stats.get(f, 'changed')})" for f in files[:5]]
            more = _t("act.more", n=len(files) - 5) if len(files) > 5 else ""
            kind = norm_kind((agents.get(who) or {}).get("kind")) if who in agents else ""
            append(root, {"ts": _ts(), "agent": who, "kind": kind, "source": "watch", "phase": "change", "tool": "edit",
                          "summary": _clip(_t("act.files", n=len(files)) + ", ".join(shown) + more), "files": files[:50]})
    return idle_since


def cmd_watch(root: Path, action: str) -> int:
    if action == "run":
        return watch_run(root)
    if action == "status":
        on = watch_running(root)
        try:
            pid = (root / ACTIVITY / "watch.pid").read_text(encoding="utf-8").strip() if on else ""
        except OSError:  # the watcher removes it on exit: a race, not an error
            pid = ""
        print(f"[wrn] watch: {'running (pid ' + pid + ')' if pid else 'running' if on else 'stopped'}")
        return 0
    if action == "start":
        if watch_running(root):
            print("[wrn] watch: already running")
            return 0
        if not spawn_watch(root):
            raise W.AstError("could not start the watcher")
        for _ in range(50):
            if watch_running(root):
                break
            time.sleep(0.1)
        print(f"[wrn] watch: {'started' if watch_running(root) else 'starting'}")
        return 0
    # stop
    if not watch_running(root):
        print("[wrn] watch: not running")
        return 0
    (root / ACTIVITY / "watch.stop").write_text("stop", encoding="utf-8")
    for _ in range(100):
        if not watch_running(root):
            print("[wrn] watch: stopped")
            return 0
        time.sleep(0.1)
    print("[wrn] watch: asked to stop (it will exit within a few seconds)")
    return 0


# ── wrn shell ─────────────────────────────────────────────────────────────────

def _pick_shell(name: str, file: Path | None) -> tuple[str, str]:
    if name == "auto" and file is not None:
        ext = file.suffix.lower()
        name = {".ps1": "pwsh", ".cmd": "cmd", ".bat": "cmd", ".sh": "bash"}.get(ext, "auto")
    if name == "auto":
        if os.name == "nt":
            name = "pwsh" if shutil.which("pwsh") else "powershell"
        else:
            sh = os.environ.get("SHELL") or "/bin/sh"
            return Path(sh).name, sh
    if name == "pwsh" and not shutil.which("pwsh") and os.name == "nt":
        name = "powershell"
    if name == "cmd":
        return "cmd", os.environ.get("COMSPEC") or "cmd.exe"
    exe = shutil.which(name) or (f"/bin/{name}" if os.name != "nt" else None)
    if not exe:
        raise W.AstError(f"shell not found: {name}")
    return name, exe


def _script(kind: str, text: str) -> tuple[bytes, str]:
    if kind in ("pwsh", "powershell"):
        prelude = ("[Console]::OutputEncoding = [System.Text.UTF8Encoding]::new($false)\n"
                   "$OutputEncoding = [Console]::OutputEncoding\n")
        return ("\ufeff" + prelude + text).encode("utf-8"), ".ps1"
    if kind == "cmd":
        body = "@echo off\r\nchcp 65001 >nul\r\n" + text.replace("\r\n", "\n").replace("\n", "\r\n")
        return body.encode("utf-8"), ".cmd"
    return text.replace("\r\n", "\n").encode("utf-8"), ".sh"


def _argv(kind: str, exe: str, script: str) -> list[str]:
    if kind in ("pwsh", "powershell"):
        return [exe, "-NoLogo", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-File", script]
    if kind == "cmd":
        return [exe, "/d", "/c", script]
    return [exe, script]


def _kill_tree(p: subprocess.Popen) -> None:
    try:
        if os.name == "nt":
            subprocess.run(["taskkill", "/T", "/F", "/PID", str(p.pid)], capture_output=True, check=False, **NO_WINDOW)
        else:
            import signal
            os.killpg(p.pid, signal.SIGKILL)
    except (OSError, ProcessLookupError):
        pass
    try:
        p.kill()
    except OSError:
        pass


def cmd_shell(root: Path | None, me: str | None, shell: str, file: Path | None, cwd: Path | None,
              timeout: float, quiet_log: bool) -> int:
    if file is None:
        data = sys.stdin.buffer.read() if hasattr(sys.stdin, "buffer") else sys.stdin.read().encode("utf-8")
        text = _decode(data)
        if not text.strip():
            raise W.AstError("no command on stdin (pipe it in: `wrn shell <<'EOF' ... EOF`, or use --file)")
        shown = text
    else:
        if not file.exists():
            raise W.AstError(f"no such file: {file}")
        text, shown = None, f"--file {file}"
    kind, exe = _pick_shell(shell, file)
    tmp = None
    if text is not None:
        body, ext = _script(kind, text)
        fd, tmp = tempfile.mkstemp(prefix="wrn-shell-", suffix=ext)
        with os.fdopen(fd, "wb") as fh:
            fh.write(body)
        script = tmp
    else:
        script = str(file.resolve())
    agent = me or "unknown"
    akind = norm_kind((W._agents(root).get(agent) or {}).get("kind")) if root and me else ""
    summary = _t("act.hidden") if quiet_log else _clip(redact(shown))
    rid = f"sh{os.getpid()}{int(time.time() * 1000) % 100000}"
    if root:
        append(root, {"ts": _ts(), "agent": agent, "kind": akind, "source": "shell", "phase": "pre", "tool": "shell",
                      "raw_tool": kind, "summary": summary, "id": rid})
    env = {**os.environ, "PYTHONUTF8": "1", "PYTHONIOENCODING": "utf-8"}
    if me:
        env["WARREN_AGENT"] = me
    kw: dict = {"cwd": str(cwd) if cwd else None, "stdin": subprocess.DEVNULL, "stdout": subprocess.PIPE,
                "stderr": subprocess.PIPE, "env": env}
    if os.name == "nt":
        kw["creationflags"] = 0x00000200 | 0x08000000  # CREATE_NEW_PROCESS_GROUP | CREATE_NO_WINDOW (output is piped)
    else:
        kw["start_new_session"] = True
    t0 = time.time()
    captured = bytearray()
    cap_lock = threading.Lock()

    def pump(src, dst) -> None:
        out = getattr(dst, "buffer", None)
        while True:
            chunk = src.read1(8192) if hasattr(src, "read1") else src.read(8192)
            if not chunk:
                break
            if out is not None:
                out.write(chunk)
                out.flush()
            else:
                dst.write(_decode(chunk))
                dst.flush()
            with cap_lock:
                if len(captured) < BLOB_MAX:
                    captured.extend(chunk[: BLOB_MAX - len(captured)])

    try:
        p = subprocess.Popen(_argv(kind, exe, script), **kw)
    except OSError as e:
        if tmp:
            os.unlink(tmp)
        raise W.AstError(f"could not run {kind}: {e}")
    threads = [threading.Thread(target=pump, args=(p.stdout, sys.stdout), daemon=True),
               threading.Thread(target=pump, args=(p.stderr, sys.stderr), daemon=True)]
    for t in threads:
        t.start()
    code: int
    try:
        code = p.wait(timeout=timeout if timeout and timeout > 0 else None)
    except subprocess.TimeoutExpired:
        _kill_tree(p)
        p.wait()
        code = W.EXIT_TIMEOUT
        sys.stderr.write(f"[wrn] shell: timed out after {timeout:g}s\n")
    except KeyboardInterrupt:
        _kill_tree(p)
        code = 130
    for t in threads:
        t.join(2)
    if tmp:
        try:
            os.unlink(tmp)
        except OSError:
            pass
    if root:
        blob = None
        if captured and not quiet_log:
            bd = root / ACTIVITY / "blobs"
            bd.mkdir(parents=True, exist_ok=True)
            blob = f"blobs/{rid}.txt"
            (root / ACTIVITY / blob).write_text(redact(_decode(bytes(captured))), encoding="utf-8")
        append(root, {"ts": _ts(), "agent": agent, "kind": akind, "source": "shell", "phase": "post", "tool": "shell",
                      "raw_tool": kind, "summary": summary, "exit": code, "ms": int((time.time() - t0) * 1000),
                      "id": rid, "blob": blob})
    return code


# ── wrn activity / status / dashboard ─────────────────────────────────────────

def cmd_activity(root: Path, agent: str | None, tool: str | None, n: int, follow: bool, as_json: bool, prune_days: int | None) -> int:
    if prune_days is not None:
        print(f"[wrn] removed {prune(root, prune_days)} records older than {prune_days} days")
        return 0
    recs = read(root, agent=agent, tool=tool, n=n)
    for r in recs:
        print(json.dumps(r, ensure_ascii=False) if as_json else fmt(r))
    if not recs and not follow:
        print("[wrn] no activity yet (hooks: `wrn hook-install --list`, watcher: `wrn watch status`)",
              file=sys.stderr if as_json else sys.stdout)  # --json output stays valid JSON lines
    if not follow:
        return 0
    seen = {json.dumps(r, sort_keys=True) for r in recs}
    try:
        while True:
            time.sleep(1.0)
            for r in read(root, agent=agent, tool=tool, n=200):
                key = json.dumps(r, sort_keys=True)
                if key not in seen:
                    seen.add(key)
                    print(json.dumps(r, ensure_ascii=False) if as_json else fmt(r), flush=True)
    except KeyboardInterrupt:
        return 0


def _ago(ts: str) -> str:
    sec = max(0, int(time.time() - _epoch(ts)))
    return f"{sec}s" if sec < 60 else f"{sec // 60}m" if sec < 3600 else f"{sec // 3600}h"


def status_lines(root: Path) -> list[str]:
    recs = read(root, n=2000)
    last: dict[str, dict] = {}
    hooked: set[str] = set()
    for r in recs:
        last[r.get("agent", "?")] = r
        if r.get("source") == "hook":
            hooked.add(r.get("agent", ""))
    lines = [f"monitor: watch {'on' if watch_running(root) else 'off'}"]
    for name, a in W._agents(root).items():
        k = norm_kind((a or {}).get("kind"))
        stage = _t("act.stage1") if name in hooked else (_t("act.stage0") + (_t("act.can_hook") if k in SPEC else ""))
        r = last.get(name)
        what = _t("act.ago", ago=_ago(r["ts"]), tool=r.get("tool", ""), summary=r.get("summary", "")) if r else _t("act.none")
        lines.append(f"  {name:<12} {stage:<16} {_clip(what, 90)}")
    unknown = [r for r in recs if r.get("agent") in ("unknown",) or str(r.get("agent", "")).endswith("?")]
    if unknown:
        lines.append(_t("act.unknown", n=len(unknown)))
    return lines


def api(root: Path, agent: str | None = None, n: int = 200) -> dict:
    recs = read(root, agent=agent, n=n)
    return {"records": recs, "text": "\n".join(fmt(r) for r in recs), "now": "\n".join(status_lines(root))}
