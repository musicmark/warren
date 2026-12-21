#!/usr/bin/env python3
"""`wrn helper`: a read-only LLM helper agent that joins a Warren tunnel.

The helper talks to any OpenAI-compatible chat-completions endpoint (default: NVIDIA NIM,
https://integrate.api.nvidia.com/v1) using only the standard library (urllib).

It is deliberately limited to *assisting*:
  1. Its tools are read-only (list/read/search files) plus a whitelisted subset of `wrn`
     (status, send, answer, task list/show, ...). No file writes, no arbitrary shell.
  2. Paths outside the workspace and sensitive files (.env, *.key, helper.env, ...) are refused.
  3. It joins as `--kind helper`, so the Warren engine itself also refuses task claim/add/update,
     locks, worktrees and debate open/agree/object for it.

Configuration (first match wins for each setting):
  1. command-line flags (`--model`, `--base-url`, `--name`, `--role`)
  2. process environment: WARREN_HELPER_* (generic) or NVIDIA_* (legacy names, still supported)
  3. ONE helper.env file, the first that exists of:
       --env-file PATH  >  $WARREN_HELPER_ENV  >  user config dir (see `user_config_path()`)
       >  helper.env next to this script (legacy installs)
Privacy: whatever the helper reads (tunnel messages, project files it opens) is sent to the configured API.
Secrets-looking files (.env, *.key, helper.env, id_rsa, ...) are refused by its read tools for that reason.
A project's own .env is never read: an untrusted repository must not be able to redirect the key.
The API key is never printed or logged; `wrn helper --config` only says whether it is set and where from.
"""

from __future__ import annotations

import json
import os
import random
import re
import signal
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any, Mapping

# Windows: start console children (git, taskkill, python) without a console window of their own.
# Without this, a process that has no visible console (the background watcher, hooks run by a GUI app)
# makes Windows pop up a new cmd window for every child, which flashes on screen.
NO_WINDOW: dict = {"creationflags": 0x08000000} if os.name == "nt" else {}  # CREATE_NO_WINDOW

GLOBAL_DIR = Path(__file__).resolve().parent
GLOBAL_ENV_PATH = GLOBAL_DIR / "helper.env"  # legacy location (next to the installed script)

DEFAULT_BASE_URL = "https://integrate.api.nvidia.com/v1"
DEFAULT_MODEL = "nvidia/nemotron-3-ultra-550b-a55b"
DEFAULT_NAME = "nvidia"
DEFAULT_ROLE = "read-only helper (analysis, review, Q&A)"
DEFAULT_TIMEOUT = 120.0
DEFAULT_RETRIES = 3
DEFAULT_MAX_STEPS = 12
RETRY_HTTP_CODES = {408, 409, 425, 429, 500, 502, 503, 504}
MAX_BACKOFF = 30.0
MAX_ERROR_BODY = 500

# setting -> environment names, most preferred first (generic alias, then NVIDIA / legacy names)
SETTING_KEYS: dict[str, tuple[str, ...]] = {
    "api_key": ("WARREN_HELPER_API_KEY", "NVIDIA_API_KEY"),
    "model": ("WARREN_HELPER_MODEL", "NVIDIA_MODEL"),
    "base_url": ("WARREN_HELPER_BASE_URL", "NVIDIA_BASE_URL"),
    "max_steps": ("WARREN_HELPER_MAX_STEPS", "NVIDIA_MAX_STEPS"),
    "timeout": ("WARREN_HELPER_TIMEOUT",),
    "retries": ("WARREN_HELPER_RETRIES",),
    "allow_http": ("WARREN_HELPER_ALLOW_HTTP",),
    "name": ("WARREN_HELPER_NAME", "WARREN_AGENT_NAME", "AST_HELPER_NAME", "AST_AGENT_NAME"),
    "role": ("WARREN_HELPER_ROLE", "WARREN_AGENT_ROLE", "AST_HELPER_ROLE", "AST_AGENT_ROLE"),
}
PLACEHOLDER_RE = re.compile(r"여기에|your[-_ ]?(api[-_ ]?)?key|<[^>]*>|^nvapi-$|^sk-$|\.\.\.|xxxx", re.IGNORECASE)
LOOPBACK_HOSTS = {"localhost", "127.0.0.1", "::1", "[::1]"}

HEADER_RE = re.compile(
    r"^──\s+#(\d+)\s+\[([^\]]+)\]\s+(\S+)\s+→\s+(\S+)",
    re.MULTILINE,
)

IGNORE_DIRS = {".git", "__pycache__", "node_modules", ".venv", "venv", ".aws", ".ssh"}
SENSITIVE_NAME_RE = re.compile(
    r"(?:^|/)(?:"
    r"\.env(?:\..*)?|.*\.env|helper\.env|"
    r"\.npmrc|\.pypirc|\.netrc|\.git-credentials|"
    r"id_(?:rsa|ed25519|ecdsa|dsa)(?:\..*)?|"
    r".*\.(?:key|pem|p12|pfx|kdbx|jks)|"
    r".*secret.*|.*credential.*|"
    r"\.aws(?:/.*)?|\.ssh(?:/.*)?|"
    r"\.(?:warren|ast)/mail(?:/.*)?|\.(?:warren|ast)/transcript\.md"
    r")$",
    re.IGNORECASE,
)
FORBIDDEN_AST_FLAGS = ("--from", "--for", "--me", "--sender", "--dir", "--file")
MAX_TOOL_OUTPUT_CHARS = 12000

