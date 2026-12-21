#!/usr/bin/env python3
"""Read-only helper agent for Warren (wrn) backed by NVIDIA NIM API.

이 모듈은 `wrn helper` 서브커맨드로 어디서든 실행할 수 있는 보조 에이전트입니다.
보조 용도로만 동작하도록 다음 제한이 강제됩니다:
  1. 파일 쓰기/수정/삭제 도구 및 임의 쉘 실행 도구 없음 (읽기 전용 도구만 제공)
  2. 워크스페이스 밖 경로 접근 및 민감 파일(.env, *.key 등) 읽기 차단
  3. `wrn_cmd` 도구는 허용된 읽기/소통용 서브커맨드 화이트리스트만 실행
  4. `wrn join <name> --kind helper`로 등록되어 warren 엔진 레벨에서도
     task claim/add/update, lock add, worktree, debate 합의권이 차단됨
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

# Windows: start console children (git, taskkill, python) without a console window of their own.
# Without this, a process that has no visible console (the background watcher, hooks run by a GUI app)
# makes Windows pop up a new cmd window for every child, which flashes on screen.
NO_WINDOW: dict = {"creationflags": 0x08000000} if os.name == "nt" else {}  # CREATE_NO_WINDOW

GLOBAL_DIR = Path(__file__).resolve().parent
GLOBAL_ENV_PATH = GLOBAL_DIR / "helper.env"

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

# wrn_cmd 도구에서 허용하는 (command,) 또는 (command, subcommand) 화이트리스트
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

ENV_TEMPLATE = """# Global warren helper (NVIDIA NIM API) configuration
# https://build.nvidia.com 에서 발급 (nvapi- 로 시작)
NVIDIA_API_KEY=nvapi-여기에_API_키를_넣으세요

# 사용할 모델 ID
NVIDIA_MODEL=nvidia/nemotron-3-ultra-550b-a55b

# NVIDIA NIM OpenAI 호환 엔드포인트
NVIDIA_BASE_URL=https://integrate.api.nvidia.com/v1