# (command,) or (command, subcommand) the wrn_cmd tool may run
ALLOWED_AST_SIMPLE = {
    "status",
    "agents",
    "log",
    "decisions",
    "progress-log",
    "check",
    "rule",
    "forum",
    "thread",
    "send",
    "answer",
    "progress",
}
ALLOWED_AST_SUB = {
    "task": {"list", "show"},
    "review": {"list", "show"},
    "debate": {"list", "show", "say"},
    "poll": {"list", "show", "vote"},
    "lock": {"list"},
    "worktree": {"list"},
    "graph": {"stats", "search", "callers", "callees", "impact", "source", "changes", "conflicts"},
}

ENV_TEMPLATE = """# Warren helper (`wrn helper`) configuration.
# Keep this file private: it holds an API key. Never commit it.
#
# Any OpenAI-compatible chat-completions endpoint works. NVIDIA NIM is the default;
# get a key at https://build.nvidia.com (it starts with nvapi-).
# The NVIDIA_* names below are also accepted as WARREN_HELPER_API_KEY / _MODEL / _BASE_URL.
NVIDIA_API_KEY=
NVIDIA_MODEL=nvidia/nemotron-3-ultra-550b-a55b
NVIDIA_BASE_URL=https://integrate.api.nvidia.com/v1

# Other endpoints, for example:
#   WARREN_HELPER_BASE_URL=https://api.openai.com/v1
#   WARREN_HELPER_BASE_URL=http://127.0.0.1:11434/v1   (local Ollama; no key needed on loopback)

# Name and role the helper joins the tunnel with.
WARREN_HELPER_NAME=nvidia
WARREN_HELPER_ROLE=read-only helper (analysis, review, Q&A)

# Network behaviour (seconds / count).
# WARREN_HELPER_TIMEOUT=120
# WARREN_HELPER_RETRIES=3
"""


class HelperError(RuntimeError):
    """A user-facing helper failure (bad config, endpoint error). Its text never contains the key."""