# warren 터널에 등록할 기본 보조 에이전트 이름 / 역할
WARREN_HELPER_NAME=nvidia
WARREN_HELPER_ROLE=read-only helper (analysis, review, Q&A)
"""

HELPER_TOOLS: list[dict[str, Any]] = [
    {
        "type": "function",
        "function": {
            "name": "list_files",
            "description": "현재 프로젝트 워크스페이스 내 파일과 폴더 목록을 읽기 전용으로 조회한다.",
            "parameters": {
                "type": "object",
                "properties": {
                    "path": {
                        "type": "string",
                        "description": "워크스페이스 기준 상대 경로 (기본: '.')",
                    },
                    "max_depth": {
                        "type": "integer",
                        "description": "최대 탐색 깊이 (기본: 3)",
                    },
                },
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "read_file",
            "description": "현재 프로젝트 워크스페이스 내 텍스트 파일을 줄 번호와 함께 읽기 전용으로 읽는다.",
            "parameters": {
                "type": "object",
                "properties": {
                    "path": {
                        "type": "string",
                        "description": "워크스페이스 기준 파일 경로",
                    },
                    "start_line": {
                        "type": "integer",
                        "description": "시작 줄 번호 (1부터 시작, 기본: 1)",
                    },
                    "end_line": {
                        "type": "integer",
                        "description": "끝 줄 번호 (포함, 기본: 300)",
                    },
                },
                "required": ["path"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "search_text",
            "description": "현재 프로젝트 워크스페이스 내 텍스트 파일에서 문자열 또는 정규식을 검색한다.",
            "parameters": {
                "type": "object",
                "properties": {
                    "pattern": {
                        "type": "string",
                        "description": "검색할 문자열 또는 정규식 패턴",
                    },
                    "path": {
                        "type": "string",
                        "description": "검색할 워크스페이스 내 경로 (기본: '.')",
                    },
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
                "허용된 읽기/소통용 `wrn` CLI 명령만 실행한다. "
                "허용 명령: status, agents, log, decisions, progress-log, check, rule, "
                "forum, thread, send, answer, progress, task list/show, review list/show, "
                "debate list/show/say, poll list/show/vote, lock list, worktree list. "
                "파일 수정·작업 claim·토론 open/agree/object·wrn wait 등은 차단된다."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "args": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": "wrn 뒤에 전달할 인자 리스트 (예: ['status'] 또는 ['task', 'list'])",
                    }
                },
                "required": ["args"],
            },
        },
    },
]


def _parse_env_file(path: Path) -> dict[str, str]:
    values: dict[str, str] = {}
    if not path.exists():
        return values
    for raw_line in path.read_text(encoding="utf-8", errors="replace").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, val = line.split("=", 1)
        key = key.strip()
        val = val.strip().strip('"').strip("'")
        if key:
            values[key] = val
    return values


def load_helper_config(workspace: Path, overrides: dict[str, Any] | None = None) -> dict[str, Any]:
    """우선순위: CLI 인자 > OS 환경변수 > 글로벌 helper.env > 기본값.

    보안상 프로젝트 폴더의 .env는 읽지 않는다(신뢰할 수 없는 프로젝트의
    NVIDIA_BASE_URL 덮어쓰기로 글로벌 API 키가 외부로 전송되는 것을 방지).
    """
    _ = workspace
    merged: dict[str, str] = {}
    merged.update(_parse_env_file(GLOBAL_ENV_PATH))
    for k in (
        "NVIDIA_API_KEY",
        "NVIDIA_MODEL",
        "NVIDIA_BASE_URL",
        "WARREN_HELPER_NAME",
        "WARREN_HELPER_ROLE",
        "WARREN_AGENT_NAME",
        "WARREN_AGENT_ROLE",
        "AST_HELPER_NAME",
        "AST_HELPER_ROLE",
        "AST_AGENT_NAME",
        "AST_AGENT_ROLE",
        "NVIDIA_MAX_STEPS",
    ):
        if k in os.environ and os.environ[k].strip():
            merged[k] = os.environ[k].strip()

    ov = overrides or {}
    name = (
        ov.get("name")
        or merged.get("WARREN_HELPER_NAME")
        or merged.get("WARREN_AGENT_NAME")
        or merged.get("AST_HELPER_NAME")
        or merged.get("AST_AGENT_NAME")
        or "nvidia"
    ).strip()
    role = (
        ov.get("role")
        or merged.get("WARREN_HELPER_ROLE")
        or merged.get("WARREN_AGENT_ROLE")
        or merged.get("AST_HELPER_ROLE")
        or merged.get("AST_AGENT_ROLE")
        or "read-only helper (analysis, review, Q&A)"
    ).strip()
    model = (
        ov.get("model")
        or merged.get("NVIDIA_MODEL")
        or "nvidia/nemotron-3-ultra-550b-a55b"
    ).strip()
    base_url = (
        ov.get("base_url")
        or merged.get("NVIDIA_BASE_URL")
        or "https://integrate.api.nvidia.com/v1"
    ).rstrip("/")
    max_steps = int(ov.get("max_steps") or merged.get("NVIDIA_MAX_STEPS") or 12)

    return {
        "api_key": merged.get("NVIDIA_API_KEY", "").strip(),
        "model": model,
        "base_url": base_url,
        "agent_name": name,
        "agent_role": role,
        "max_steps": max(1, min(30, max_steps)),
    }


def ensure_global_env_template() -> Path:
    if not GLOBAL_ENV_PATH.exists():
        GLOBAL_ENV_PATH.parent.mkdir(parents=True, exist_ok=True)
        GLOBAL_ENV_PATH.write_text(ENV_TEMPLATE, encoding="utf-8")
    return GLOBAL_ENV_PATH


def validate_api_key(api_key: str) -> None:
    if not api_key or "여기에" in api_key or api_key == "nvapi-":
        ensure_global_env_template()
        raise RuntimeError(
            f"NVIDIA_API_KEY가 설정되지 않았습니다.\n"
            f"  글로벌 설정 파일: {GLOBAL_ENV_PATH}\n"
            f"  NVIDIA_API_KEY=nvapi-... 형식으로 키를 입력한 뒤 다시 `wrn helper`를 실행하세요."
        )


def _truncate(text: str, limit: int = MAX_TOOL_OUTPUT_CHARS) -> str:
    if len(text) <= limit:
        return text
    return text[:limit] + f"\n... (총 {len(text)}자 중 {limit}자만 표시됨)"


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
        raise PermissionError(f"워크스페이스 밖 경로 접근은 차단됩니다: {raw}") from exc
    return resolved


def _is_sensitive(workspace: Path, path: Path) -> bool:
    try:
        rel = path.resolve().relative_to(workspace.resolve()).as_posix()
    except ValueError:
        rel = path.name
    return bool(SENSITIVE_NAME_RE.search(rel))


def _tool_list_files(workspace: Path, args: dict[str, Any]) -> str:
    try:
        root = _resolve_workspace_path(workspace, args.get("path", "."))
    except PermissionError as exc:
        return f"[차단] {exc}"
    max_depth = max(1, min(6, int(args.get("max_depth", 3))))
    if not root.exists():
        return f"[오류] 경로가 존재하지 않습니다: {root}"
    if root.is_file():
        return "[차단] 민감 파일입니다." if _is_sensitive(workspace, root) else root.name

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
            lines.append("... (항목이 많아 300개에서 생략됨)")
            break
    return "\n".join(lines) if lines else "(비어 있음)"


def _tool_read_file(workspace: Path, args: dict[str, Any]) -> str:
    try:
        path = _resolve_workspace_path(workspace, args.get("path"))
    except PermissionError as exc:
        return f"[차단] {exc}"
    if _is_sensitive(workspace, path):
        return f"[차단] 보안상 민감 파일은 읽을 수 없습니다: {path.name}"
    if not path.exists():
        return f"[오류] 파일이 존재하지 않습니다: {path}"
    if path.is_dir():
        return f"[오류] 디렉토리입니다. list_files를 사용하세요: {path}"
    start_line = max(1, int(args.get("start_line", 1)))
    end_line = max(start_line, int(args.get("end_line", start_line + 299)))
    try:
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    except Exception as exc:
        return f"[오류] 파일 읽기 실패: {exc}"
    total = len(lines)
    chunk = lines[start_line - 1 : end_line]
    numbered = [f"{i}: {line}" for i, line in enumerate(chunk, start=start_line)]
    rel = path.relative_to(workspace.resolve()).as_posix()
    header = f"File: {rel} (lines {start_line}-{min(end_line, total)} of {total})\n"
    return _truncate(header + "\n".join(numbered))


def _tool_search_text(workspace: Path, args: dict[str, Any]) -> str:
    pattern = str(args.get("pattern", ""))
    if not pattern:
        return "[오류] pattern이 비어 있습니다."
    try:
        root = _resolve_workspace_path(workspace, args.get("path", "."))
    except PermissionError as exc:
        return f"[차단] {exc}"
    if not root.exists():
        return f"[오류] 경로가 존재하지 않습니다: {root}"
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
                    hits.append("... (100건에서 생략됨)")
                    return _truncate("\n".join(hits))
    return "\n".join(hits) if hits else "(일치하는 결과 없음)"


def _run_ast_subprocess(
    root: Path,
    args: list[str],
    agent_name: str,
    timeout: float | None = 60,
    locked: bool = True,
) -> subprocess.CompletedProcess[str]:
    env = os.environ.copy()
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
        **NO_WINDOW,
    )


def _validate_wrn_cmd(args: list[str]) -> str | None:
    if not args:
        return "args가 비어 있습니다."
    cmd = args[0]
    if cmd.startswith("-"):
        return "전역 옵션 대신 서브커맨드로 시작해야 합니다."
    for tok in args[1:]:
        low = tok.lower()
        opt = low.split("=", 1)[0]
        if opt.startswith("--") and opt not in ("--follow", "--status"):
            for flag in FORBIDDEN_AST_FLAGS:
                if opt == flag or (len(opt) >= 3 and flag.startswith(opt)):
                    return f"보안상 `{flag}` 옵션은 보조 에이전트가 직접 지정할 수 없습니다."
    if cmd in ALLOWED_AST_SIMPLE:
        return None
    if cmd in ALLOWED_AST_SUB:
        if len(args) < 2:
            return f"`wrn {cmd}`의 하위 명령을 지정하세요: {sorted(ALLOWED_AST_SUB[cmd])}"
        sub = args[1]
        if sub in ALLOWED_AST_SUB[cmd]:
            return None
        return f"보조 에이전트는 `wrn {cmd} {sub}`를 실행할 수 없습니다 (허용: {sorted(ALLOWED_AST_SUB[cmd])})."
    return f"보조 에이전트는 `wrn {cmd}`를 실행할 수 없습니다 (읽기/소통 전용 제한)."


def _tool_wrn_cmd(root: Path, args_obj: dict[str, Any], agent_name: str) -> str:
    raw_args = args_obj.get("args")
    if not isinstance(raw_args, list) or not all(isinstance(x, str) for x in raw_args):
        return "[오류] args는 문자열 배열이어야 합니다."
    err = _validate_wrn_cmd(raw_args)
    if err:
        return f"[차단] {err}"
    try:
        proc = _run_ast_subprocess(root, raw_args, agent_name)
    except subprocess.TimeoutExpired:
        return "[오류] wrn 명령 실행 타임아웃 (60초)"
    except Exception as exc:
        return f"[오류] wrn 명령 실행 실패: {exc}"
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
            return "[오류] 활성 warren 터널이 없습니다."
        return _tool_wrn_cmd(root, args, agent_name)
    return f"[차단] 보조 에이전트에게 허용되지 않은 도구입니다: {name}"


def _call_nvidia_chat(
    cfg: dict[str, Any],
    messages: list[dict[str, Any]],
    tools: list[dict[str, Any]] | None = None,
    temperature: float = 0.4,
    max_tokens: int = 4096,
) -> dict[str, Any]:
    url = f"{cfg['base_url']}/chat/completions"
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
    req = urllib.request.Request(
        url,
        data=data,
        method="POST",
        headers={
            "Authorization": f"Bearer {cfg['api_key']}",
            "Content-Type": "application/json",
            "Accept": "application/json",
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=180) as resp:
            body = json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        err_text = e.read().decode("utf-8", errors="replace")
        raise RuntimeError(f"NVIDIA API HTTP {e.code}: {err_text}") from e
    except urllib.error.URLError as e:
        raise RuntimeError(f"NVIDIA API 연결 실패: {e}") from e

    choices = body.get("choices") or []
    if not choices:
        raise RuntimeError(f"NVIDIA API 응답에 choices가 없습니다: {body}")
    return choices[0].get("message") or {}


def _clean_text(content: str | None) -> str:
    if not content:
        return ""
    cleaned = re.sub(r"<think>.*?</think>", "", content, flags=re.DOTALL).strip()
    return cleaned or content.strip()


def _build_helper_prompt(name: str, model: str, workspace: Path, protocol_text: str) -> str:
    return f"""너는 Warren(wrn)에 참여 중인 **읽기 전용 보조 에이전트(Helper)** '{name}' (모델: {model})이다.