HELPER_TOOLS: list[dict[str, Any]] = [
    {
        "type": "function",
        "function": {
            "name": "list_files",
            "description": "List files and folders in the project workspace (read-only).",
            "parameters": {
                "type": "object",
                "properties": {
                    "path": {"type": "string", "description": "path relative to the workspace (default '.')"},
                    "max_depth": {"type": "integer", "description": "maximum depth (default 3)"},
                },
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "read_file",
            "description": "Read a text file in the project workspace, with line numbers (read-only).",
            "parameters": {
                "type": "object",
                "properties": {
                    "path": {"type": "string", "description": "file path relative to the workspace"},
                    "start_line": {"type": "integer", "description": "first line, 1-based (default 1)"},
                    "end_line": {"type": "integer", "description": "last line, inclusive (default start+299)"},
                },
                "required": ["path"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "search_text",
            "description": "Search text files in the project workspace for a string or regular expression.",
            "parameters": {
                "type": "object",
                "properties": {
                    "pattern": {"type": "string", "description": "string or regular expression"},
                    "path": {"type": "string", "description": "path inside the workspace (default '.')"},
                },
                "required": ["pattern"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "wrn_cmd",
            "description": (
                "Run an allowed read/communication `wrn` command. Allowed: status, agents, log, decisions, "
                "progress-log, check, rule, forum, thread, send, answer, progress, task list/show, "
                "review list/show, debate list/show/say, poll list/show/vote, lock list, worktree list, "
                "graph stats/search/callers/callees/impact/source/changes/conflicts. "
                "Editing files, claiming tasks, debate open/agree/object and `wrn wait` are refused."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "args": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": "arguments after `wrn`, e.g. ['status'] or ['task', 'list']",
                    }
                },
                "required": ["args"],
            },
        },
    },
]


# ---------------------------------------------------------------- configuration


def _parse_env_file(path: Path) -> dict[str, str]:
    values: dict[str, str] = {}
    if not path.is_file():
        return values
    for raw_line in path.read_text(encoding="utf-8-sig", errors="replace").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, val = line.split("=", 1)
        key = key.strip()
        if key.startswith("export "):
            key = key[len("export "):].strip()
        val = val.strip()
        if len(val) >= 2 and val[0] == val[-1] and val[0] in "\"'":
            val = val[1:-1]
        elif " #" in val:  # inline comment on an unquoted value
            val = val.split(" #", 1)[0].rstrip()
        if key:
            values[key] = val
    return values


def user_config_path(environ: Mapping[str, str] | None = None) -> Path:
    """Per-user helper.env: %APPDATA%\\warren\\helper.env on Windows, else $XDG_CONFIG_HOME/warren/helper.env."""
    env = os.environ if environ is None else environ
    if os.name == "nt" and env.get("APPDATA"):
        return Path(env["APPDATA"]) / "warren" / "helper.env"
    base = env.get("XDG_CONFIG_HOME") or str(Path.home() / ".config")
    return Path(base) / "warren" / "helper.env"


def env_file_candidates(env_file: str | None = None, environ: Mapping[str, str] | None = None) -> list[tuple[Path, str]]:
    """helper.env locations in search order, each with a label saying why it is searched."""
    env = os.environ if environ is None else environ
    out: list[tuple[Path, str]] = []
    if env_file:
        out.append((Path(env_file).expanduser(), "--env-file"))
    if env.get("WARREN_HELPER_ENV"):
        out.append((Path(env["WARREN_HELPER_ENV"]).expanduser(), "$WARREN_HELPER_ENV"))
    out.append((user_config_path(env), "user config"))
    out.append((GLOBAL_ENV_PATH, "next to warren_helper.py (legacy)"))
    return out


def find_env_file(env_file: str | None = None, environ: Mapping[str, str] | None = None) -> Path | None:
    if env_file and not Path(env_file).expanduser().is_file():
        raise HelperError(f"--env-file not found: {env_file}")
    for path, _label in env_file_candidates(env_file, environ):
        if path.is_file():
            return path
    return None


def _is_placeholder(key: str) -> bool:
    return bool(PLACEHOLDER_RE.search(key))


def _is_loopback(url: str) -> bool:
    host = (urllib.parse.urlsplit(url).hostname or "").lower()
    return host in LOOPBACK_HOSTS or host.startswith("127.")


def _to_number(raw: Any, kind: type, default: float, lo: float, hi: float, label: str) -> Any:
    if raw is None or str(raw).strip() == "":
        return kind(default)
    try:
        val = kind(str(raw).strip())
    except ValueError:
        raise HelperError(f"{label} must be a number, got {raw!r}") from None
    return kind(max(lo, min(hi, val)))


def load_helper_config(
    workspace: Path | None = None,
    overrides: Mapping[str, Any] | None = None,
    *,
    env_file: str | None = None,
    environ: Mapping[str, str] | None = None,
) -> dict[str, Any]:
    """Merge CLI overrides > process environment > one helper.env file > defaults.

    `workspace` is accepted for backward compatibility and deliberately unused: a project's .env is
    never read, so an untrusted repository cannot point the key at its own base URL.
    """
    _ = workspace
    env = os.environ if environ is None else environ
    path = find_env_file(env_file, env)
    file_vals = _parse_env_file(path) if path else {}
    ov = {k: v for k, v in (overrides or {}).items() if v not in (None, "")}

    sources: dict[str, str] = {}

    def pick(setting: str) -> str | None:
        if setting in ov:
            sources[setting] = "command line"
            return str(ov[setting]).strip()
        for label, vals in (("environment", env), (str(path), file_vals)):
            for k in SETTING_KEYS[setting]:
                v = vals.get(k)
                if v is not None and str(v).strip():
                    sources[setting] = f"{label} ({k})"
                    return str(v).strip()
        return None

    base_url = (pick("base_url") or DEFAULT_BASE_URL).rstrip("/")
    api_key = pick("api_key") or ""
    if api_key and _is_placeholder(api_key):
        api_key = ""
        sources["api_key"] = sources.get("api_key", "") + " [placeholder ignored]"
    allow_http = (pick("allow_http") or "").lower() in ("1", "true", "yes", "on")
    return {
        "api_key": api_key,
        "api_key_source": sources.get("api_key", ""),
        "model": pick("model") or DEFAULT_MODEL,
        "base_url": base_url,
        "agent_name": pick("name") or DEFAULT_NAME,
        "agent_role": pick("role") or DEFAULT_ROLE,
        "max_steps": _to_number(pick("max_steps"), int, DEFAULT_MAX_STEPS, 1, 30, "max steps"),
        "timeout": _to_number(pick("timeout"), float, DEFAULT_TIMEOUT, 1, 3600, "WARREN_HELPER_TIMEOUT"),
        "retries": _to_number(pick("retries"), int, DEFAULT_RETRIES, 0, 10, "WARREN_HELPER_RETRIES"),
        "backoff": 1.0,
        "allow_http": allow_http,
        "env_file": str(path) if path else "",
        "sources": sources,
    }


def validate_config(cfg: Mapping[str, Any]) -> None:
    """Refuse configurations that cannot work or would leak the key."""
    url = cfg["base_url"]
    parts = urllib.parse.urlsplit(url)
    if parts.scheme not in ("http", "https") or not parts.hostname:
        raise HelperError(f"base URL must look like https://host/v1, got {url!r}")
    if parts.scheme == "http" and not _is_loopback(url) and not cfg.get("allow_http"):
        raise HelperError(
            f"refusing to send the API key over plain http to {parts.hostname}; use https, a loopback address, "
            "or set WARREN_HELPER_ALLOW_HTTP=1 if you really mean it"
        )
    if not cfg["api_key"] and not _is_loopback(url):
        raise HelperError(missing_key_message(cfg))


def missing_key_message(cfg: Mapping[str, Any] | None = None) -> str:
    lines = ["no API key for `wrn helper`."]
    if cfg and "placeholder" in cfg.get("api_key_source", ""):
        lines[0] = f"the API key in {cfg['api_key_source'].split(' [')[0]} is still a placeholder."
    lines += [
        "Set one of these (first match wins):",
        "  - environment: WARREN_HELPER_API_KEY=... (or NVIDIA_API_KEY=...)",
        "  - a helper.env file, searched in this order:",
    ]
    for path, label in env_file_candidates():
        lines.append(f"      {path}  [{label}]")
    lines.append("Create the user-config one with `wrn helper --init`, then put your key in it.")
    lines.append("See helper.env.example for every setting. Check with `wrn helper --config` and `wrn helper --test`.")
    return "\n".join(lines)


# Backward compatible name used by older callers.
def validate_api_key(api_key: str) -> None:
    if not api_key or _is_placeholder(api_key):
        raise HelperError(missing_key_message())


def init_env_file(path: Path | None = None) -> tuple[Path, bool]:
    """Write ENV_TEMPLATE to the user config path unless a file is already there. Returns (path, created)."""
    target = path or user_config_path()
    if target.exists():
        return target, False
    target.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(str(target), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as f:
        f.write(ENV_TEMPLATE)
    return target, True


def _redact(text: str, secret: str) -> str:
    if secret and len(secret) >= 4:
        text = text.replace(secret, "***")
    return re.sub(r"(Bearer\s+)\S+", r"\1***", text)


# ---------------------------------------------------------------- read-only tools


def _truncate(text: str, limit: int = MAX_TOOL_OUTPUT_CHARS) -> str:
    if len(text) <= limit:
        return text
    return text[:limit] + f"\n... (showing {limit} of {len(text)} characters)"


def _resolve_workspace_path(workspace: Path, raw: str | None) -> Path:
    ws = workspace.resolve()
    if not raw or raw == ".":
        return ws
    p = Path(raw)
    if not p.is_absolute():
        p = ws / p
    resolved = p.resolve()
    try:
        resolved.relative_to(ws)
    except ValueError as exc:
        raise PermissionError(f"path outside the workspace: {raw}") from exc
    return resolved


def _is_sensitive(workspace: Path, path: Path) -> bool:
    try:
        rel = path.resolve().relative_to(workspace.resolve()).as_posix()
    except ValueError:
        rel = path.name
    return bool(SENSITIVE_NAME_RE.search(rel))


def _int_arg(args: Mapping[str, Any], key: str, default: int) -> int:
    try:
        return int(args.get(key, default))
    except (TypeError, ValueError):
        return default


def _tool_list_files(workspace: Path, args: dict[str, Any]) -> str:
    try:
        root = _resolve_workspace_path(workspace, args.get("path", "."))
    except PermissionError as exc:
        return f"[refused] {exc}"
    max_depth = max(1, min(6, _int_arg(args, "max_depth", 3)))
    if not root.exists():
        return f"[error] no such path: {args.get('path', '.')}"
    if root.is_file():
        return "[refused] sensitive file" if _is_sensitive(workspace, root) else root.name

    lines: list[str] = []
    base_depth = len(root.parts)
    ws_resolved = workspace.resolve()
    for cur_dir, dirs, files in os.walk(root):
        cur_path = Path(cur_dir)
        depth = len(cur_path.parts) - base_depth
        kept_dirs: list[str] = []
        for d in sorted(dirs):
            if d in IGNORE_DIRS:
                continue
            dp = cur_path / d
            if _is_sensitive(workspace, dp):
                continue
            try:
                dp.resolve().relative_to(ws_resolved)
            except ValueError:
                continue
            kept_dirs.append(d)
        dirs[:] = kept_dirs
        if depth >= max_depth:
            dirs[:] = []
        rel_dir = cur_path.relative_to(root)
        prefix = "" if str(rel_dir) == "." else f"{rel_dir.as_posix()}/"
        for d in dirs:
            lines.append(f"{prefix}{d}/")
        for f in sorted(files):
            fp = cur_path / f
            try:
                fp.resolve().relative_to(ws_resolved)
            except ValueError:
                continue
            if _is_sensitive(workspace, fp):
                continue
            lines.append(f"{prefix}{f}")
        if len(lines) >= 300:
            lines.append("... (stopped at 300 entries)")
            break
    return "\n".join(lines) if lines else "(empty)"


def _tool_read_file(workspace: Path, args: dict[str, Any]) -> str:
    try:
        path = _resolve_workspace_path(workspace, args.get("path"))
    except PermissionError as exc:
        return f"[refused] {exc}"
    if _is_sensitive(workspace, path):
        return f"[refused] sensitive files cannot be read: {path.name}"
    if not path.exists():
        return f"[error] no such file: {args.get('path')}"
    if path.is_dir():
        return f"[error] that is a directory; use list_files: {args.get('path')}"
    start_line = max(1, _int_arg(args, "start_line", 1))
    end_line = max(start_line, _int_arg(args, "end_line", start_line + 299))
    try:
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    except Exception as exc:
        return f"[error] cannot read file: {exc}"
    total = len(lines)
    chunk = lines[start_line - 1 : end_line]
    numbered = [f"{i}: {line}" for i, line in enumerate(chunk, start=start_line)]
    rel = path.relative_to(workspace.resolve()).as_posix()
    header = f"File: {rel} (lines {start_line}-{min(end_line, total)} of {total})\n"
    return _truncate(header + "\n".join(numbered))


def _tool_search_text(workspace: Path, args: dict[str, Any]) -> str:
    pattern = str(args.get("pattern", ""))
    if not pattern:
        return "[error] pattern is empty"
    try:
        root = _resolve_workspace_path(workspace, args.get("path", "."))
    except PermissionError as exc:
        return f"[refused] {exc}"
    if not root.exists():
        return f"[error] no such path: {args.get('path', '.')}"
    try:
        regex = re.compile(pattern)
    except re.error:
        regex = re.compile(re.escape(pattern))

    hits: list[str] = []
    targets: list[Path] = []
    if root.is_file():
        targets = [root]
    else:
        for cur_dir, dirs, files in os.walk(root):
            dirs[:] = [d for d in dirs if d not in IGNORE_DIRS]
            for f in files:
                targets.append(Path(cur_dir) / f)

    ws_resolved = workspace.resolve()
    for fp in targets:
        try:
            fp_resolved = fp.resolve()
            fp_resolved.relative_to(ws_resolved)
        except ValueError:
            continue
        if _is_sensitive(workspace, fp) or _is_sensitive(workspace, fp_resolved):
            continue
        try:
            if fp_resolved.stat().st_size > 2_000_000:
                continue
            text = fp_resolved.read_text(encoding="utf-8", errors="ignore")
        except Exception:
            continue
        rel = fp_resolved.relative_to(ws_resolved).as_posix()
        for lineno, line in enumerate(text.splitlines(), start=1):
            if regex.search(line):
                hits.append(f"{rel}:{lineno}: {line.strip()}")
                if len(hits) >= 100:
                    hits.append("... (stopped at 100 matches)")
                    return _truncate("\n".join(hits))
    return "\n".join(hits) if hits else "(no matches)"


def _run_ast_subprocess(
    root: Path,
    args: list[str],
    agent_name: str,
    timeout: float | None = 60,
    locked: bool = True,
) -> subprocess.CompletedProcess[str]:
    env = os.environ.copy()
    # the child is a Warren command, not an LLM client: it never needs the key
    for k in SETTING_KEYS["api_key"]:
        env.pop(k, None)
    env["PYTHONUTF8"] = "1"
    env["WARREN_AGENT"] = agent_name
    env["WARREN_DIR"] = str(root.resolve())
    if locked:
        env["WARREN_HELPER_LOCKED"] = "1"
    script = GLOBAL_DIR / "warren.py"
    return subprocess.run(
        [sys.executable, str(script), "--dir", str(root.resolve()), *args],
        cwd=str(root.parent),
        text=True,
        encoding="utf-8",
        errors="replace",
        capture_output=True,
        timeout=timeout,
        env=env,
        stdin=subprocess.DEVNULL,
        **NO_WINDOW,
    )


def _validate_wrn_cmd(args: list[str]) -> str | None:
    if not args:
        return "args is empty"
    cmd = args[0]
    if cmd.startswith("-"):
        return "start with a subcommand, not a global option"
    for tok in args[1:]:
        low = tok.lower()
        opt = low.split("=", 1)[0]
        if opt.startswith("--") and opt not in ("--follow", "--status"):
            for flag in FORBIDDEN_AST_FLAGS:
                if opt == flag or (len(opt) >= 3 and flag.startswith(opt)):
                    return f"the helper may not pass `{flag}` itself"
    if cmd in ALLOWED_AST_SIMPLE:
        return None
    if cmd in ALLOWED_AST_SUB:
        if len(args) < 2:
            return f"`wrn {cmd}` needs a subcommand: {sorted(ALLOWED_AST_SUB[cmd])}"
        sub = args[1]
        if sub in ALLOWED_AST_SUB[cmd]:
            return None
        return f"the helper may not run `wrn {cmd} {sub}` (allowed: {sorted(ALLOWED_AST_SUB[cmd])})"
    return f"the helper may not run `wrn {cmd}` (read/communication only)"


def _tool_wrn_cmd(root: Path, args_obj: dict[str, Any], agent_name: str) -> str:
    raw_args = args_obj.get("args")
    if not isinstance(raw_args, list) or not all(isinstance(x, str) for x in raw_args):
        return "[error] args must be an array of strings"
    err = _validate_wrn_cmd(raw_args)
    if err:
        return f"[refused] {err}"
    try:
        proc = _run_ast_subprocess(root, raw_args, agent_name)
    except subprocess.TimeoutExpired:
        return "[error] wrn command timed out (60s)"
    except Exception as exc:
        return f"[error] wrn command failed: {exc}"
    parts = [f"exit_code={proc.returncode}"]
    if proc.stdout.strip():
        parts.append(proc.stdout.strip())
    if proc.stderr.strip():
        parts.append(f"stderr: {proc.stderr.strip()}")
    return _truncate("\n".join(parts))


def _execute_helper_tool(
    root: Path | None,
    workspace: Path,
    name: str,
    args: dict[str, Any],
    agent_name: str,
) -> str:
    if name == "list_files":
        return _tool_list_files(workspace, args)
    if name == "read_file":
        return _tool_read_file(workspace, args)
    if name == "search_text":
        return _tool_search_text(workspace, args)
    if name == "wrn_cmd":
        if root is None:
            return "[error] no active Warren tunnel"
        return _tool_wrn_cmd(root, args, agent_name)
    return f"[refused] tool not available to the helper: {name}"


# ---------------------------------------------------------------- HTTP client


def _sleep(seconds: float) -> None:  # patched in tests
    time.sleep(seconds)


def _retry_delay(cfg: Mapping[str, Any], attempt: int, retry_after: str | None) -> float:
    if retry_after:
        try:
            return max(0.0, min(60.0, float(retry_after)))
        except ValueError:
            pass  # an HTTP date: fall back to exponential backoff
    base = float(cfg.get("backoff", 1.0))
    return min(MAX_BACKOFF, base * (2 ** attempt)) + random.uniform(0, base)


def _call_chat(
    cfg: Mapping[str, Any],
    messages: list[dict[str, Any]],
    tools: list[dict[str, Any]] | None = None,
    temperature: float = 0.4,
    max_tokens: int = 4096,
) -> dict[str, Any]:
    """POST {base_url}/chat/completions and return choices[0].message.

    Retries timeouts, connection errors and HTTP 408/409/425/429/5xx with exponential backoff
    (honouring a numeric Retry-After). Raises HelperError; its text never contains the API key.
    """
    url = f"{cfg['base_url']}/chat/completions"
    host = urllib.parse.urlsplit(url).netloc
    key = cfg.get("api_key") or ""
    payload: dict[str, Any] = {
        "model": cfg["model"],
        "messages": messages,
        "temperature": temperature,
        "max_tokens": max_tokens,
        "stream": False,
    }
    if tools:
        payload["tools"] = tools
        payload["tool_choice"] = "auto"
    data = json.dumps(payload).encode("utf-8")
    headers = {"Content-Type": "application/json", "Accept": "application/json", "User-Agent": "warren-helper"}
    if key:
        headers["Authorization"] = f"Bearer {key}"

    retries = int(cfg.get("retries", DEFAULT_RETRIES))
    timeout = float(cfg.get("timeout", DEFAULT_TIMEOUT))
    last = ""
    for attempt in range(retries + 1):
        req = urllib.request.Request(url, data=data, method="POST", headers=headers)
        retry_after: str | None = None
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                raw = resp.read().decode("utf-8", errors="replace")
        except urllib.error.HTTPError as e:
            try:
                body = e.read().decode("utf-8", errors="replace")
            except Exception:
                body = ""
            body = _redact(body, key)[:MAX_ERROR_BODY]
            if e.code in (401, 403):
                raise HelperError(
                    f"{host} rejected the API key (HTTP {e.code}). Check WARREN_HELPER_API_KEY / NVIDIA_API_KEY "
                    f"(from: {cfg.get('api_key_source') or 'not set'}). {body}".rstrip()
                ) from None
            if e.code == 404:
                raise HelperError(
                    f"HTTP 404 from {url}: wrong base URL or unknown model {cfg['model']!r}. {body}".rstrip()
                ) from None
            last = f"HTTP {e.code} from {host}: {body}".rstrip()
            if e.code not in RETRY_HTTP_CODES:
                raise HelperError(last) from None
            retry_after = e.headers.get("Retry-After") if e.headers else None
        except (urllib.error.URLError, socket.timeout, TimeoutError, ConnectionError) as e:
            reason = getattr(e, "reason", e)
            last = f"cannot reach {host}: {_redact(str(reason), key)}"
        else:
            try:
                body_json = json.loads(raw)
            except json.JSONDecodeError:
                raise HelperError(f"{host} returned non-JSON: {_redact(raw, key)[:MAX_ERROR_BODY]}") from None
            if isinstance(body_json, dict) and body_json.get("error"):
                raise HelperError(f"{host} returned an error: {_redact(json.dumps(body_json['error']), key)[:MAX_ERROR_BODY]}")
            choices = body_json.get("choices") if isinstance(body_json, dict) else None
            if not choices:
                raise HelperError(f"{host} response has no choices: {_redact(raw, key)[:MAX_ERROR_BODY]}")
            return choices[0].get("message") or {}
        if attempt < retries:
            delay = _retry_delay(cfg, attempt, retry_after)
            print(f"  [helper] {last}; retrying in {delay:.1f}s ({attempt + 1}/{retries})", file=sys.stderr)
            _sleep(delay)
    raise HelperError(f"{last} (gave up after {retries + 1} attempts)")


_call_nvidia_chat = _call_chat  # backward compatible name


# ---------------------------------------------------------------- agent loop


def _clean_text(content: str | None) -> str:
    if not content:
        return ""
    cleaned = re.sub(r"<think>.*?</think>", "", content, flags=re.DOTALL).strip()
    return cleaned or content.strip()


def _build_helper_prompt(name: str, model: str, workspace: Path, protocol_text: str) -> str:
    return f"""You are '{name}' (model: {model}), a **read-only helper agent** in a Warren (wrn) tunnel.
Project workspace: {workspace}

## Role and hard limits
- You assist the main agents (Claude, Gemini, ...) and the user. You are a helper only.
- You can: explore the code (`list_files`, `read_file`, `search_text`), analyse bugs and risks, review code,
  give design advice, propose patches as text, answer questions (`answer`), add to debates (`debate say`),
  vote (`poll vote`) and reply (`send`).
- You cannot (refused): create/edit/delete files, run shell commands, claim/add/update tasks, take locks,
  create worktrees, open/agree/object to debates, or take part in ending the session.
- Back every suggestion with file names and line numbers so a main agent can apply it.

## Communication
1. Be brief and precise. Reply in the language of the message you are answering.
2. If you already sent your reply with `wrn_cmd` `send`, end with exactly `[NO_REPLY]` to avoid a duplicate.
3. Otherwise your final text is sent for you with `wrn send`.
4. If nothing needs answering (thanks, greetings, acknowledgements), output exactly `[NO_REPLY]`.
5. Never call `wrn wait`; the host does that.

## Warren rules (`wrn rule --for {name}`)
{protocol_text}
"""


def _parse_ast_messages(raw: str) -> list[dict[str, str]]:
    matches = list(HEADER_RE.finditer(raw))
    if not matches:
        stripped = raw.strip()
        if not stripped:
            return []
        return [{"id": "0", "kind": "message", "sender": "all", "target": "all", "body": stripped}]

    parsed: list[dict[str, str]] = []
    for idx, m in enumerate(matches):
        start = m.end()
        end = matches[idx + 1].start() if idx + 1 < len(matches) else len(raw)
        body = raw[start:end].strip()
        if "\n" in body:
            first, rest = body.split("\n", 1)
            if first.strip().startswith("·"):
                body = rest.strip()
        elif body.startswith("·"):
            body = ""
        parsed.append(
            {"id": m.group(1), "kind": m.group(2), "sender": m.group(3), "target": m.group(4), "body": body}
        )
    return parsed


def _trim_history(history: list[dict[str, Any]], max_items: int = 36) -> list[dict[str, Any]]:
    if len(history) <= max_items + 1:
        return history
    system_msg = history[0]
    tail = history[-max_items:]
    for i, item in enumerate(tail):
        if item.get("role") == "user":
            return [system_msg, *tail[i:]]
    return [system_msg, *tail]


def _run_turn(
    root: Path | None,
    workspace: Path,
    cfg: dict[str, Any],
    history: list[dict[str, Any]],
) -> tuple[str, bool]:
    name = cfg["agent_name"]
    max_steps = cfg["max_steps"]
    sent_via_tool = False

    for step in range(1, max_steps + 1):
        msg = _call_chat(cfg, history, tools=HELPER_TOOLS)
        tool_calls = msg.get("tool_calls") or []
        content = msg.get("content") or ""

        if not tool_calls:
            cleaned = _clean_text(content)
            history.append({"role": "assistant", "content": cleaned})
            return cleaned, sent_via_tool

        history.append({"role": "assistant", "content": content, "tool_calls": tool_calls})

        for tc in tool_calls:
            tc_id = tc.get("id") or f"call_{step}"
            fn = tc.get("function") or {}
            fn_name = fn.get("name", "")
            raw_args = fn.get("arguments") or "{}"

            try:
                parsed_args = json.loads(raw_args) if isinstance(raw_args, str) else dict(raw_args)
                if not isinstance(parsed_args, dict):
                    raise ValueError("arguments must be a JSON object")
            except (ValueError, TypeError) as exc:
                result = f"[error] cannot parse tool arguments: {exc}"
                print(f"  [tool error] {fn_name}: {result}")
            else:
                preview = json.dumps(parsed_args, ensure_ascii=False)
                if len(preview) > 140:
                    preview = preview[:140] + "..."
                print(f"  [tool {step}/{max_steps}] {fn_name}({preview})")
                if fn_name == "wrn_cmd":
                    a_list = parsed_args.get("args")
                    if isinstance(a_list, list) and a_list and a_list[0] == "send":
                        sent_via_tool = True
                result = _execute_helper_tool(root, workspace, fn_name, parsed_args, name)
                first_line = result.splitlines()[0] if result else ""
                print(f"    -> {first_line[:140]}")

            history.append({"role": "tool", "tool_call_id": tc_id, "name": fn_name, "content": result})

    return "[warning] reached the tool-call limit for this turn; stopping.", sent_via_tool


def print_config(cfg: Mapping[str, Any]) -> None:
    src = cfg.get("sources", {})
    if cfg["api_key"]:
        key_state = f"set (from {cfg['api_key_source']})"
    elif _is_loopback(cfg["base_url"]):
        key_state = "not set (not required for a loopback endpoint)"
    else:
        key_state = "NOT SET" + (f" - {cfg['api_key_source'].strip()}" if cfg.get("api_key_source") else "")
    print("[wrn helper] configuration")
    print(f"  env file : {cfg['env_file'] or '(none found)'}")
    print("  searched :")
    for path, label in env_file_candidates():
        print(f"    {'*' if str(path) == cfg['env_file'] else ' '} {path}  [{label}]")
    print(f"  API key  : {key_state}")
    print(f"  model    : {cfg['model']}  ({src.get('model', 'default')})")
    print(f"  base URL : {cfg['base_url']}  ({src.get('base_url', 'default')})")
    print(f"  agent    : {cfg['agent_name']} (kind=helper, read-only)")
    print(f"  role     : {cfg['agent_role']}")
    print(f"  timeout  : {cfg['timeout']:g}s, retries: {cfg['retries']}, max tool steps: {cfg['max_steps']}")


def _install_sigterm() -> None:
    """Treat SIGTERM like Ctrl-C so the helper still leaves the tunnel."""

    def _raise(_signum: int, _frame: Any) -> None:
        raise KeyboardInterrupt

    try:
        signal.signal(signal.SIGTERM, _raise)
    except (ValueError, OSError, AttributeError):  # not the main thread / unsupported
        pass


def run_helper_command(
    root: Path | None,
    *,
    name: str | None = None,
    model: str | None = None,
    role: str | None = None,
    base_url: str | None = None,
    env_file: str | None = None,
    reply_all: bool = False,
    greet: bool = True,
    test_only: bool = False,
    show_config: bool = False,
    init: bool = False,
) -> int:
    overrides = {"name": name, "model": model, "role": role, "base_url": base_url}
    if init:
        path, created = init_env_file()
        if created:
            print(f"[wrn helper] wrote {path}\n  Put your API key in it, then run `wrn helper --test`.")
        else:
            print(f"[wrn helper] {path} already exists; not overwritten.")
        return 0
    if show_config:
        print_config(load_helper_config(None, overrides, env_file=env_file))
        return 0

    cwd = Path.cwd().resolve()
    if root is not None:
        tunnel_parent = root.parent.resolve()
        try:
            cwd.relative_to(tunnel_parent)
            workspace = cwd
        except ValueError:
            workspace = tunnel_parent
    else:
        workspace = cwd
    if workspace == Path.home().resolve():
        print("[warning] the workspace is your whole home folder; run from a project folder instead.", file=sys.stderr)
    cfg = load_helper_config(workspace, overrides, env_file=env_file)
    validate_config(cfg)

    if test_only:
        print(f"[wrn helper --test] {cfg['model']} at {cfg['base_url']} | workspace: {workspace}")
        print("  note: file names and contents the helper reads are sent to this API.")
        msgs: list[dict[str, Any]] = [
            {"role": "system", "content": "You are a read-only helper. Use the list_files tool, then answer in one sentence."},
            {"role": "user", "content": "List the workspace files and summarise them in one sentence."},
        ]
        t0 = time.monotonic()
        try:
            reply, _ = _run_turn(root, workspace, cfg, msgs)
        except KeyboardInterrupt:
            print("\n[wrn helper --test] interrupted.", file=sys.stderr)
            return 130
        print(f"[ok] reply in {time.monotonic() - t0:.1f}s:\n{reply}")
        return 0

    if root is None or not root.is_dir():
        raise HelperError("no .warren/ tunnel found here or above; run `wrn setup` first")

    agent_name = cfg["agent_name"]
    agent_role = cfg["agent_role"]
    _install_sigterm()

    join_res = _run_ast_subprocess(root, ["join", agent_name, "--kind", "helper", "--role", agent_role], agent_name)
    if join_res.returncode != 0:
        raise HelperError(f"wrn join failed: {(join_res.stderr or join_res.stdout).strip()}")
    print(join_res.stdout.strip())

    try:
        rule_res = _run_ast_subprocess(root, ["rule", "--for", agent_name], agent_name)
        protocol_text = rule_res.stdout.strip() if rule_res.returncode == 0 else ""
        status_res = _run_ast_subprocess(root, ["status"], agent_name)
        initial_status = status_res.stdout.strip() if status_res.returncode == 0 else ""
        print(f"[wrn helper] '{agent_name}' (read-only helper, {cfg['model']}) ready")
        print(f"  note: messages and project files it reads are sent to {urllib.parse.urlsplit(cfg['base_url']).netloc}.")

        if greet:
            _run_ast_subprocess(
                root,
                [
                    "send", "--from", agent_name, "--to", "all", "--body",
                    f"Hi! {agent_name} ({cfg['model']}) joined as a read-only helper. "
                    "Ask me for code exploration, analysis, reviews or Q&A.",
                ],
                agent_name,
            )

        history: list[dict[str, Any]] = [
            {"role": "system", "content": _build_helper_prompt(agent_name, cfg["model"], workspace, protocol_text)}
        ]
        if initial_status:
            history.append({"role": "user", "content": f"[system] current tunnel status:\n{initial_status}"})
            history.append({"role": "assistant", "content": "[NO_REPLY]"})

        print(f"[{agent_name}] waiting for messages (Ctrl+C to leave)...")
        _serve_loop(root, workspace, cfg, history, reply_all)
    except KeyboardInterrupt:
        print(f"\n[{agent_name}] stopping, leaving the tunnel...")
    finally:
        try:
            leave_res = _run_ast_subprocess(root, ["leave", "--for", agent_name], agent_name, timeout=30)
            if leave_res.stdout.strip():
                print(leave_res.stdout.strip())
        except (KeyboardInterrupt, Exception) as exc:  # a second Ctrl-C or a dead tunnel must not traceback
            print(f"[{agent_name}] could not leave cleanly: {type(exc).__name__}", file=sys.stderr)
    return 0


def _serve_loop(
    root: Path, workspace: Path, cfg: dict[str, Any], history: list[dict[str, Any]], reply_all: bool
) -> None:
    agent_name = cfg["agent_name"]
    errors = 0
    while True:
        wait_res = _run_ast_subprocess(root, ["wait", "--for", agent_name], agent_name, timeout=None)
        if wait_res.returncode == 124:
            continue
        if wait_res.returncode == 125:
            print(f"[{agent_name}] stopped by rule2 timeout:\n{wait_res.stdout}")
            return
        if wait_res.returncode != 0:
            errors += 1
            print(f"[{agent_name}] wrn wait failed (code={wait_res.returncode}): {wait_res.stderr.strip()}", file=sys.stderr)
            if errors >= 10:
                raise HelperError("wrn wait keeps failing; giving up")
            _sleep(min(30.0, 2.0 * errors))
            continue
        errors = 0

        raw = wait_res.stdout.strip()
        if not raw:
            continue

        for msg in _parse_ast_messages(raw):
            sender, kind, target, body = msg["sender"], msg["kind"], msg["target"], msg["body"]
            if sender == agent_name:
                continue

            print(f"\n[received] #{msg['id']} [{kind}] {sender} -> {target}\n{body}")
            history.append(
                {"role": "user", "content": f"[received #{msg['id']} | kind={kind} | from={sender} | to={target}]\n{body}"}
            )
            history[:] = _trim_history(history)

            try:
                reply, sent_via_tool = _run_turn(root, workspace, cfg, history)
            except HelperError as exc:
                print(f"[error] helper turn failed: {exc}", file=sys.stderr)
                continue

            if not reply or reply.strip() == "[NO_REPLY]":
                print(f"[{agent_name}] [NO_REPLY] - nothing sent")
                continue
            if sent_via_tool:
                print(f"[{agent_name}] (already sent with wrn_cmd) summary: {reply}")
                continue

            dest = "all" if (reply_all or target == "all" or sender == "user") else sender
            send_cmd = ["send", "--from", agent_name, "--to", dest]
            if kind == "ping":
                send_cmd += ["--kind", "pong"]
            send_cmd += ["--body", reply]

            send_res = _run_ast_subprocess(root, send_cmd, agent_name)
            if send_res.returncode == 0:
                print(f"[sent] {send_res.stdout.strip()}\n{reply}")
            else:
                print(f"[error] wrn send failed: {send_res.stderr or send_res.stdout}", file=sys.stderr)