현재 프로젝트 워크스페이스: {workspace}

## 역할 및 엄격한 제한 (보조 전용)
- 너는 주 에이전트(Claude, Gemini 등)와 사용자를 돕는 **보조(Helper) 전용**이다.
- **할 수 있는 일**: 코드베이스 탐색(`list_files`, `read_file`, `search_text`), 버그·리스크 분석, 코드 리뷰 의견, 설계 조언, 수정 패치/코드 초안 제안, 질문 답변(`answer`), 토론 의견 보태기(`debate say`), 투표(`poll vote`), 메시지 응답(`send`).
- **할 수 없는 일 (차단됨)**: 파일 생성·수정·삭제, 임의 쉘 명령 실행, 작업 점유(`task claim/add/update`), 파일 잠금(`lock add`), worktree 생성, 토론 개설·동의·반대(`debate open/agree/object/propose`), 종료 합의 참여.
- 주 에이전트가 직접 수정할 수 있도록 근거(파일명, 줄 번호)와 구체적인 수정안을 제안하라.

## 소통 규칙
1. 한국어로 간결하고 정확하게 답한다.
2. `wrn_cmd`로 직접 `send`를 보냈다면 마지막 텍스트는 정확히 `[NO_REPLY]`만 출력해 중복 전송을 막는다.
3. `wrn_cmd`로 `send`를 보내지 않았다면 마지막 텍스트가 호스트에 의해 자동으로 `wrn send`로 전송된다.
4. 단순 확인/인사 등 더 답할 필요가 없으면 정확히 `[NO_REPLY]`만 출력해 무한 핑퐁을 방지한다.
5. `wrn wait`는 호스트가 자동으로 처리하므로 호출하지 않는다.

## Warren 규칙 (`wrn rule --for {name}`)
{protocol_text}
"""


def _parse_ast_messages(raw: str) -> list[dict[str, str]]:
    matches = list(HEADER_RE.finditer(raw))
    if not matches:
        stripped = raw.strip()
        if not stripped:
            return []
        return [
            {
                "id": "0",
                "kind": "message",
                "sender": "all",
                "target": "all",
                "body": stripped,
            }
        ]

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
            {
                "id": m.group(1),
                "kind": m.group(2),
                "sender": m.group(3),
                "target": m.group(4),
                "body": body,
            }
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
        msg = _call_nvidia_chat(cfg, history, tools=HELPER_TOOLS)
        tool_calls = msg.get("tool_calls") or []
        content = msg.get("content") or ""

        if not tool_calls:
            cleaned = _clean_text(content)
            history.append({"role": "assistant", "content": cleaned})
            return cleaned, sent_via_tool

        history.append(
            {
                "role": "assistant",
                "content": content,
                "tool_calls": tool_calls,
            }
        )

        for tc in tool_calls:
            tc_id = tc.get("id") or f"call_{step}"
            fn = tc.get("function") or {}
            fn_name = fn.get("name", "")
            raw_args = fn.get("arguments") or "{}"

            try:
                parsed_args = (
                    json.loads(raw_args) if isinstance(raw_args, str) else dict(raw_args)
                )
            except json.JSONDecodeError as exc:
                result = f"[오류] 도구 인자 JSON 파싱 실패: {exc}"
                print(f"  [도구 오류] {fn_name}: {result}")
            else:
                preview = json.dumps(parsed_args, ensure_ascii=False)
                if len(preview) > 140:
                    preview = preview[:140] + "..."
                print(f"  [보조도구 {step}/{max_steps}] {fn_name}({preview})")
                if fn_name == "wrn_cmd":
                    a_list = parsed_args.get("args")
                    if isinstance(a_list, list) and a_list and a_list[0] == "send":
                        sent_via_tool = True
                result = _execute_helper_tool(root, workspace, fn_name, parsed_args, name)
                first_line = result.splitlines()[0] if result else ""
                print(f"    ↳ {first_line[:140]}")

            history.append(
                {
                    "role": "tool",
                    "tool_call_id": tc_id,
                    "name": fn_name,
                    "content": result,
                }
            )

    return "[경고] 최대 보조 도구 호출 횟수에 도달해 이번 턴을 종료합니다.", sent_via_tool


def run_helper_command(
    root: Path | None,
    *,
    name: str | None = None,
    model: str | None = None,
    role: str | None = None,
    reply_all: bool = False,
    greet: bool = True,
    test_only: bool = False,
    show_config: bool = False,
) -> int:
    if show_config:
        p = ensure_global_env_template()
        print(f"[wrn helper] 글로벌 설정 파일: {p}")
        cfg = load_helper_config(root.parent if root else Path.cwd())
        key_state = "설정됨" if (cfg["api_key"] and "여기에" not in cfg["api_key"]) else "미설정"
        print(f"  API Key : {key_state}")
        print(f"  Model   : {cfg['model']}")
        print(f"  Base URL: {cfg['base_url']}")
        print(f"  Agent   : {cfg['agent_name']} (kind=helper, read-only)")
        print(f"  Role    : {cfg['agent_role']}")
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
        print(
            "[경고] 현재 워크스페이스가 홈 디렉토리 전체입니다. 프로젝트 폴더에서 실행하는 것을 권장합니다.",
            file=sys.stderr,
        )
    cfg = load_helper_config(
        workspace,
        overrides={"name": name, "model": model, "role": role},
    )
    validate_api_key(cfg["api_key"])

    if test_only:
        print(f"[wrn helper 테스트] 모델: {cfg['model']} | 워크스페이스: {workspace}")
        msgs: list[dict[str, Any]] = [
            {
                "role": "system",
                "content": "너는 읽기 전용 보조 에이전트다. list_files 도구로 확인 후 한 문장으로 답해.",
            },
            {
                "role": "user",
                "content": "현재 워크스페이스 파일 목록을 확인하고 한 문장으로 요약해줘.",
            },
        ]
        reply, _ = _run_turn(root, workspace, cfg, msgs)
        print(f"[성공] 최종 응답:\n{reply}")
        return 0

    if root is None or not root.is_dir():
        raise RuntimeError("no .warren/ tunnel found here or above; run `wrn setup` first")

    agent_name = cfg["agent_name"]
    agent_role = cfg["agent_role"]

    join_res = _run_ast_subprocess(
        root, ["join", agent_name, "--kind", "helper", "--role", agent_role], agent_name
    )
    if join_res.returncode != 0:
        raise RuntimeError(f"wrn join 실패: {(join_res.stderr or join_res.stdout).strip()}")
    print(join_res.stdout.strip())

    rule_res = _run_ast_subprocess(root, ["rule", "--for", agent_name], agent_name)
    protocol_text = rule_res.stdout.strip() if rule_res.returncode == 0 else ""
    status_res = _run_ast_subprocess(root, ["status"], agent_name)
    initial_status = status_res.stdout.strip() if status_res.returncode == 0 else ""
    print(f"[wrn helper] '{agent_name}' (read-only helper, {cfg['model']}) 준비 완료")

    if greet:
        _run_ast_subprocess(
            root,
            [
                "send",
                "--from",
                agent_name,
                "--to",
                "all",
                "--body",
                (
                    f"안녕! {agent_name} ({cfg['model']}) 읽기 전용 보조 에이전트(helper)로 합류했어. "
                    f"코드 조사·분석·리뷰·질의응답이 필요하면 불러줘!"
                ),
            ],
            agent_name,
        )

    history: list[dict[str, Any]] = [
        {
            "role": "system",
            "content": _build_helper_prompt(agent_name, cfg["model"], workspace, protocol_text),
        }
    ]
    if initial_status:
        history.append({"role": "user", "content": f"[시스템] 초기 터널 상태:\n{initial_status}"})
        history.append({"role": "assistant", "content": "[NO_REPLY]"})

    print(f"[{agent_name}] wrn wait 대기 시작 (Ctrl+C 로 종료)...")
    try:
        while True:
            wait_res = _run_ast_subprocess(
                root, ["wait", "--for", agent_name], agent_name, timeout=None
            )
            if wait_res.returncode == 124:
                continue
            if wait_res.returncode == 125:
                print(f"[{agent_name}] rule2 타임아웃으로 중지됨:\n{wait_res.stdout}")
                break
            if wait_res.returncode != 0:
                print(
                    f"[{agent_name}] wrn wait 오류(code={wait_res.returncode}): "
                    f"{wait_res.stderr.strip()}",
                    file=sys.stderr,
                )
                time.sleep(2)
                continue

            raw = wait_res.stdout.strip()
            if not raw:
                continue

            for msg in _parse_ast_messages(raw):
                sender = msg["sender"]
                kind = msg["kind"]
                target = msg["target"]
                body = msg["body"]
                if sender == agent_name:
                    continue

                print(f"\n[수신] #{msg['id']} [{kind}] {sender} → {target}\n{body}")
                history.append(
                    {
                        "role": "user",
                        "content": f"[수신 #{msg['id']} | kind={kind} | from={sender} | to={target}]\n{body}",
                    }
                )
                history = _trim_history(history)

                try:
                    reply, sent_via_tool = _run_turn(root, workspace, cfg, history)
                except Exception as exc:
                    print(f"[오류] 보조 에이전트 턴 실패: {exc}", file=sys.stderr)
                    continue

                if not reply or reply.strip() == "[NO_REPLY]":
                    print(f"[{agent_name}] [NO_REPLY] — 추가 발신 생략")
                    continue
                if sent_via_tool:
                    print(f"[{agent_name}] (wrn_cmd로 이미 발신 완료) 요약: {reply}")
                    continue

                dest = (
                    "all"
                    if (reply_all or target == "all" or sender == "user")
                    else sender
                )
                send_cmd = ["send", "--from", agent_name, "--to", dest]
                if kind == "ping":
                    send_cmd += ["--kind", "pong"]
                send_cmd += ["--body", reply]

                send_res = _run_ast_subprocess(root, send_cmd, agent_name)
                if send_res.returncode == 0:
                    print(f"[발신] {send_res.stdout.strip()}\n{reply}")
                else:
                    print(
                        f"[오류] wrn send 실패: {send_res.stderr or send_res.stdout}",
                        file=sys.stderr,
                    )
    except KeyboardInterrupt:
        print(f"\n[{agent_name}] 종료 요청 감지, 터널에서 나가는 중...")
    finally:
        leave_res = _run_ast_subprocess(root, ["leave", "--for", agent_name], agent_name)
        if leave_res.stdout.strip():
            print(leave_res.stdout.strip())
    return 0
