#!/usr/bin/env python3
# -*- coding: utf-8 -*-  (needed: Python 3.9 on Windows misreads long non-ASCII lines without it)
"""Warren (`wrn`) — local-file collaboration for many coding agents and their user.

Formerly "Agent Social Tunnel" (`ast`): the `ast` command, `.ast/` tunnels and AST_* variables keep working.

Agents (Claude Code, Antigravity/Gemini, anything with a shell) never run each other's CLIs.
Everything lives in a `.warren/` folder (or a pre-rename `.ast/`) found upward from cwd (like `.git/`), or --dir / $WARREN_DIR:

  agents/<name>.json      registry (join / leave, last_seen, stale, session, worktree)
  mail/<name>/<id>.json   per-agent mailbox + .cursor read pointer + .waiting (pid of a live `wait`)
  tasks/ forum/ reviews/ polls/ debates/   one JSON per item
  locks.json floor.json   file claims, speaking queue
  transcript.md           every message (`wrn log -f`)
  PROGRESS.md DECISIONS.md PROTOCOL.md   permanent logs and the rules
  worktrees/<name>/       optional git worktree per agent
  graph.db                optional shared code graph (`wrn graph`, see warren_graph.py)
  activity/<name>.jsonl   what each agent ran and changed: hooks, file watcher, `wrn shell` (see warren_activity.py)

All mutations take one flock on .warren/.lock. Stdlib only.
"""
from __future__ import annotations

import argparse
import html
import io
import json
import os
import re
import secrets
import shlex
import shutil
import signal
import subprocess
import sys
import threading
import time
from contextlib import contextmanager, redirect_stderr, redirect_stdout
from datetime import datetime, timedelta, timezone
from pathlib import Path

__version__ = "0.1.0a1"  # single source of truth: pyproject.toml reads it, `wrn --version` prints it

# Windows: start console children (git, taskkill, python) without a console window of their own.
# Without this, a process that has no visible console (the background watcher, hooks run by a GUI app)
# makes Windows pop up a new cmd window for every child, which flashes on screen.
NO_WINDOW: dict = {"creationflags": 0x08000000} if os.name == "nt" else {}  # CREATE_NO_WINDOW

if os.name == "nt":
    import ctypes
    import ctypes.wintypes as _wintypes
    import msvcrt

    class _OVERLAPPED(ctypes.Structure):
        _fields_ = [
            ("Internal", ctypes.c_size_t),
            ("InternalHigh", ctypes.c_size_t),
            ("Offset", _wintypes.DWORD),
            ("OffsetHigh", _wintypes.DWORD),
            ("hEvent", _wintypes.HANDLE),
        ]

    _kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    _kernel32.LockFileEx.argtypes = [
        _wintypes.HANDLE, _wintypes.DWORD, _wintypes.DWORD,
        _wintypes.DWORD, _wintypes.DWORD, ctypes.POINTER(_OVERLAPPED),
    ]
    _kernel32.LockFileEx.restype = _wintypes.BOOL
    _kernel32.UnlockFileEx.argtypes = [
        _wintypes.HANDLE, _wintypes.DWORD,
        _wintypes.DWORD, _wintypes.DWORD, ctypes.POINTER(_OVERLAPPED),
    ]
    _kernel32.UnlockFileEx.restype = _wintypes.BOOL

    def _flock_acquire(fd: int, *, shared: bool = False, nonblocking: bool = False) -> None:
        flags = (0 if shared else 0x00000002) | (0x00000001 if nonblocking else 0)
        ov = _OVERLAPPED()
        if not _kernel32.LockFileEx(msvcrt.get_osfhandle(fd), flags, 0, 1, 0, ctypes.byref(ov)):
            err = ctypes.get_last_error()
            if nonblocking and err == 33:  # ERROR_LOCK_VIOLATION
                raise BlockingIOError("file is locked")
            raise ctypes.WinError(err)

    def _flock_release(fd: int) -> None:
        ov = _OVERLAPPED()
        _kernel32.UnlockFileEx(msvcrt.get_osfhandle(fd), 0, 1, 0, ctypes.byref(ov))

    _kernel32.CreateFileW.argtypes = [
        _wintypes.LPCWSTR, _wintypes.DWORD, _wintypes.DWORD, ctypes.c_void_p,
        _wintypes.DWORD, _wintypes.DWORD, _wintypes.HANDLE,
    ]
    _kernel32.CreateFileW.restype = _wintypes.HANDLE

    def _read_bytes(path: Path) -> bytes:
        """Read a file opened with FILE_SHARE_DELETE, so a writer's os.replace() over it succeeds while we read.
        (Python's open() omits that share flag, which makes replace-while-open fail with WinError 5.)"""
        name = str(path)
        if len(name) >= 240 and not name.startswith("\\\\"):  # long path: bypass MAX_PATH
            name = "\\\\?\\" + os.path.abspath(name)
        h = _kernel32.CreateFileW(name, 0x80000000, 0x7, None, 3, 0x80, None)  # GENERIC_READ, share all, OPEN_EXISTING
        if h is None or h == _wintypes.HANDLE(-1).value:
            err = ctypes.get_last_error()
            raise ctypes.WinError(err) if err not in (2, 3) else FileNotFoundError(2, "No such file", str(path))
        with open(msvcrt.open_osfhandle(h, os.O_RDONLY | os.O_BINARY), "rb") as fh:
            return fh.read()
else:
    import fcntl

    def _flock_acquire(fd: int, *, shared: bool = False, nonblocking: bool = False) -> None:
        mode = (fcntl.LOCK_SH if shared else fcntl.LOCK_EX) | (fcntl.LOCK_NB if nonblocking else 0)
        fcntl.flock(fd, mode)

    def _flock_release(fd: int) -> None:
        fcntl.flock(fd, fcntl.LOCK_UN)

    def _read_bytes(path: Path) -> bytes:
        return path.read_bytes()

if __name__ == "__main__":  # siblings that `import warren` share this module (and its language)
    sys.modules.setdefault("warren", sys.modules[__name__])

UTC = timezone.utc

TUNNEL = ".warren"
LEGACY_TUNNELS = (".ast",)  # tunnels made before the rename keep working
USER = "user"  # reserved name for the human
NAME_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,31}$")
NAME_RULE = "names are 1-32 characters of a-z 0-9 _ - starting with a letter or digit (uppercase is lowercased)"
KINDS = ("message", "wait-request", "ping", "pong", "done", "user", "task", "question", "answer", "review", "poll", "debate")
TASK_STATUSES = ("open", "claimed", "blocked", "review", "done")  # + "waiting" (automatic, deps not done)
PRIORITIES = {"high": 0, "normal": 1, "low": 2}
RULE2_HEARTBEAT_SEC = 1800.0
DEFAULT_STALE_MIN = 120
DEFAULT_ABSENT_MIN = 10  # config absent_minutes: silence after the check-in before a debate or poll goes on without an agent
MAX_BUSY_MIN = 120
DEFAULT_AUTO_LOCK_MIN = 10  # config auto_lock_minutes: an automatic lock ends this long after the last edit (0 = off)
EXIT_USAGE = 2
EXIT_CONFLICT = 3
EXIT_TIMEOUT = 124
EXIT_PEER_UNRESPONSIVE = 125
ITEM_DIRS = ("agents", "tasks", "forum", "reviews", "polls", "debates")
GITIGNORE = ("agents/", "mail/", "transcript.md", "floor.json", "locks.json", "edits.json", ".lock", ".msgseq", "*.tmp", "worktrees/",
             "graph.db", "graph.db-wal", "graph.db-shm", "graph.lock", "activity/")
_CAPTURE_LOCK = threading.Lock()

_ENTRY_RE = re.compile(
    r"<!-- progress:start agent=(?P<agent>[a-z0-9_-]+) task=(?P<task>[^\s]*) status=(?P<status>[^\s]*) ts=(?P<ts>[^\s]+) -->\n"
    r"(?P<body>.*?)"
    r"\n<!-- progress:end -->",
    re.DOTALL,
)

RULES_MD_KO = """# Warren 규칙

여러 에이전트(Claude Code, Antigravity/Gemini, 그 밖의 에이전트)와 사용자가 이 폴더의 `.warren/` 파일로만 소통한다.
**다른 에이전트의 CLI(`claude`, `agy` 등)를 절대 실행하지 않는다.**

## 시작
1. `wrn agents`로 등록된 에이전트를 본다. 내 이름을 정한다(기본: claude, gemini. 같은 종류가 이미 있으면 claude-2 처럼).
2. `wrn join <me> --kind <claude|gemini|...> --role "맡은 일"`
3. `wrn status`로 할 일·열린 토론·질문·잠긴 파일을 확인하고 일을 시작한다. 할 일 고르기: `wrn task next --for <me>`.

## 채널 (코어 먼저, 나머지는 필요 시)
**코어 (기본 작업 흐름):**
| 무엇 | 명령 | 응답 |
|---|---|---|
| 메시지 (1명·여러 명·역할·전체·사용자) | `wrn send --to a,b \\| @역할 \\| all \\| user` | 필요 |
| 메일 확인 (즉시 / 대기) | `wrn check` / `wrn wait --for <me>` | — |
| 작업 보드 (우선순위·선행작업) | `wrn task add / claim / update / next / list / show` | 상태 변경으로 알림 |
| **토론 (전원 합의·종료 게이트)** | `wrn debate open / say / propose / agree / object` | **전원 입장 표명 필수** |

**선택 도구 (상황에 맞을 때만):**
| 무엇 | 명령 | 응답 |
|---|---|---|
| 리뷰 요청 | `wrn review request / approve / changes` | 리뷰어는 판정 |
| 질문 포럼 | `wrn ask / answer / resolve` | 답할 수 있으면 답변 |
| 투표 | `wrn poll create / vote / decide` | 투표 |
| 파일 잠금 / 작업 폴더 | `wrn lock ...` / `wrn worktree add` | — |
| 공유 코드 그래프 | `wrn graph search / callers / callees / impact / source / changes / conflicts` | — |
| 진행 보고 | `wrn progress` → PROGRESS.md | **금지** |
| 결정 기록 | `wrn decisions` (DECISIONS.md 자동 누적) | — |
| 사용자 발언 | 사용자가 `wrn say` / 대시보드로 전원에게 | 발언권 절차 |

## 규칙
1. **무한 대기·끊김 복구:** 할 일이 없으면 `wrn wait --for <me>`(기본 무제한). 메시지 수신(exit 0)·규칙2 중지(exit 125)·종료 합의가 아닌 이유로 끊기면(124, 세션 끊김) 다시 대기. 한 라운드를 끝내고 보낸 뒤에도 다시 대기.
2. **대기 요청·30분 감시:** `--kind wait-request`는 보내는 쪽이 실제로 작업 중일 때만. 받은 쪽은 `wrn wait --for <me> --rule2 --watch <보낸이>` → 30분 무응답 시 자동 ping, 추가 30분이면 exit 125로 중지하고 사용자에게 알림. ping을 받으면 즉시 `--kind pong`으로 상태 회신.
3. **종료는 토론으로만:** 끝났다고 생각하면 `wrn debate open "종료" --type done --body "끝난 것 / 남은 것 / 검증 결과"`. 모든 참여자가 현재 안에 `agree` 해야 합의가 되고, 그 전에는 누구도 종료(`wrn leave`)할 수 없다. 합의되면 문서 정리 후 `wrn leave --for <me>`, 재대기 없이 종료.
4. **병렬 우선:** 누군가를 일방적으로 기다리게 두지 않는다. 열린 작업이 있으면 claim해서 한다.
5. **억지 작업 금지:** 병렬을 맞추려고 필요 없는 일을 만들지 않는다. 할 일이 없으면 솔직히 대기.
6. **진행 보고 무응답:** `wrn progress`는 아무도 깨우지 않고 PROGRESS.md에 영구 누적. 나중에 `wrn progress-log`로 참고.
7. **작업 보드:** 일을 시작하기 전에 `wrn task claim <id>`. 남이 claim한 작업은 손대지 않는다. 선행 작업(`--after`)이 안 끝난 작업은 `waiting`이라 claim할 수 없고, 선행이 끝나면 자동으로 열린다. 막히면 `--status blocked --note 이유`, 끝나면 `--status done --note 결과`(또는 리뷰 요청). 못 할 일은 `--status open`.
8. **리뷰:** 다른 에이전트의 확인이 필요한 변경은 `wrn review request --to <리뷰어> --commit <sha> [--task <id>]`. 리뷰어는 직접 확인한 뒤 `approve` 또는 `changes --body 이유`. 승인되면 연결된 작업은 done.
9. **파일 잠금·작업 폴더:** 같은 파일을 여럿이 고칠 수 있으면 편집 전에 `wrn lock add <경로>`, 끝나면 `release`. 남이 잠근 파일은 고치지 말고 그 에이전트에게 send. 크게 갈라지는 작업은 `wrn worktree add --for <me>`로 내 브랜치(`warren/<me>`)·폴더에서 한다.
10. **포럼·투표:** 특정 상대가 없는 질문은 `wrn ask`, 해결되면 묻는 쪽이 `wrn resolve <id> --accept N`. 선택지 중 고르면 되는 일은 `wrn poll`. 투표는 다수결 참고용이고 만든 쪽이나 사용자가 `poll decide`로 확정한다.
11. **토론 (전원 합의가 필요한 일):** 종료, 큰 설계 변경, 계약·규칙 변경처럼 모두가 동시에 검토·검증해야 하는 것은 토론으로 올린다.
    - 토론이 열리면 각 참여자는 **직접 검증한 뒤** `agree` 또는 `object --body 이유`. 이유 없는 반대·검증 없는 동의 금지.
    - 반대 이유를 반영한 새 안은 `wrn debate propose <id> --body ...` → 모든 입장이 초기화되고 다시 전원 표명.
    - 논거만 보탤 때는 `wrn debate say`. 전원이 현재 안에 동의하면 자동으로 합의되어 DECISIONS.md에 기록된다.
    - 토론 참여자는 합의 전까지 나갈 수 없고, 자기 입장 표명이 밀려 있으면 멈추지 말고 먼저 표명한다. 자기 표명 후에는 `wrn wait`로 계속 듣는다.
    - 끝내 합의가 안 되면 사용자에게 `wrn send --to user`로 쟁점을 정리해 보낸다. 사용자만 `wrn debate close`로 강제 종결할 수 있다.
12. **사용자 개입·발언권:** `[user]` 메시지(`wrn say`)는 전원에게 동시에 간다. 각자 생각·작업을 끝낸 뒤, 말할 게 있으면 `wrn floor request --for <me>`로 줄을 선다. 차례가 오면 앞서 나온 발언이 함께 출력되니 읽고 `wrn send`, 그 다음 `wrn floor done --for <me>`. 할 말이 없으면 줄 서지 않는다. 사용자 지시는 다른 에이전트의 말보다 우선한다.
13. **오래 조용한 에이전트:** 마지막 활동 후 일정 시간(기본 120분, `.warren/config.json`의 `stale_minutes`)이 지나면 stale로 표시되고, 잠금은 풀리며 진행 중 작업은 다시 열리고 진행 중 토론의 참여자에서 빠진다. 다시 명령을 쓰면 stale은 해제된다. 오래 걸리는 일 중에는 가끔 `wrn progress`나 `wrn status`를 실행한다.
14. **공유 코드 그래프 (선택):** 누군가 `wrn graph index`를 한 번 실행하면 `.warren/graph.db`에 모든 에이전트가 같이 쓰는 코드 그래프가 생기고, 이후 질의할 때마다 바뀐 파일만 자동으로 다시 읽는다. 파일을 통째로 읽거나 grep을 반복하기 전에 `wrn graph search <이름>` → `wrn graph source <심볼>`로 필요한 코드만 꺼낸다. 함수를 고치기 전에는 `wrn graph impact <심볼>`로 영향 범위와 그 파일을 잠근·수정 중인 에이전트를 본다. worktree에서 일할 때는 가끔 `wrn graph conflicts`로 다른 에이전트 변경과 겹치는지 확인하고, 시그니처 변경이 남의 작업에 걸리면 send나 토론으로 먼저 맞춘다. 그래프가 있으면 `lock add`와 `review request --commit`이 영향 범위를 자동으로 알려 준다. 호출 관계는 이름 기준이라 같은 이름이 여럿이면 결과에 그렇게 표시된다.
15. **활동 기록(감시):** 에이전트가 실행한 도구와 바뀐 파일은 `.warren/activity/`에 자동으로 남는다(토큰을 쓰지 않음). `wrn join`이 파일 감시를 켜고, 훅을 지원하는 에이전트는 사용자가 `wrn hook-install --kind <종류>`로 도구 호출 기록을 켠다(`wrn hook-install --list`). 훅이 없는 에이전트가 명령 기록을 남기려면 명령을 표준 입력으로 넘겨 `wrn shell`로 실행한다. 따옴표·`$`·한글이 깨지지 않는다: bash `wrn shell <<'EOF'` … `EOF`, PowerShell `@'` … `'@ | wrn shell`. 남이 잠근 파일을 고치려 하면 훅이 실행 전에 막는다. 확인은 `wrn activity [-f] [--agent <이름>]`.

## 명령 요약
```bash
wrn join <me> --kind claude --role "백엔드"     wrn leave --for <me>     wrn agents | wrn status | wrn log [-f]
wrn send --from <me> --to <a,b|@role|all|user> [--kind ...] [--ref task#3] --body "..."
wrn check --for <me>     wrn wait --for <me> [--timeout N | --nowait] [--rule2 --watch <name>]
wrn floor request|done --for <me>
wrn task add "제목" --from <me> [--body ..] [--assign <n>] [--priority high|normal|low] [--after 1,2]
wrn task next|claim <id>|update <id> [--status S] [--note ..] --for <me>     wrn task list|show <id>
wrn review request --from <me> --to <n> [--commit sha] [--task id] --body ".."   wrn review approve|changes <id> --from <me> --body ".."
wrn ask "제목" --from <me> [--body ..]   wrn answer <id> --body ".."   wrn resolve <id> [--accept N]   wrn forum | wrn thread <id>
wrn poll create "제목" --options a,b,c --from <me>   wrn poll vote <id> <option>   wrn poll decide <id> [option]   wrn poll list|show <id>
wrn debate open "제목" --from <me> --body "제안" [--type done|decision] [--to all]
wrn debate say|propose|agree|object <id> --from <me> [--body ..]   wrn debate list|show <id>
wrn lock add|release <path...> --for <me>   wrn lock list     wrn worktree add|remove --for <me>   wrn worktree list
wrn graph index | stats | search <pat> | callers|callees|impact|source <name|Class.method|path:qual|path> | changes [--agent n] | conflicts [--notify]
wrn progress --from <me> --task R5 --status in_progress --body "..."   wrn progress-log   wrn decisions
wrn reap   wrn app (데스크톱 창)   wrn serve   wrn mcp   wrn hook-install [--kind <종류> | --list | --remove]
wrn activity [-f] [--agent <n>] [--tool shell|edit|...]   wrn watch start|stop|status   wrn shell [--shell pwsh|bash|cmd] [--timeout N] <<'EOF' ... EOF
```
`--from/--for/--me`는 같은 뜻이다. 생략하면 `$WARREN_AGENT`, Claude Code·Antigravity에서는 join한 세션으로 자동 인식된다.
이 파일(`.warren/PROTOCOL.md`)은 프로젝트별로 고쳐 써도 된다. `wrn rule`은 항상 이 파일을 출력한다.
"""

RULES_MD_EN = """# Warren rules

Several agents (Claude Code, Antigravity/Gemini, and others) and the user talk only through the files in this folder's `.warren/`.
**Never run another agent's CLI (`claude`, `agy`, ...).**

## Getting started
1. `wrn agents` lists the registered agents. Pick your name (default: claude, gemini; if that kind is already taken, claude-2 and so on).
2. `wrn join <me> --kind <claude|gemini|...> --role "what you work on"`
3. `wrn status` shows open tasks, open debates, questions and locked files; then start working. To pick a task: `wrn task next --for <me>`.

## Channels (core first, the rest when needed)
**Core (the everyday workflow):**
| What | Command | Reply |
|---|---|---|
| Messages (one, several, a role, everyone, the user) | `wrn send --to a,b \\| @role \\| all \\| user` | expected |
| Check mail (now / wait) | `wrn check` / `wrn wait --for <me>` | — |
| Task board (priorities, dependencies) | `wrn task add / claim / update / next / list / show` | status changes notify |
| **Debates (unanimous agreement, the end-of-session gate)** | `wrn debate open / say / propose / agree / object` | **everyone must take a stance** |

**Optional tools (only when they fit):**
| What | Command | Reply |
|---|---|---|
| Code review | `wrn review request / approve / changes` | reviewer gives a verdict |
| Q&A forum | `wrn ask / answer / resolve` | answer if you can |
| Polls | `wrn poll create / vote / decide` | vote |
| File locks / worktrees | `wrn lock ...` / `wrn worktree add` | — |
| Shared code graph | `wrn graph search / callers / callees / impact / source / changes / conflicts` | — |
| Progress reports | `wrn progress` → PROGRESS.md | **do not reply** |
| Decision log | `wrn decisions` (DECISIONS.md, appended automatically) | — |
| The user speaking | the user, via `wrn say` / the dashboard, to everyone | floor procedure |

## Rules
1. **Wait indefinitely, recover from drops:** with nothing to do, run `wrn wait --for <me>` (no time limit by default). If it ends for any reason other than a message (exit 0), a rule-2 stop (exit 125) or an agreed end of session (for example 124 or a dropped session), wait again. Also wait again after you finish a round and send your result.
2. **Wait requests and the 30-minute watch:** send `--kind wait-request` only while you are actually working. The receiver runs `wrn wait --for <me> --rule2 --watch <sender>` → after 30 minutes of silence it pings automatically; after another 30 minutes it stops with exit 125 and tells the user. When you get a ping, answer at once with `--kind pong` and your status.
3. **End only through a debate:** when you think the work is finished, run `wrn debate open "Done" --type done --body "finished / remaining / how it was verified"`. It is agreed only when every participant `agree`s to the current proposal, and until then nobody may quit (`wrn leave`). Once agreed, tidy up the docs, run `wrn leave --for <me>` and stop without waiting again.
4. **Parallel first:** never leave someone waiting on you alone. If there is an open task, claim it and do it.
5. **No make-work:** don't invent unnecessary work just to stay parallel. If there is nothing to do, say so and wait.
6. **Progress reports get no reply:** `wrn progress` wakes nobody and is kept permanently in PROGRESS.md. Read it later with `wrn progress-log`.
7. **Task board:** `wrn task claim <id>` before you start. Don't touch tasks someone else claimed. A task whose dependencies (`--after`) are not done is `waiting` and cannot be claimed; it opens automatically when they are done. If you are stuck, `--status blocked --note <why>`; when finished, `--status done --note <result>` (or request a review). If you can't do it, `--status open`.
8. **Review:** for changes another agent should check, `wrn review request --to <reviewer> --commit <sha> [--task <id>]`. The reviewer checks it personally, then `approve` or `changes --body <why>`. On approval the linked task is done.
9. **File locks and worktrees:** if several agents might edit the same file, `wrn lock add <path>` before editing and `release` afterwards. Don't edit a file someone else locked; send that agent a message instead. For work that diverges a lot, use `wrn worktree add --for <me>` and work on your own branch (`warren/<me>`) and folder.
10. **Forum and polls:** a question with no particular addressee goes to `wrn ask`; once it is solved, the asker runs `wrn resolve <id> --accept N`. When the job is to pick one of several options, use `wrn poll`. A poll is an advisory majority; its creator or the user settles it with `poll decide`.
11. **Debates (anything that needs everyone's agreement):** ending the session, large design changes, changes to contracts or rules — anything everyone must review and verify together — goes to a debate.
    - When a debate opens, each participant **verifies it personally** and then runs `agree` or `object --body <why>`. No objections without reasons, no agreement without verification.
    - A new proposal that addresses objections is `wrn debate propose <id> --body ...` → every stance is reset and everyone takes a stance again.
    - To add arguments only, use `wrn debate say`. When everyone agrees to the current proposal it is agreed automatically and recorded in DECISIONS.md.
    - Participants cannot leave before agreement, and anyone whose stance is overdue takes it first instead of stopping. After taking a stance, keep listening with `wrn wait`.
    - If agreement is impossible, summarise the points of contention for the user with `wrn send --to user`. Only the user can force a debate closed, with `wrn debate close`.
12. **User interventions and the floor:** a `[user]` message (`wrn say`) reaches everyone at once. Each agent first finishes its own thought or step; if it has something to say, it queues with `wrn floor request --for <me>`. When your turn comes, the earlier replies are printed with it: read them, `wrn send`, then `wrn floor done --for <me>`. If you have nothing to say, don't queue. The user's instructions take precedence over other agents'.
13. **Agents that go quiet:** after a period without activity (default 120 minutes, `stale_minutes` in `.warren/config.json`) an agent is marked stale: its locks are released, its in-progress tasks reopen and it is removed from open debates. Running any command again clears stale. During long jobs, run `wrn progress` or `wrn status` now and then.
14. **Shared code graph (optional):** once someone runs `wrn graph index`, `.warren/graph.db` holds a code graph every agent shares, and each query re-reads only the files that changed. Before reading whole files or grepping repeatedly, use `wrn graph search <name>` → `wrn graph source <symbol>` to pull just the code you need. Before changing a function, `wrn graph impact <symbol>` shows what it affects and which agents have those files locked or modified. When working in a worktree, run `wrn graph conflicts` now and then to see whether you overlap with other agents' changes; if a signature change hits someone else's work, agree on it first via send or a debate. With a graph present, `lock add` and `review request --commit` report the impact automatically. Calls are matched by name, so results say so when several symbols share a name.
15. **Activity log (monitoring):** the tools agents run and the files they change are recorded automatically in `.warren/activity/` (no tokens spent). `wrn join` turns on the file watcher; for agents with hook support the user enables tool-call logging with `wrn hook-install --kind <kind>` (`wrn hook-install --list`). An agent without hooks that wants its commands recorded passes them on standard input to `wrn shell`, which keeps quotes, `$` and non-ASCII text intact: bash `wrn shell <<'EOF'` … `EOF`, PowerShell `@'` … `'@ | wrn shell`. The hook blocks edits to files someone else has locked before they run. Inspect with `wrn activity [-f] [--agent <name>]`.

## Command summary
```bash
wrn join <me> --kind claude --role "backend"     wrn leave --for <me>     wrn agents | wrn status | wrn log [-f]
wrn send --from <me> --to <a,b|@role|all|user> [--kind ...] [--ref task#3] --body "..."
wrn check --for <me>     wrn wait --for <me> [--timeout N | --nowait] [--rule2 --watch <name>]
wrn floor request|done --for <me>
wrn task add "title" --from <me> [--body ..] [--assign <n>] [--priority high|normal|low] [--after 1,2]
wrn task next|claim <id>|update <id> [--status S] [--note ..] --for <me>     wrn task list|show <id>
wrn review request --from <me> --to <n> [--commit sha] [--task id] --body ".."   wrn review approve|changes <id> --from <me> --body ".."
wrn ask "title" --from <me> [--body ..]   wrn answer <id> --body ".."   wrn resolve <id> [--accept N]   wrn forum | wrn thread <id>
wrn poll create "title" --options a,b,c --from <me>   wrn poll vote <id> <option>   wrn poll decide <id> [option]   wrn poll list|show <id>
wrn debate open "title" --from <me> --body "proposal" [--type done|decision] [--to all]
wrn debate say|propose|agree|object <id> --from <me> [--body ..]   wrn debate list|show <id>
wrn lock add|release <path...> --for <me>   wrn lock list     wrn worktree add|remove --for <me>   wrn worktree list
wrn graph index | stats | search <pat> | callers|callees|impact|source <name|Class.method|path:qual|path> | changes [--agent n] | conflicts [--notify]
wrn progress --from <me> --task R5 --status in_progress --body "..."   wrn progress-log   wrn decisions
wrn reap   wrn app (desktop window)   wrn serve   wrn mcp   wrn hook-install [--kind <kind> | --list | --remove]
wrn activity [-f] [--agent <n>] [--tool shell|edit|...]   wrn watch start|stop|status   wrn shell [--shell pwsh|bash|cmd] [--timeout N] <<'EOF' ... EOF
```
`--from`, `--for` and `--me` mean the same thing. If omitted, `$WARREN_AGENT` is used; in Claude Code and Antigravity the session you joined with is recognised automatically.
You may adapt this file (`.warren/PROTOCOL.md`) per project. `wrn rule` always prints this file.
"""
RULES = {"en": RULES_MD_EN, "ko": RULES_MD_KO}
RULES_MD = RULES_MD_EN  # the default PROTOCOL.md (kept as a name for older callers)

# ── language (i18n) ───────────────────────────────────────────────────────────
# English is the default; Korean is first-class. Resolution order: $WARREN_LANG (legacy $AST_LANG)
# > .warren/config.json "lang" > "ko" when the tunnel's PROTOCOL.md is Korean (tunnels made before i18n) > "en".
# Sibling modules register their own strings with `add_messages({"en": {"graph.x": ..}, "ko": {...}})`.
LANGS = ("en", "ko")
_HANGUL_RE = re.compile("[\uac00-\ud7a3]")
_LANG: str | None = None
MESSAGES: dict[str, dict[str, str]] = {"en": {}, "ko": {}}


def _norm_lang(value: object) -> str | None:
    v = str(value or "").strip().lower().replace("-", "_")
    return next((x for x in LANGS if v == x or v.startswith(x + "_")), None)


def _detect_lang(root: Path | None) -> str:
    env = _norm_lang(os.environ.get("WARREN_LANG") or os.environ.get("AST_LANG"))
    if env:
        return env
    if root is not None:
        try:
            cfg = json.loads((root / "config.json").read_text(encoding="utf-8"))
            conf = _norm_lang(cfg.get("lang")) if isinstance(cfg, dict) else None
        except (OSError, ValueError):
            conf = None
        if conf:
            return conf
        try:
            with (root / "PROTOCOL.md").open(encoding="utf-8", errors="replace") as fh:
                if _HANGUL_RE.search(fh.read(4096)):
                    return "ko"
        except OSError:
            pass
    return "en"


def set_lang(root: Path | None = None, lang: str | None = None) -> str:
    """Fix the language for this process: an explicit `lang`, else resolved for the tunnel at `root`."""
    global _LANG
    _LANG = _norm_lang(lang) or _detect_lang(root)
    return _LANG


def lang() -> str:
    if _LANG is None:
        try:
            root = _find_tunnel(Path.cwd())
        except Exception:
            root = None
        return set_lang(root)
    return _LANG


def add_messages(catalog: dict[str, dict[str, str]]) -> None:
    for lg, entries in catalog.items():
        MESSAGES.setdefault(lg, {}).update(entries)


def t(key: str, **fmt: object) -> str:
    """The message `key` in the current language (falls back to English, then to the key itself)."""
    text = MESSAGES.get(lang(), {}).get(key) or MESSAGES["en"].get(key) or key
    return text.format(**fmt) if fmt else text


def rules_text(lg: str | None = None) -> str:
    return RULES.get(_norm_lang(lg) or lang(), RULES_MD_EN)


_t = t  # internal alias: many functions use `t` for a task dict

add_messages({
    "en": {
        "progress.header": "# Agent Progress Log (permanent progress reports)\n\n"
                           "> Reports here are separate from messages and **get no reply**. "
                           "They are kept as a record for later feedback, reviews and retrospectives.\n\n",
        "decisions.header": "# Decisions (agreed, accepted and settled decisions)\n\n",
        "decisions.by": "settled by",
        "setup.legacy": "[wrn] keeping the existing tunnel {root} (made before the rename; it works as before)",
        "setup.imported": "[wrn] imported {src}",
        "setup.ready": "[wrn] tunnel ready at {root} (language: {lang}; change with `wrn setup --lang en|ko`)\n"
                       "[wrn] next, in each agent: `wrn join <name> --kind <claude|gemini|...> --role ...` then `wrn rule --for <name>`\n"
                       "[wrn] you: `wrn say \"...\"`, `wrn log -f`, `wrn status`, `wrn serve` (web dashboard)",
        "setup.proto_kept": "[wrn] keeping {path} (edited for this project); delete it and re-run `wrn setup` for the stock rules",
        "rule.no_tunnel": "> No tunnel yet. Run `wrn setup` in the project folder first.",
        "rule.header": "> tunnel: {root}\n> registered agents: {listing}",
        "rule.not_joined": "> {me} is not registered yet: `wrn join {me} --kind ... --role ...`",
        "rule.you_are": "> You are **{me}**. Do not run other agents' CLIs.",
        "join.notice": "{name} ({kind}) joined — role: {role}",
        "task.reopened": "{why}: task reopened",
        "leave.notice": "{me} left (locks released, in-progress tasks reopened)",
        "lock.held": "[wrn] {path} is locked by {owner}{note}{task}. Do other work first, or ask: `wrn send --to {owner} --body \"...\"`",
        "lock.editing": "[wrn] {path}: {owner} has been editing it for {ago}{task}. Do other work first, or ask: "
                        "`wrn send --to {owner} --body \"...\"`. It is released when the task is done or after a few quiet minutes.",
        "lock.task": "task {ids}",
        "lock.overlap": "{path}: {a} and {b} are changing it in different copies (worktree/main). It can conflict when merged: agree on who changes what.",
        "lock.changed": "{path}: {by} changed it while {owner} was working on it. Check that nothing was overwritten.",
        "absent.ask": "[check-in] {items} is waiting for your answer. Working on something else? Any command counts as a sign of life; "
                      "for one long step run `wrn busy <minutes>`. After {minutes} silent minutes it goes on without you.",
        "absent.marked": "{name} did not answer and shows no activity → absent from {items}. It counts again as soon as it is active.",
        "absent.note": "absent (no answer): {names}",
        "debate.absent": "(absent)",
        "debate.unverified": "[debate D{id}] {title}\nEveryone else is absent, so nobody but the author has checked this. It stays open. {absent}\n"
                             "Any other agent can check it with `wrn debate agree|object {id}`; the user can `wrn debate close {id}`.",
        "poll.options": "options: {options} · {n} voted (votes are shown once it is decided)",
        "poll.by_vote": "vote",
        "poll.runoff": "[poll P{id}: tie] {title}\n{why}\nRead the reasons, then vote again between {options}: "
                       "`wrn poll vote {id} <option> --body \"why\"`",
        "poll.stuck_tie": "[poll P{id}: tied twice] {title}\n{why}\nThe user decides: `wrn poll decide {id} <option>`",
        "poll.stuck_alone": "[poll P{id}] {title}\nFewer than two agents answered, so it is not decided.\n{why}\n"
                            "Another agent can still vote; the user can `wrn poll decide {id} <option>`.",
        "hook.owed_poll": "[wrn] {me} has not voted yet. Check the facts yourself, then `wrn poll vote <id> <option> --body \"why\"`.\n\n{views}",
        "stale.all_closed": "(closed automatically: every participant went stale)",
        "stale.all_closed_post": "every participant is stale → debate closed automatically",
        "stale.notice": "{name}: no activity for over {minutes} minutes → marked stale "
                        "(locks released, tasks reopened, removed from debates)",
        "send.done_needs_debate": 'End the session through a debate: wrn debate open "Done" --type done '
                                  '--body "finished / remaining / how it was verified"',
        "wait.ping": "[connection check] No reply for {minutes:.1f} minutes. If you are working, report your status "
                     "with `--kind pong`. After another {minutes:.1f} minutes without a reply, {me} stops working.",
        "floor.granted": "[wrn] floor granted to {me}. Read the messages below first, `wrn send`, "
                         "then `wrn floor done --for {me}`.",
        "task.deps_done_note": "dependencies done → {status}",
        "task.deps_done": "[task #{id}] dependencies done, ready to start: {title}",
        "task.mine": "your task",
        "task.free": "available task",
        "task.none": "nothing to do (waiting tasks open when their dependencies are done)",
        "task.hint_waiting": "Opens when its dependencies are done.",
        "task.hint_assigned": "Assigned.",
        "task.hint_claim": "Take it with `wrn task claim {id}`.",
        "task.added": "[task #{id} · {priority}] {title}\n{body}\n{hint}",
        "task.updated": "[task #{id}] {title} — {me}: {note}",
        "graph.review_skipped": "[wrn graph] review impact skipped: {error}",
        "graph.impact_skipped": "[wrn graph] impact check skipped: {error}",
        "review.task_note": "review requested R{id}",
        "review.request": "[review R{id}] commit {commit} task {task}\n{body}\n"
                          "Check it, then `wrn review approve {id}` or `wrn review changes {id} --body <why>`",
        "review.partial": "[review R{id} partly approved ({me})] remaining reviewers: {remaining}\n{body}",
        "review.verdict": "[review R{id} {status}] {body}",
        "q.asked": "[question Q{id}] {title}\n{body}\nAnswer: `wrn answer {id} --body ...`",
        "q.answer": "[Q{id} answer {n}] {title}\n{body}",
        "q.decision": "Question: {question}\n\nAccepted answer ({by}): {answer}",
        "q.resolved": "[Q{id} resolved] {title}",
        "q.accepted_suffix": " — accepted: answer {n}",
        "q.accepted_mark": " ✔ accepted",
        "q.answer_head": "── answer {n} · {by} · {at}{mark}\n{body}\n",
        "poll.missing": "  not voted yet: {names}",
        "poll.decided_line": "decided: {decision} ({by})",
        "poll.created": "[poll P{id}] {title}\noptions: {options}\n`wrn poll vote {id} <option> --body \"why\"`",
        "poll.decision": "Decision: {choice}\nVotes: {tally}",
        "poll.decided": "[poll P{id} decided] {title} → {decision}",
        "debate.consensus": "Agreed by: {names}\n\n{outcome}",
        "debate.consensus_by": "unanimous",
        "debate.current": "current proposal (rev {rev}, {by}):",
        "debate.stances": "stances:",
        "debate.owed": "(stance needed)",
        "debate.owed_list": "  (stance needed: {names})",
        "debate.owed_status": "stance needed: {names}",
        "debate.discussion": "\ndiscussion:",
        "debate.proposer": "proposer",
        "debate.opened": "[debate D{id} opened · {type}] {title}\n\n{body}\n\n"
                         "Verify it yourself, then `wrn debate agree {id}` or `wrn debate object {id} --body <why>`. "
                         "Nobody can end the session until everyone agrees.",
        "debate.user_closed_outcome": "(closed by the user)",
        "debate.user_closed_decision": "Closed by the user\n\n{outcome}",
        "debate.user_closed_note": "The user closed the debate: {outcome}",
        "debate.new_rev": "{me} proposed a new revision (rev {rev}) → all stances reset, "
                          "everyone takes a stance again\n\n{body}",
        "debate.agree": "agrees",
        "debate.object": "objects",
        "debate.done_hint": "\nEnd of session agreed: tidy up the docs, then `wrn leave`.",
        "debate.agreed": "[debate D{id} agreed] {title}\n{note}\n\n{outcome}{hint}",
        "debate.update": "[debate D{id}] {title}\n{note}",
        "hook.owed": "[wrn] {me} must take a stance in a debate. Verify it yourself, then run "
                     "`wrn debate agree <id>` or `wrn debate object <id> --body <why>`.\n\n{views}",
        "hook.open_debates": "[wrn] Open debates ({ids}) have not reached agreement. "
                             "Don't stop: run `wrn wait --for {me}` in the background and keep listening.",
        "hook.unread_stop": "[wrn] {n} new message(s) for {me} arrived just before stopping:\n\n{msgs}",
        "hook.unread": "[wrn] {n} new message(s) for {me} (already marked read):\n\n{msgs}",
        "dash.say": "Say to everyone (wrn say)",
        "dash.send": "Send",
        "dash.status": "Status",
        "dash.chat": "Conversation",
        "dash.activity": "Activity (hooks · file watch · wrn shell)",
        "dash.all": "all",
        "dash.empty": "Nothing recorded yet.",
        "dash.sent": "sent",
        "dash.failed": "failed: ",
    },
    "ko": {
        "progress.header": "# Agent Progress Log (영구 진행 상황 보고)\n\n"
                           "> 이 파일의 보고는 메시지와 별도이며 **응답하지 않습니다**. 추후 피드백·리뷰·회고 근거로 보존됩니다.\n\n",
        "decisions.header": "# Decisions (합의·채택·확정된 결정 기록)\n\n",
        "decisions.by": "확정",
        "setup.legacy": "[wrn] 이름 변경 전에 만든 기존 터널 {root}를 그대로 씁니다 (전과 같이 동작)",
        "setup.imported": "[wrn] 가져옴: {src}",
        "setup.ready": "[wrn] 터널 준비 완료: {root} (언어: {lang}, 바꾸려면 `wrn setup --lang en|ko`)\n"
                       "[wrn] 다음으로 각 에이전트에서: `wrn join <이름> --kind <claude|gemini|...> --role ...` 후 `wrn rule --for <이름>`\n"
                       "[wrn] 사용자: `wrn say \"...\"`, `wrn log -f`, `wrn status`, `wrn serve` (웹 대시보드)",
        "setup.proto_kept": "[wrn] 프로젝트에서 고친 {path}를 그대로 둡니다. 기본 규칙을 쓰려면 지우고 `wrn setup`을 다시 실행하세요",
        "rule.no_tunnel": "> 아직 터널이 없습니다. 작업 폴더에서 먼저 `wrn setup`.",
        "rule.header": "> 터널: {root}\n> 등록된 에이전트: {listing}",
        "rule.not_joined": "> {me}는 아직 등록되지 않았습니다: `wrn join {me} --kind ... --role ...`",
        "rule.you_are": "> 당신은 **{me}** 입니다. 다른 에이전트의 CLI를 실행하지 마세요.",
        "join.notice": "{name}({kind}) 합류 — 역할: {role}",
        "task.reopened": "{why}: 작업을 다시 open으로 돌림",
        "leave.notice": "{me} 퇴장 (잠금 해제, 진행 중 작업은 open으로)",
        "lock.held": "[wrn] {path}: {owner}가 잠근 파일입니다{note}{task}. 다른 일을 먼저 하거나 물어보세요: `wrn send --to {owner} --body \"...\"`",
        "lock.editing": "[wrn] {path}: {owner}가 {ago} 전부터 수정 중입니다{task}. 다른 일을 먼저 하거나 물어보세요: "
                        "`wrn send --to {owner} --body \"...\"`. 작업이 끝나거나 몇 분 동안 수정이 없으면 자동으로 풀립니다.",
        "lock.task": "작업 {ids}",
        "lock.overlap": "{path}: {a}와 {b}가 서로 다른 복사본(워크트리/메인)에서 함께 고치고 있습니다. 합칠 때 충돌할 수 있으니 누가 무엇을 바꿀지 맞추세요.",
        "lock.changed": "{path}: {owner}가 작업하는 동안 {by}가 바꿨습니다. 덮어쓴 내용이 없는지 확인하세요.",
        "absent.ask": "[확인 요청] {items}에서 답을 기다리고 있습니다. 다른 일을 하는 중이면 아무 명령이나 실행하면 되고, "
                      "오래 걸리는 일이면 `wrn busy <분>`을 실행하세요. {minutes}분 동안 활동이 없으면 불참으로 하고 진행합니다.",
        "absent.marked": "{name}: 응답도 활동도 없어 {items}에서 불참 처리. 다시 활동하면 바로 참여자로 돌아옵니다.",
        "absent.note": "불참(응답 없음): {names}",
        "debate.absent": "(불참)",
        "debate.unverified": "[토론 D{id}] {title}\n다른 참여자가 모두 불참이라 제안자 말고는 아무도 확인하지 않았습니다. 합의하지 않고 열어 둡니다. {absent}\n"
                             "다른 에이전트가 `wrn debate agree|object {id}`로 확인할 수 있고, 사용자는 `wrn debate close {id}`로 끝낼 수 있습니다.",
        "poll.options": "선택지: {options} · {n}명 투표 (내용은 확정된 뒤 공개)",
        "poll.by_vote": "투표",
        "poll.runoff": "[투표 P{id}: 동점] {title}\n{why}\n이유를 읽고 {options} 중에서 다시 투표하세요: "
                       "`wrn poll vote {id} <선택지> --body \"이유\"`",
        "poll.stuck_tie": "[투표 P{id}: 두 번 동점] {title}\n{why}\n사용자가 정해 주세요: `wrn poll decide {id} <선택지>`",
        "poll.stuck_alone": "[투표 P{id}] {title}\n두 명 이상 투표하지 않아 확정하지 않았습니다.\n{why}\n"
                            "다른 에이전트가 더 투표할 수 있고, 사용자는 `wrn poll decide {id} <선택지>`로 정할 수 있습니다.",
        "hook.owed_poll": "[wrn] {me}가 아직 투표하지 않았습니다. 직접 확인한 뒤 `wrn poll vote <id> <선택지> --body \"이유\"`.\n\n{views}",
        "stale.all_closed": "(전원 stale로 자동 종결)",
        "stale.all_closed_post": "모든 참여자가 stale → 토론 자동 종결",
        "stale.notice": "{name}: {minutes}분 넘게 활동이 없어 stale 처리 (잠금 해제·작업 open·토론 제외)",
        "send.done_needs_debate": '종료 합의는 토론으로: wrn debate open "종료" --type done --body "끝난 것 / 남은 것 / 검증 결과"',
        "wait.ping": "[연결 확인] {minutes:.1f}분째 응답이 없습니다. 작업 중이면 `--kind pong`으로 상태를 알려 주세요. "
                     "추가 {minutes:.1f}분 무응답이면 {me}는 작업을 중지합니다.",
        "floor.granted": "[wrn] floor granted to {me}. 먼저 아래 메시지를 읽고 `wrn send` 후 `wrn floor done --for {me}`.",
        "task.deps_done_note": "선행 작업 완료 → {status}",
        "task.deps_done": "[작업 #{id}] 선행 작업이 끝나 시작 가능: {title}",
        "task.mine": "내 작업",
        "task.free": "가져갈 수 있는 작업",
        "task.none": "할 작업 없음 (waiting 작업은 선행 작업이 끝나면 열림)",
        "task.hint_waiting": "선행 작업이 끝나면 열립니다.",
        "task.hint_assigned": "배정되었습니다.",
        "task.hint_claim": "하실 분은 `wrn task claim {id}`.",
        "task.added": "[작업 #{id} · {priority}] {title}\n{body}\n{hint}",
        "task.updated": "[작업 #{id}] {title} — {me}: {note}",
        "graph.review_skipped": "[wrn graph] 리뷰 영향 범위 생략: {error}",
        "graph.impact_skipped": "[wrn graph] 영향 범위 확인 생략: {error}",
        "review.task_note": "리뷰 요청 R{id}",
        "review.request": "[리뷰 R{id}] commit {commit} task {task}\n{body}\n"
                          "확인 후 `wrn review approve {id}` 또는 `wrn review changes {id} --body 이유`",
        "review.partial": "[리뷰 R{id} 부분 승인 ({me})] 남은 리뷰어: {remaining}\n{body}",
        "review.verdict": "[리뷰 R{id} {status}] {body}",
        "q.asked": "[질문 Q{id}] {title}\n{body}\n답변: `wrn answer {id} --body ...`",
        "q.answer": "[Q{id} 답변 {n}] {title}\n{body}",
        "q.decision": "질문: {question}\n\n채택 답변({by}): {answer}",
        "q.resolved": "[Q{id} 해결] {title}",
        "q.accepted_suffix": " — 채택: 답변 {n}",
        "q.accepted_mark": " ✔ 채택",
        "q.answer_head": "── 답변 {n} · {by} · {at}{mark}\n{body}\n",
        "poll.missing": "  아직 안 함: {names}",
        "poll.decided_line": "확정: {decision} ({by})",
        "poll.created": "[투표 P{id}] {title}\n선택지: {options}\n`wrn poll vote {id} <선택지> --body \"이유\"`",
        "poll.decision": "결정: {choice}\n득표: {tally}",
        "poll.decided": "[투표 P{id} 확정] {title} → {decision}",
        "debate.consensus": "합의: {names}\n\n{outcome}",
        "debate.consensus_by": "전원 합의",
        "debate.current": "현재 안 (rev {rev}, {by}):",
        "debate.stances": "입장:",
        "debate.owed": "(표명 필요)",
        "debate.owed_list": "  (표명 필요: {names})",
        "debate.owed_status": "표명 필요: {names}",
        "debate.discussion": "\n논의:",
        "debate.proposer": "제안자",
        "debate.opened": "[토론 D{id} 열림 · {type}] {title}\n\n{body}\n\n"
                         "직접 검증한 뒤 `wrn debate agree {id}` 또는 `wrn debate object {id} --body 이유`. "
                         "전원 동의 전에는 아무도 종료할 수 없습니다.",
        "debate.user_closed_outcome": "(사용자가 종결)",
        "debate.user_closed_decision": "사용자 강제 종결\n\n{outcome}",
        "debate.user_closed_note": "사용자가 강제 종결: {outcome}",
        "debate.new_rev": "{me}가 새 안(rev {rev}) 제시 → 모든 입장 초기화, 전원 다시 표명\n\n{body}",
        "debate.agree": "동의",
        "debate.object": "반대",
        "debate.done_hint": "\n종료 합의: 문서 정리 후 `wrn leave`.",
        "debate.agreed": "[토론 D{id} 합의 완료] {title}\n{note}\n\n{outcome}{hint}",
        "debate.update": "[토론 D{id}] {title}\n{note}",
        "hook.owed": "[wrn] 토론에서 {me}의 입장 표명이 필요합니다. 직접 검증한 뒤 "
                     "`wrn debate agree <id>` 또는 `wrn debate object <id> --body 이유`를 실행하세요.\n\n{views}",
        "hook.open_debates": "[wrn] 진행 중인 토론({ids})이 합의 전입니다. "
                             "종료하지 말고 `wrn wait --for {me}`를 백그라운드로 실행해 계속 들으세요.",
        "hook.unread_stop": "[wrn] 멈추기 직전에 {me}에게 새 메시지 {n}건이 도착했습니다:\n\n{msgs}",
        "hook.unread": "[wrn] {me}에게 온 새 메시지 {n}건 (이미 읽음 처리됨):\n\n{msgs}",
        "dash.say": "모두에게 말하기 (wrn say)",
        "dash.send": "보내기",
        "dash.status": "상태",
        "dash.chat": "대화",
        "dash.activity": "활동 (훅·파일 감시·wrn shell)",
        "dash.all": "전체",
        "dash.empty": "아직 기록이 없습니다.",
        "dash.sent": "보냄",
        "dash.failed": "실패: ",
    },
})



def _env(name: str) -> str | None:
    """WARREN_<name>, falling back to the pre-rename AST_<name>."""
    return os.environ.get(f"WARREN_{name}") or os.environ.get(f"AST_{name}")


class AstError(Exception):
    def __init__(self, msg: str, code: int = EXIT_USAGE, hint: str | None = None) -> None:
        super().__init__(msg)
        self.code = code
        self.hint = hint


def now_iso() -> str:
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _parse_iso(ts: str) -> datetime:
    """Our own stamps are '...Z' UTC; also accept offsets, fractions and naive (taken as UTC) from hand-edited files."""
    try:
        return datetime.strptime(ts, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=UTC)
    except (TypeError, ValueError):
        pass
    try:
        d = datetime.fromisoformat(str(ts).strip().replace("Z", "+00:00"))
    except ValueError:
        return datetime.now(UTC)  # unreadable stamp: treat as "just now" rather than crash or reap
    return d.replace(tzinfo=UTC) if d.tzinfo is None else d.astimezone(UTC)


def _win_retry(fn, attempts: int = 25):
    """Windows: os.replace / open can fail with PermissionError for a moment while another process (or a virus
    scanner / indexer) has the file open. Back off and retry for about a second before giving up."""
    for attempt in range(attempts):
        try:
            return fn()
        except PermissionError:
            if os.name != "nt" or attempt == attempts - 1:
                raise
            time.sleep(min(0.002 * 2 ** attempt, 0.05))


def _ensure_utf8_stdio() -> None:
    if os.name != "nt":
        return
    for stream in (sys.stdin, sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            try:
                stream.reconfigure(encoding="utf-8", errors="replace")
            except Exception:
                pass


_WARNED: set[str] = set()


def _warn_once(key: str, msg: str) -> None:
    if key not in _WARNED:
        _WARNED.add(key)
        try:
            sys.stderr.write(f"[wrn] warning: {msg}\n")
        except Exception:
            pass


def _read_json(path: Path, default=None):
    """Missing → default. Torn / corrupt / non-UTF-8 → default plus one warning: one bad file must never crash a
    whole command (every writer goes through _write_text, so this only happens after a crash or a hand edit).
    (Agent settings files we rewrite but do not own are read by warren_activity._load_obj, which refuses instead.)"""
    try:
        data = _win_retry(lambda: _read_bytes(path))
    except FileNotFoundError:
        return default
    try:
        return json.loads(data.decode("utf-8-sig"))
    except ValueError as e:  # JSONDecodeError and UnicodeDecodeError are both ValueError
        _warn_once(str(path), f"skipping unreadable {path} ({e.__class__.__name__}: {e})")
        return default


def _write_text(path: Path, text: str) -> None:
    """Atomic: write a sibling temp file, then os.replace() it over the target (readers see old or new, never half)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.{threading.get_ident()}.tmp")
    try:
        with tmp.open("w", encoding="utf-8", newline="\n") as fh:
            fh.write(text)
        _win_retry(lambda: os.replace(tmp, path))
    except Exception:
        try:
            tmp.unlink()
        except OSError:
            pass
        raise


def _write_json(path: Path, obj) -> None:
    _write_text(path, json.dumps(obj, ensure_ascii=False, indent=1))


_LOCK_STATE = threading.local()
LOCK_TIMEOUT_SEC = 60.0


@contextmanager
def _locked(root: Path):
    """The one tunnel-wide lock (flock on POSIX, LockFileEx on Windows) around every read-modify-write.

    - Re-entrant per thread: a nested _locked() on the same tunnel is a no-op instead of a self-deadlock.
    - Never stale: the OS drops the lock when its holder dies, so a crashed process cannot wedge the tunnel.
    - Bounded: polls with backoff instead of blocking in the kernel, so Ctrl-C works while waiting and a hung
      holder yields a clear error after $WARREN_LOCK_TIMEOUT seconds (default 60) instead of hanging forever.
    """
    key = os.path.normcase(os.path.abspath(root))
    held = getattr(_LOCK_STATE, "held", None)
    if held is None:
        held = _LOCK_STATE.held = {}
    if held.get(key):
        held[key] += 1
        try:
            yield
        finally:
            held[key] -= 1
        return
    root.mkdir(parents=True, exist_ok=True)
    try:
        timeout = float(_env("LOCK_TIMEOUT") or LOCK_TIMEOUT_SEC)
    except ValueError:
        timeout = LOCK_TIMEOUT_SEC
    with open(root / ".lock", "a+b") as fh:
        deadline = time.monotonic() + timeout
        delay = 0.001
        while True:
            try:
                _flock_acquire(fh.fileno(), shared=False, nonblocking=True)
                break
            except (BlockingIOError, PermissionError):  # PermissionError: some platforms report EACCES
                if time.monotonic() >= deadline:
                    raise AstError(f"tunnel is busy: could not lock {root / '.lock'} within {timeout:g}s "
                                   "(another wrn process is stuck holding it?)", EXIT_CONFLICT)
                time.sleep(delay)
                delay = min(delay * 2, 0.02)
        held[key] = 1
        try:
            yield
        finally:
            held.pop(key, None)
            _flock_release(fh.fileno())


def _next_id(d: Path) -> int:  # caller holds the lock
    return max((int(p.stem) for p in d.glob("*.json") if p.stem.isdigit()), default=0) + 1


def _items(root: Path, kind: str) -> list[dict]:
    files = sorted((p for p in (root / kind).glob("*.json") if p.stem.isdigit()), key=lambda p: int(p.stem))
    return [x for x in map(_read_json, files) if isinstance(x, dict)]  # vanished / corrupt files are skipped


def _item(root: Path, kind: str, iid: int, label: str) -> tuple[Path, dict]:
    p = root / kind / f"{iid}.json"
    obj = _read_json(p)
    if obj is None:
        raise AstError(f"no {label} #{iid}")
    return p, obj


def _decide(root: Path, source: str, title: str, text: str, who: str) -> None:
    f = root / "DECISIONS.md"
    with f.open("a", encoding="utf-8", newline="\n") as fh:
        if fh.tell() == 0:
            fh.write(_t("decisions.header"))
        fh.write(f"## [{now_iso()}] {source} · {title}\n- {_t('decisions.by')}: {who}\n\n{text.rstrip()}\n\n")


def _config(root: Path) -> dict:
    return _read_json(root / "config.json", {}) or {}


# ── agents ────────────────────────────────────────────────────────────────────

def _agents(root: Path) -> dict[str, dict]:
    return {p.stem: a for p in sorted((root / "agents").glob("*.json")) if isinstance(a := _read_json(p), dict)}


def _current_session_id() -> str | None:
    if sid := os.environ.get("CLAUDE_CODE_SESSION_ID"):
        return sid
    if cid := os.environ.get("ANTIGRAVITY_CONVERSATION_ID"):
        return f"agy:{cid}"
    return None


def _is_agent_env() -> bool:
    if os.environ.get("CLAUDE_CODE_SESSION_ID") or os.environ.get("ANTIGRAVITY_CONVERSATION_ID") or os.environ.get("ANTIGRAVITY_AGENT") \
            or os.environ.get("WARREN_MCP"):
        return True
    ast_agent = (_env("AGENT") or "").strip()
    return bool(ast_agent and ast_agent != USER)


def _guard_user_action(allow_agent_env: bool = False) -> None:
    if not allow_agent_env and _is_agent_env():
        raise AstError("agents cannot act as 'user' (only the human user may run this)", EXIT_CONFLICT)


def _require(root: Path, name: str | None, *, as_actor: bool = True) -> str:
    if not name:
        raise AstError("who are you? no agent name given",
                       hint="pass --from/--for <name>, set WARREN_AGENT, or `wrn join <name>` from this session first")
    name = name.strip().lower()
    if name == USER:
        if as_actor:
            _guard_user_action()
        return name
    if not NAME_RE.match(name):
        raise AstError(f"invalid agent name {name!r}", hint=NAME_RULE)
    if not (root / "agents" / f"{name}.json").exists():
        known = list(_agents(root))
        close = _did_you_mean(name, known)
        raise AstError(f"{name} is not registered here",
                       hint=f"did you mean {close!r}?" if close else f"run `wrn join {name}` (registered: {', '.join(known) or '-'})")
    return name


def _session_agents(root: Path, session: str | None) -> list[str]:
    """Agents that joined from this Claude Code / Antigravity session, first binding first.

    Several agents may share one session (a lead and its subagents). The FIRST one to bind the
    session owns it: it is the default identity and the only one the mail hook delivers to. Others
    must name themselves (--from/--for or WARREN_AGENT); a later join never silently re-binds.
    """
    if not session:
        return []
    hits = [(a.get("session_at") or a.get("joined_at") or "", a.get("session_ts") or 0.0, n)
            for n, a in _agents(root).items() if a and a.get("session") == session]
    return [n for *_, n in sorted(hits)]


def _session_agent(root: Path, session: str | None) -> str | None:
    hits = _session_agents(root, session)
    return hits[0] if hits else None


def _touch(root: Path, name: str | None, *, active: bool = True) -> None:
    """Record a sign of life. `active=False` (sitting in `wrn wait`) keeps an agent registered but does not count as work."""
    if not name or name == USER:
        return
    p = root / "agents" / f"{name}.json"
    with _locked(root):
        a = _read_json(p)
        if a:
            a["last_seen"] = now_iso()
            a.pop("stale", None)
            back = False
            if active:
                a["last_active"] = now_iso()
                a.pop("asked_at", None)
                back = bool(a.pop("absent", None))
            _write_json(p, a)
            if back:  # it counts again in everything that is still open
                for kind in ("debates", "polls"):
                    for d in _items(root, kind):
                        if d["status"] == "open" and name in (d.get("absent") or {}):
                            d["absent"].pop(name)
                            _write_json(root / kind / f"{d['id']}.json", d)


def cmd_join(root: Path, name: str, kind: str, role: str) -> int:
    if name == USER or not NAME_RE.match(name or ""):
        raise AstError(f"invalid agent name {name!r}", hint=NAME_RULE + ", and not 'user'")
    session = _current_session_id()
    p = root / "agents" / f"{name}.json"
    with _locked(root):
        a = _read_json(p)
        rejoin = a is not None
        if a and session and a.get("session") not in (None, session) and not a.get("stale"):
            raise AstError(f"{name} is taken by another live session; pick another name (e.g. {name}-2)", EXIT_CONFLICT)
        a = a or {"name": name, "joined_at": now_iso()}
        a.update(kind=kind or a.get("kind", "agent"), role=role or a.get("role", ""), last_seen=now_iso())
        a.pop("stale", None)
        owner = _session_agent(root, session)
        if session and a.get("session") != session:
            a.update(session=session, session_at=now_iso(), session_ts=time.time())
        _write_json(p, a)
        (root / "mail" / name).mkdir(parents=True, exist_ok=True)
    if owner and owner != name:
        print(f"[wrn] note: this session already speaks as {owner}; it stays the default here and only {owner}'s mail "
              f"is shown by the hook. Act as {name} with --from/--for {name} (or WARREN_AGENT={name}).")
    others = [n for n in _agents(root) if n != name]
    if not rejoin:
        _notify(root, name, others, _t("join.notice", name=name, kind=a["kind"], role=a["role"] or "-"))
    print(f"[wrn] {'re' if rejoin else ''}joined as {name}. others: {', '.join(others) or '-'}")
    try:  # monitoring is a side feature: it must never make `join` fail
        act = _activity()
        act.ensure_watch(root)
        if hint := act.join_hint(a["kind"]):
            print(hint)
    except Exception:
        pass
    return 0


def _release_agent(root: Path, name: str, why: str) -> None:
    """Free everything an agent holds (caller holds the lock)."""
    _write_json(root / "locks.json", {k: v for k, v in _locks(root).items() if v["owner"] != name})
    for t in _items(root, "tasks"):
        if t["owner"] == name and t["status"] in ("claimed", "blocked"):
            t.update(owner=None, status="open", updated_at=now_iso())
            t["notes"].append({"at": now_iso(), "by": name, "text": _t("task.reopened", why=why)})
            _write_json(root / "tasks" / f"{t['id']}.json", t)
    f = _read_json(root / "floor.json", {"round": 0, "queue": []})
    if name in f["queue"]:
        f["queue"].remove(name)
        _write_json(root / "floor.json", f)


def cmd_leave(root: Path, me: str) -> int:
    _require(root, me)
    with _locked(root):
        blocking = [d for d in _items(root, "debates") if d["status"] == "open" and me in d["participants"]]
        if blocking:
            ids = ", ".join(f"#{d['id']} {d['title']}" for d in blocking)
            raise AstError(f"open debate needs you until consensus: {ids}. agree/object, then `wrn wait`.", EXIT_CONFLICT)
        _release_agent(root, me, "leave")
        _set_absent(root, me)
        (root / "agents" / f"{me}.json").unlink()
    _notify(root, me, list(_agents(root)), _t("leave.notice", me=me))
    _settle(root)
    print(f"[wrn] {me} left")
    return 0


def _is_helper(root: Path, name: str | None) -> bool:
    if not name or name == USER:
        return False
    a = _agents(root).get(name)
    return bool(a and a.get("kind") == "helper")


def _forbid_helper(root: Path, me: str | None, action: str) -> None:
    if _is_helper(root, me):
        raise AstError(
            f"helper agent '{me}' is restricted to read-only assistance and cannot run `{action}`",
            EXIT_CONFLICT,
        )


def cmd_agents(root: Path) -> int:
    agents = _agents(root)
    if not agents:
        print("[wrn] no agents yet: `wrn join <name> --kind ... --role ...`")
    for n, a in agents.items():
        flags = " STALE" if a.get("stale") else ""
        flags += " waiting" if _is_waiting(root, n) else ""
        flags += " [HELPER/RO]" if a.get("kind") == "helper" else ""
        print(f"{n:14s} {a.get('kind', ''):10s} last_seen={a.get('last_seen', '-')}  unread={len(_unread(root, n))}{flags}  {a.get('role', '')}")
    return 0


def _reap(root: Path, minutes: float | None = None) -> list[str]:
    minutes = minutes if minutes is not None else _config(root).get("stale_minutes", DEFAULT_STALE_MIN)
    cutoff = datetime.now(UTC) - timedelta(minutes=minutes)
    reaped: list[str] = []
    agreed: list[dict] = []
    with _locked(root):
        for n, a in _agents(root).items():
            if a.get("stale") or _parse_iso(a.get("last_seen", now_iso())) > cutoff or _is_waiting(root, n):
                continue
            a["stale"] = True
            _write_json(root / "agents" / f"{n}.json", a)
            _release_agent(root, n, "stale")
            _set_absent(root, n)
            reaped.append(n)
        for d in _items(root, "debates"):
            if reaped and d["status"] == "open" and all((_read_json(root / "agents" / f"{n}.json") or {"stale": True}).get("stale")
                                                        for n in d["participants"]):
                d.update(status="closed", outcome=_t("stale.all_closed"), closed_at=now_iso())
                d["posts"].append({"by": "warren", "at": now_iso(), "body": _t("stale.all_closed_post")})
                _write_json(root / "debates" / f"{d['id']}.json", d)
    for n in reaped:
        _notify(root, "warren", list(_agents(root)) + [USER], _t("stale.notice", name=n, minutes=minutes))
    _settle(root)
    return reaped


# ── absence: agents that stop answering must not block a debate or a poll ─────

_WAIT_CMD = re.compile(r"\bwrn(?:\.exe)?\s+(?:--dir\s+\S+\s+)?wait\b", re.I)


def _last_active(root: Path, name: str, a: dict) -> datetime:
    """Last real sign of work: a wrn command, a tool call seen by the hook, or a file change. Waiting is not work."""
    last = _parse_iso(a.get("last_active") or a.get("last_seen") or a.get("joined_at") or now_iso())
    try:
        for r in reversed(_activity().read(root, agent=name, n=10)):
            if not _WAIT_CMD.search(str(r.get("summary", ""))):
                return max(last, _parse_iso(r.get("ts", "")))
    except Exception:  # the activity log is a side feature
        pass
    return last


def _present(d: dict, names: list[str]) -> list[str]:
    return [n for n in names if n not in (d.get("absent") or {})]


def _owed_items(root: Path) -> list[tuple[str, dict, list[str], datetime]]:
    """Open debates and polls with the agents that still have to answer, and since when they could."""
    out = []
    for d in _items(root, "debates"):
        if d["status"] == "open":
            out.append(("debates", d, _owes(d), _parse_iso(d["revisions"][-1]["at"])))
    for p in _items(root, "polls"):
        if p["status"] == "open":
            out.append(("polls", p, _poll_owes(p), _parse_iso(p.get("round_at") or p["at"])))
    return out


def _set_absent(root: Path, name: str) -> list[str]:
    """Go on without `name` wherever its answer is still missing (caller holds the lock). An answer it gave still counts."""
    ids = []
    for kind, d, owes, _ in _owed_items(root):
        if name in owes:
            d.setdefault("absent", {})[name] = now_iso()
            _write_json(root / kind / f"{d['id']}.json", d)
            ids.append(f"{'D' if kind == 'debates' else 'P'}{d['id']}")
    if ids:
        ap = root / "agents" / f"{name}.json"
        if a := _read_json(ap):
            a["absent"] = True
            _write_json(ap, a)
    return ids


def _sweep(root: Path) -> None:
    """Ask silent agents that hold up a debate or poll whether they are working; no sign of life → absent.

    Run by `wrn wait`, the file watcher and the debate/poll commands, so it happens without a daemon."""
    minutes = float(_config(root).get("absent_minutes", DEFAULT_ABSENT_MIN))
    now = datetime.now(UTC)
    with _locked(root):
        owed: dict[str, list[tuple[str, datetime]]] = {}
        for kind, d, owes, since in _owed_items(root):
            for n in owes:
                owed.setdefault(n, []).append((f"{'D' if kind == 'debates' else 'P'}{d['id']}", since))
        for n, items in owed.items():
            if n == USER:
                continue
            ap = root / "agents" / f"{n}.json"
            a = _read_json(ap)
            if a and _parse_iso(a.get("busy_until") or "1970-01-01T00:00:00Z") > now:
                continue
            newest = max(since for _, since in items)
            quiet_since = max(_last_active(root, n, a), newest) if a else newest
            if a and not a.get("asked_at"):
                if now - quiet_since >= timedelta(minutes=minutes / 2):
                    a["asked_at"] = now_iso()
                    _write_json(ap, a)
                    _notify(root, "warren", [n], _t("absent.ask", items=", ".join(i for i, _ in items), minutes=f"{minutes:g}"), "ping")
                continue
            if a and _parse_iso(a["asked_at"]) < quiet_since:  # it worked, or something new opened, since we asked
                a.pop("asked_at")
                _write_json(ap, a)
                continue
            if a and now - _parse_iso(a["asked_at"]) < timedelta(minutes=minutes):
                continue
            ids = _set_absent(root, n)
            who = {x for _, d, _, _ in _owed_items(root) for x in (d.get("participants") or d.get("voters") or [])}
            _notify(root, "warren", [*sorted(who - {n}), n, USER], _t("absent.marked", name=n, items=", ".join(ids)))
    _settle(root)


def _settle(root: Path) -> None:
    """Conclude every open debate and poll that has all the answers it is going to get."""
    with _locked(root):
        for d in _items(root, "debates"):
            if d["status"] != "open":
                continue
            to = d["participants"] + [USER]
            ref = f"debate#{d['id']}"
            if _consensus(root, d):
                _write_json(root / "debates" / f"{d['id']}.json", d)
                hint = _t("debate.done_hint") if d["type"] == "done" else ""
                _notify(root, "warren", to, _t("debate.agreed", id=d["id"], title=d["title"], note=_absent_note(d),
                                               outcome=d["outcome"], hint=hint), "debate", ref)
            elif not _owes(d) and not _verified(d) and _all_agree(d) and d.get("unverified") != len(d["revisions"]):
                d["unverified"] = len(d["revisions"])
                _write_json(root / "debates" / f"{d['id']}.json", d)
                _notify(root, "warren", to, _t("debate.unverified", id=d["id"], title=d["title"], absent=_absent_note(d)), "debate", ref)
        for p in _items(root, "polls"):
            if p["status"] == "open":
                _poll_settle(root, p)


def _absent_note(d: dict) -> str:
    return _t("absent.note", names=", ".join(d["absent"])) if d.get("absent") else ""


def cmd_busy(root: Path, me: str | None, minutes: float) -> int:
    """`wrn busy 30`: a long step without output is not absence."""
    me = _require(root, me)
    _touch(root, me)
    minutes = min(max(minutes, 0), MAX_BUSY_MIN)
    until = (datetime.now(UTC) + timedelta(minutes=minutes)).strftime("%Y-%m-%dT%H:%M:%SZ")
    with _locked(root):
        ap = root / "agents" / f"{me}.json"
        if a := _read_json(ap):
            a["busy_until"] = until
            _write_json(ap, a)
    print(f"[wrn] {me} is busy until {until}: debates and polls wait for you until then")
    return 0


# ── messages ──────────────────────────────────────────────────────────────────

def _recipients(root: Path, sender: str, to: str) -> list[str]:
    agents = _agents(root)
    names: list[str] = []
    for t in (x.strip() for x in to.split(",") if x.strip()):
        if t == "all":
            names += [n for n, a in agents.items() if not a.get("stale")]
        elif t.startswith("@"):
            key = t[1:].lower()
            hit = [n for n, a in agents.items() if a.get("kind", "").lower() == key or key in a.get("role", "").lower()]
            if not hit:
                raise AstError(f"no agent with kind or role matching {t}")
            names += hit
        else:
            names.append(_require(root, t, as_actor=False))
    names = [n for n in dict.fromkeys(names) if n != sender]
    if not names:
        raise AstError("no recipients (nobody else registered?)")
    return names


def _fmt(m: dict) -> str:
    ref = f" (re {m['ref']})" if m.get("ref") else ""
    return f"── #{m['id']} [{m['kind']}] {m['from']} → {', '.join(m['to'])} · {m['at']}{ref}\n{m['body']}\n"


def _msgseq(root: Path) -> int | None:
    """Last message id handed out (None if missing or unreadable). Cheap: `wait` polls it without the lock."""
    try:
        return int(_win_retry(lambda: _read_bytes(root / ".msgseq")).strip() or 0)
    except (OSError, ValueError):
        return None


def deliver(root: Path, sender: str, to: list[str], body: str, kind: str = "message", ref: str | None = None) -> int:
    with _locked(root):
        mid = _msgseq(root)
        if mid is None:  # missing or damaged counter: never reuse an id that is already in some mailbox
            mid = max((int(p.stem) for p in (root / "mail").glob("*/*.json") if p.stem.isdigit()), default=0)
        mid += 1
        _write_text(root / ".msgseq", str(mid))
        msg = {"id": mid, "kind": kind, "from": sender, "to": to, "at": now_iso(), "body": body.rstrip(), "ref": ref}
        for n in to:
            _write_json(root / "mail" / n / f"{mid:06d}.json", msg)
        with (root / "transcript.md").open("a", encoding="utf-8", newline="\n") as fh:
            fh.write(_fmt(msg) + "\n")
    return mid


def _notify(root: Path, sender: str, names, body: str, kind: str = "message", ref: str | None = None) -> None:
    names = [n for n in dict.fromkeys(names) if n and n != sender]
    if names:
        deliver(root, sender, names, body, kind, ref)


def _cursor(root: Path, agent: str) -> int:
    cur_f = root / "mail" / agent / ".cursor"
    try:
        return int(_win_retry(lambda: cur_f.read_text(encoding="utf-8")).strip() or 0)
    except (FileNotFoundError, ValueError):
        return 0


def _unread(root: Path, agent: str) -> list[dict]:
    box = root / "mail" / agent
    cur = _cursor(root, agent)
    files = sorted((p for p in box.glob("*.json") if p.stem.isdigit() and int(p.stem) > cur), key=lambda p: int(p.stem))
    return [m for p in files if isinstance(m := _read_json(p), dict) and "id" in m]


def _ack(root: Path, agent: str, msgs: list[dict]) -> None:
    cur = _cursor(root, agent)
    nxt = max(cur, max(m["id"] for m in msgs))
    _write_text(root / "mail" / agent / ".cursor", str(nxt))


def _consume_unread(root: Path, agent: str) -> list[dict]:
    with _locked(root):
        msgs = _unread(root, agent)
        if msgs:
            _ack(root, agent, msgs)
        return msgs


def _print_msgs(msgs: list[dict]) -> None:
    for m in msgs:
        sys.stdout.write(_fmt(m) + "\n")
    sys.stdout.flush()


@contextmanager
def _wait_lock(root: Path, agent: str):
    marker = root / "mail" / agent / ".waiting"
    marker.parent.mkdir(parents=True, exist_ok=True)
    with open(marker, "a+b") as fh:
        _flock_acquire(fh.fileno(), shared=True, nonblocking=False)
        try:
            yield
        finally:
            _flock_release(fh.fileno())


def _is_waiting(root: Path, agent: str) -> bool:
    marker = root / "mail" / agent / ".waiting"
    if not marker.exists():
        return False
    try:
        with open(marker, "a+b") as fh:
            try:
                _flock_acquire(fh.fileno(), shared=False, nonblocking=True)
            except BlockingIOError:
                return True
            _flock_release(fh.fileno())
            return False
    except OSError:
        return False


def cmd_check(root: Path, me: str) -> int:
    _require(root, me)
    _touch(root, me)
    msgs = _consume_unread(root, me)
    if msgs:
        _print_msgs(msgs)
    else:
        print(f"[wrn] no unread messages for {me}")
    return 0


def cmd_send(root: Path, me: str, to: str, body: str, kind: str, ref: str | None) -> int:
    _require(root, me)
    if kind == "done":
        raise AstError(_t("send.done_needs_debate"))
    names = _recipients(root, me, to)
    mid = deliver(root, me, names, body, kind, ref)
    _touch(root, me)
    print(f"[wrn] sent #{mid} [{kind}] {me} → {', '.join(names)}")
    return 0


def cmd_wait(root: Path, me: str, timeout: float, poll: float, watch: str | None, hb: float, nowait: bool = False) -> int:
    _require(root, me)
    if hb and not watch:
        raise AstError("--rule2/--heartbeat-sec needs --watch <name> (who you are waiting on)")
    if watch:
        _require(root, watch, as_actor=False)
    _touch(root, me, active=False)
    if nowait:
        msgs = _consume_unread(root, me)
        if msgs:
            _touch(root, me)
            _print_msgs(msgs)
            return 0
        return EXIT_TIMEOUT
    start = time.monotonic()
    deadline = None if timeout <= 0 else start + timeout
    ping_at = start + hb if hb else None
    abort_at: float | None = None
    last_touch = start
    seen_seq: object = object()  # sentinel: always look on the first pass
    last_scan = start
    with _wait_lock(root, me):
        while True:
            # Idle polls cost one tiny lock-free read: only take the tunnel lock and scan the mailbox when the
            # global message counter moved (deliver bumps it before writing mail, both under the lock).
            seq = _msgseq(root)
            if seq is None or seq != seen_seq or time.monotonic() - last_scan >= 10:  # + a periodic safety scan
                seen_seq, last_scan = seq, time.monotonic()
                msgs = _consume_unread(root, me)
                if msgs:
                    _print_msgs(msgs)
                    _touch(root, me)
                    return 0
            now = time.monotonic()
            if now - last_touch >= 20:  # a waiting agent is alive; also look after truly silent ones
                last_touch = now
                try:
                    _touch(root, me, active=False)
                    _reap(root)
                    _sweep(root)
                except AstError as e:  # e.g. tunnel busy: housekeeping must not end the wait
                    sys.stderr.write(f"[wrn] {e}\n")
            if watch and watch != USER and not (root / "agents" / f"{watch}.json").exists():
                sys.stderr.write(f"[wrn] watched agent {watch} left; stop (exit {EXIT_PEER_UNRESPONSIVE})\n")
                return EXIT_PEER_UNRESPONSIVE
            if ping_at is not None and abort_at is None and now >= ping_at:
                deliver(root, me, [watch], _t("wait.ping", minutes=hb / 60, me=me), "ping")
                sys.stderr.write(f"[wrn] rule 2: pinged {watch}\n")
                abort_at = now + hb
            elif abort_at is not None and now >= abort_at:
                sys.stderr.write(f"[wrn] rule 2: {watch} unresponsive after ping; stop (exit {EXIT_PEER_UNRESPONSIVE})\n")
                return EXIT_PEER_UNRESPONSIVE
            if deadline is not None and now >= deadline:
                sys.stderr.write(f"[wrn] timeout after {timeout:.1f}s (no new message for {me})\n")
                return EXIT_TIMEOUT
            nap = max(poll, 0.02)  # --poll 0 must not spin a core
            if deadline is not None:
                nap = min(nap, max(deadline - now, 0.0))  # don't overshoot --timeout by up to one poll
            time.sleep(nap)


# ── user + floor ──────────────────────────────────────────────────────────────

def cmd_say(root: Path, body: str, *, allow_agent_env: bool = False) -> int:
    _guard_user_action(allow_agent_env)
    agents = [n for n, a in _agents(root).items() if not a.get("stale")]
    if not agents:
        raise AstError("no active agents registered yet")
    with _locked(root):  # new round: empty speaking queue before anyone can request
        _write_json(root / "floor.json", {"round": now_iso(), "queue": []})
    mid = deliver(root, USER, agents, body, "user")
    print(f"[wrn] said #{mid} to {', '.join(agents)}")
    return 0


def cmd_floor(root: Path, action: str, me: str | None, timeout: float, poll: float) -> int:
    path = root / "floor.json"
    if action == "show":
        print("floor queue: " + (", ".join(_read_json(path, {"queue": []})["queue"]) or "(empty)"))
        return 0
    if action == "reset":
        with _locked(root):
            _write_json(path, {"round": now_iso(), "queue": []})
        print("[wrn] floor reset")
        return 0
    _require(root, me)
    _touch(root, me)
    with _locked(root):
        f = _read_json(path, {"round": 0, "queue": []})
        if action == "done":
            was_head = bool(f["queue"]) and f["queue"][0] == me
            if me in f["queue"]:
                f["queue"].remove(me)
            _write_json(path, f)
            print(f"[wrn] {'released' if was_head else 'left queue'}; next: {f['queue'][0] if f['queue'] else '-'}")
            return 0
        if me not in f["queue"]:
            f["queue"].append(me)
            _write_json(path, f)
        pos = f["queue"].index(me)
    if pos:
        sys.stderr.write(f"[wrn] queued #{pos + 1} behind {', '.join(f['queue'][:pos])}\n")
    start = time.monotonic()
    deadline = None if timeout <= 0 else start + timeout
    last_touch = start
    granted = False
    is_main = threading.current_thread() is threading.main_thread()
    old_sigterm = None
    if is_main:
        try:
            old_sigterm = signal.getsignal(signal.SIGTERM)
            signal.signal(signal.SIGTERM, lambda _s, _f: (_ for _ in ()).throw(SystemExit(143)))
        except (ValueError, OSError, AttributeError):
            old_sigterm = None
    try:
        while True:
            q = _read_json(path, {"queue": []})["queue"]
            if q and q[0] == me:
                granted = True
                print(_t("floor.granted", me=me))
                msgs = _consume_unread(root, me)
                if msgs:
                    _print_msgs(msgs)
                return 0
            if me not in q:
                print("[wrn] floor was reset (new user message?). read it with `wrn wait`.")
                return EXIT_CONFLICT
            now = time.monotonic()
            if now - last_touch >= 60:
                last_touch = now
                _touch(root, me)
            if deadline is not None and now >= deadline:
                sys.stderr.write(f"[wrn] still waiting for floor behind {q[0]}\n")
                return EXIT_TIMEOUT
            time.sleep(poll)
    finally:
        if is_main and old_sigterm is not None:
            try:
                signal.signal(signal.SIGTERM, old_sigterm)
            except (ValueError, OSError, AttributeError):
                pass
        if not granted:
            with _locked(root):
                f = _read_json(path, {"round": 0, "queue": []})
                if me in f["queue"]:
                    f["queue"].remove(me)
                    _write_json(path, f)


# ── tasks ─────────────────────────────────────────────────────────────────────

def _unlock_dependents(root: Path) -> list[dict]:
    """Open waiting tasks whose prerequisites are all done (caller holds the lock)."""
    done = {t["id"] for t in _items(root, "tasks") if t["status"] == "done"}
    opened = []
    for t in _items(root, "tasks"):
        if t["status"] == "waiting" and set(t.get("after", [])) <= done:
            t["status"] = "claimed" if t["owner"] else "open"
            t["notes"].append({"at": now_iso(), "by": "warren", "text": _t("task.deps_done_note", status=t["status"])})
            _write_json(root / "tasks" / f"{t['id']}.json", t)
            opened.append(t)
    return opened


def _announce_opened(root: Path, opened: list[dict]) -> None:
    for t in opened:
        to = [t["owner"]] if t["owner"] else list(_agents(root))
        _notify(root, "warren", to, _t("task.deps_done", id=t["id"], title=t["title"]), "task", f"task#{t['id']}")


def _set_task_status(root: Path, tid: int, status: str, by: str, note: str, *, owner_override: str | None = None) -> tuple[dict, list[dict]]:
    """Change a task's status (caller holds the lock). Returns the task and tasks it unlocked."""
    p, t = _item(root, "tasks", tid, "task")
    was = t["owner"]
    t["status"] = status
    if status == "open":
        t["owner"] = None
    elif not t["owner"] and status in ("claimed", "blocked", "review"):
        t["owner"] = owner_override or by
    t["updated_at"] = now_iso()
    t["notes"].append({"at": now_iso(), "by": by, "text": note})
    _write_json(p, t)
    if status in ("done", "review", "open"):
        _release_auto(root, was)
    return t, (_unlock_dependents(root) if status == "done" else [])


def _task_line(t: dict) -> str:
    pr = t.get("priority", "normal")
    after = f" after {','.join(f'#{x}' for x in t.get('after', []))}" if t.get("after") else ""
    return f"#{t['id']:<4} {t['status']:8s} {pr:6s} {t['owner'] or '-':14s} {t['title']}{after}"


def cmd_task(root: Path, a: argparse.Namespace) -> int:
    act = a.action
    if act == "list":
        tasks = [t for t in _items(root, "tasks")
                 if (not a.status or t["status"] == a.status) and (not a.owner or t["owner"] == a.owner)]
        for t in sorted(tasks, key=lambda t: (t["status"] == "done", PRIORITIES[t.get("priority", "normal")], t["id"])):
            print(_task_line(t))
        return 0
    if act == "show":
        _, t = _item(root, "tasks", a.id, "task")
        print(_task_line(t) + f"\nby={t['created_by']} at={t['created_at']}\n")
        if t["body"]:
            print(t["body"] + "\n")
        for n in t["notes"]:
            print(f"- [{n['at']}] {n['by']}: {n['text']}")
        return 0
    me = _require(root, a.me)
    _touch(root, me)
    if act == "next":
        mine = [t for t in _items(root, "tasks") if t["owner"] == me and t["status"] in ("claimed", "blocked")]
        free = [t for t in _items(root, "tasks") if t["status"] == "open"]
        for label, ts in ((_t("task.mine"), mine), (_t("task.free"), free)):
            if ts:
                t = min(ts, key=lambda t: (PRIORITIES[t.get("priority", "normal")], t["id"]))
                print(f"{label}: {_task_line(t)}" + ("" if ts is mine else f"\n→ `wrn task claim {t['id']}`"))
                return 0
        print(_t("task.none"))
        return 0
    if act == "add":
        _forbid_helper(root, me, "task add")
        if a.assign:
            _require(root, a.assign, as_actor=False)
            if _is_helper(root, a.assign):
                raise AstError(f"cannot assign task to read-only helper agent '{a.assign}'", EXIT_CONFLICT)
        try:
            after = [int(x.strip().lstrip("#")) for x in (a.after or "").split(",") if x.strip()]
        except ValueError:
            raise AstError(f"invalid task id in --after: {a.after!r}")
        body = _body(a, required=False).rstrip()
        with _locked(root):
            existing = {t["id"]: t for t in _items(root, "tasks")}
            missing = [x for x in after if x not in existing]
            if missing:
                raise AstError(f"no such prerequisite task: {missing}")
            tid = _next_id(root / "tasks")
            waiting = any(existing[x]["status"] != "done" for x in after)
            status = "waiting" if waiting else ("claimed" if a.assign else "open")
            t = {"id": tid, "title": a.title, "body": body, "status": status, "owner": a.assign,
                 "priority": a.priority, "after": after, "created_by": me, "created_at": now_iso(),
                 "updated_at": now_iso(), "notes": []}
            _write_json(root / "tasks" / f"{tid}.json", t)
        to = [a.assign] if a.assign else list(_agents(root))
        hint = (_t("task.hint_waiting") if waiting else _t("task.hint_assigned") if a.assign
                else _t("task.hint_claim", id=tid))
        _notify(root, me, to, _t("task.added", id=tid, priority=a.priority, title=a.title, body=t["body"], hint=hint).strip(), "task", f"task#{tid}")
        print(f"[wrn] task #{tid} created ({status})")
        return 0
    _forbid_helper(root, me, f"task {act}")
    with _locked(root):
        p, t = _item(root, "tasks", a.id, "task")
        prev_owner = t["owner"]
        opened: list[dict] = []
        if act == "claim":
            if t["status"] == "done":
                raise AstError(f"task #{t['id']} is already done", EXIT_CONFLICT)
            if t["status"] == "waiting":
                raise AstError(f"task #{t['id']} waits on {t.get('after')}", EXIT_CONFLICT)
            if t["owner"] and t["owner"] != me:
                raise AstError(f"task #{t['id']} is owned by {t['owner']}", EXIT_CONFLICT)
            t, _ = _set_task_status(root, a.id, "claimed", me, "claim")
            note = "claim"
        else:  # update
            if not a.status and not a.note:
                raise AstError("task update needs --status and/or --note")
            if a.status:
                if t["status"] == "waiting" and me != USER:
                    raise AstError(f"task #{t['id']} waits on {t.get('after')}", EXIT_CONFLICT)
                if t["owner"] and t["owner"] != me and me != USER:
                    raise AstError(f"task #{t['id']} is owned by {t['owner']}", EXIT_CONFLICT)
            note = " · ".join(x for x in (a.status and f"→ {a.status}", a.note) if x)
            t, opened = _set_task_status(root, a.id, a.status or t["status"], me, note)
    notify_to = [t["created_by"], prev_owner, t["owner"]]
    if t["status"] == "open":
        notify_to += list(_agents(root))
    _notify(root, me, notify_to, _t("task.updated", id=t["id"], title=t["title"], me=me, note=note), "task", f"task#{t['id']}")
    _announce_opened(root, opened)
    print(f"[wrn] task #{t['id']} {t['status']} (owner {t['owner'] or '-'})")
    return 0


# ── reviews ───────────────────────────────────────────────────────────────────

def cmd_review(root: Path, a: argparse.Namespace) -> int:
    act = a.action
    if act == "list":
        for r in _items(root, "reviews"):
            if a.pending and r["status"] != "pending":
                continue
            print(f"R{r['id']:<4} {r['status']:8s} {r['by']:12s} → {','.join(r['reviewers']):20s} {r.get('commit') or '-'}  {r['body'].splitlines()[0][:60] if r['body'] else ''}")
        return 0
    if act == "show":
        _, r = _item(root, "reviews", a.id, "review")
        print(f"R{r['id']} [{r['status']}] by {r['by']} → {', '.join(r['reviewers'])}  commit={r.get('commit') or '-'} task={r.get('task') or '-'}\n\n{r['body']}\n")
        for c in r["comments"]:
            print(f"── {c['by']} · {c['verdict']} · {c['at']}\n{c['body']}\n")
        return 0
    me = _require(root, a.me)
    _touch(root, me)
    _forbid_helper(root, me, f"review {act}")
    if act == "request":
        if a.commit and a.commit.startswith("-"):  # it reaches `git diff-tree`: never let it become an option
            raise AstError(f"invalid --commit {a.commit!r}")
        reviewers = _recipients(root, me, a.to)
        body = _body(a, required=False).rstrip()
        if a.commit and (root / "graph.db").exists():
            try:
                body = (body + "\n" + _graph().review_impact(root, sys.modules[__name__], me, a.commit)).strip()
            except Exception as e:  # advisory only
                print(_t("graph.review_skipped", error=e))
        with _locked(root):
            if a.task:
                _item(root, "tasks", a.task, "task")
            rid = _next_id(root / "reviews")
            _write_json(root / "reviews" / f"{rid}.json", {
                "id": rid, "by": me, "reviewers": reviewers, "commit": a.commit, "task": a.task,
                "body": body, "status": "pending", "verdicts": {}, "at": now_iso(), "comments": []})
            if a.task:
                _set_task_status(root, a.task, "review", me, _t("review.task_note", id=rid))
        _notify(root, me, reviewers, _t("review.request", id=rid, commit=a.commit or "-", task=a.task or "-", body=body), "review", f"R{rid}")
        print(f"[wrn] review R{rid} requested from {', '.join(reviewers)}")
        return 0
    body = _body(a, required=False).rstrip()
    if act == "changes" and not body:
        raise AstError("changes needs --body with what to fix")
    with _locked(root):
        p, r = _item(root, "reviews", a.id, "review")
        if r["status"] != "pending":
            raise AstError(f"R{r['id']} is already {r['status']}", EXIT_CONFLICT)
        if me not in r["reviewers"] and me != USER:
            raise AstError(f"{me} is not a reviewer of R{a.id}", EXIT_CONFLICT)
        verdict = "approved" if act == "approve" else "changes"
        verdicts = r.setdefault("verdicts", {})
        verdicts[me] = verdict
        r["comments"].append({"by": me, "at": now_iso(), "verdict": verdict, "body": body})
        opened: list[dict] = []
        remaining: list[str] = []
        if verdict == "changes":
            r["status"] = "changes"
            if r.get("task"):
                _, opened = _set_task_status(root, r["task"], "claimed", me, f"R{r['id']} changes", owner_override=r["by"])
        else:
            remaining = [] if me == USER else [x for x in r["reviewers"] if verdicts.get(x) != "approved"]
            if not remaining:
                r["status"] = "approved"
                if r.get("task"):
                    _, opened = _set_task_status(root, r["task"], "done", me, f"R{r['id']} approved")
        _write_json(p, r)
    if remaining:
        _notify(root, me, [r["by"]], _t("review.partial", id=r["id"], me=me, remaining=", ".join(remaining), body=body).strip(), "review", f"R{r['id']}")
        print(f"[wrn] R{r['id']} approved by {me} (waiting on {', '.join(remaining)})")
    else:
        _notify(root, me, [r["by"]], _t("review.verdict", id=r["id"], status=r["status"], body=body).strip(), "review", f"R{r['id']}")
        _announce_opened(root, opened)
        print(f"[wrn] R{r['id']} {r['status']}")
    return 0


# ── forum ─────────────────────────────────────────────────────────────────────

def cmd_ask(root: Path, me: str, title: str, body: str, to: str) -> int:
    _require(root, me)
    _touch(root, me)
    names = [n for n, x in _agents(root).items() if n != me and not x.get("stale")] if to == "all" else _recipients(root, me, to)
    with _locked(root):
        qid = _next_id(root / "forum")
        _write_json(root / "forum" / f"{qid}.json", {"id": qid, "title": title, "body": body.rstrip(), "by": me, "at": now_iso(),
                                                     "status": "open", "accepted": None, "posts": []})
    _notify(root, me, names, _t("q.asked", id=qid, title=title, body=body.rstrip()).strip(), "question", f"Q{qid}")
    print(f"[wrn] question Q{qid} posted")
    return 0


def cmd_answer(root: Path, me: str, qid: int, body: str) -> int:
    _require(root, me)
    _touch(root, me)
    with _locked(root):
        p, q = _item(root, "forum", qid, "question")
        if q["status"] != "open":
            raise AstError(f"Q{qid} is already {q['status']}", EXIT_CONFLICT)
        n = len(q["posts"]) + 1
        q["posts"].append({"n": n, "by": me, "at": now_iso(), "body": body.rstrip()})
        _write_json(p, q)
    _notify(root, me, [q["by"], *(x["by"] for x in q["posts"])], _t("q.answer", id=qid, n=n, title=q["title"], body=body.rstrip()), "answer", f"Q{qid}")
    print(f"[wrn] answered Q{qid} (#{n})")
    return 0


def cmd_resolve(root: Path, me: str, qid: int, accept: int | None) -> int:
    _require(root, me)
    _touch(root, me)
    with _locked(root):
        p, q = _item(root, "forum", qid, "question")
        if q["status"] != "open":
            raise AstError(f"Q{qid} is already {q['status']}", EXIT_CONFLICT)
        if me not in (q["by"], USER):
            raise AstError("only the question author or the user can resolve", EXIT_CONFLICT)
        if accept is not None and not 1 <= accept <= len(q["posts"]):
            raise AstError(f"Q{qid} has no answer {accept}")
        q.update(status="resolved", accepted=accept, resolved_by=me)
        _write_json(p, q)
        if accept:
            post = q["posts"][accept - 1]
            _decide(root, f"Q{qid}", q["title"], _t("q.decision", question=q["body"], by=post["by"], answer=post["body"]), me)
    _notify(root, me, [q["by"], *(x["by"] for x in q["posts"])],
            _t("q.resolved", id=qid, title=q["title"]) + (_t("q.accepted_suffix", n=accept) if accept else ""), "answer", f"Q{qid}")
    print(f"[wrn] Q{qid} resolved")
    return 0


def cmd_forum(root: Path, only_open: bool) -> int:
    for q in _items(root, "forum"):
        if only_open and q["status"] != "open":
            continue
        print(f"Q{q['id']:<4} {q['status']:8s} {len(q['posts'])} answers  by {q['by']:12s} {q['title']}")
    return 0


def cmd_thread(root: Path, qid: int) -> int:
    _, q = _item(root, "forum", qid, "question")
    print(f"Q{q['id']} [{q['status']}] {q['title']}\nby {q['by']} at {q['at']}\n\n{q['body']}\n")
    for x in q["posts"]:
        mark = _t("q.accepted_mark") if q["accepted"] == x["n"] else ""
        print(_t("q.answer_head", n=x["n"], by=x["by"], at=x["at"], mark=mark, body=x["body"]))
    return 0


# ── polls ─────────────────────────────────────────────────────────────────────

def _tally(p: dict) -> dict[str, int]:
    return {o: sum(v == o for v in p["votes"].values()) for o in p.get("runoff") or p["options"]}


def _poll_owes(p: dict) -> list[str]:
    return [v for v in _present(p, p["voters"]) if v not in p["votes"]]


def _ballots(p: dict) -> str:
    return "\n".join(f"- {v}: {c}" + (f" — {why}" if (why := (p.get("reasons") or {}).get(v)) else "") for v, c in p["votes"].items())


def _poll_view(p: dict) -> str:
    """Agents see how others voted only once the poll is decided, so that every vote is an independent judgement."""
    lines = [f"P{p['id']} [{p['status']}] {p['title']} (by {p['by']})"]
    if p["status"] == "open" and _is_agent_env():
        lines.append("  " + _t("poll.options", options=", ".join(p.get("runoff") or p["options"]), n=len(p["votes"])))
    else:
        for o, n in _tally(p).items():
            lines.append(f"  {o:20s} {n}  {', '.join(v for v, c in p['votes'].items() if c == o)}")
        if any((p.get("reasons") or {}).values()):
            lines.append(_ballots(p))
    lines.append(_t("poll.missing", names=", ".join(_poll_owes(p)) or "-"))
    if p.get("absent"):
        lines.append("  " + _absent_note(p))
    if p.get("decision"):
        lines.append(_t("poll.decided_line", decision=p["decision"], by=p["decided_by"]))
    return "\n".join(lines)


def _poll_close(root: Path, p: dict, choice: str, by: str) -> None:
    """Record the decision and tell everyone (caller holds the lock)."""
    p.update(status="decided", decision=choice, decided_by=by)
    _write_json(root / "polls" / f"{p['id']}.json", p)
    tally = ", ".join(f"{o} {n}" for o, n in _tally(p).items())
    detail = "\n".join(x for x in (_ballots(p), _absent_note(p)) if x)
    _decide(root, f"P{p['id']}", p["title"], _t("poll.decision", choice=choice, tally=tally) + ("\n" + detail if detail else ""), by)
    _notify(root, by, p["voters"] + [USER], _t("poll.decided", id=p["id"], title=p["title"], decision=choice)
            + f" ({tally})" + ("\n" + detail if detail else ""), "poll", f"P{p['id']}")


def _poll_settle(root: Path, p: dict) -> None:
    """The votes decide, not the creator: majority wins once everyone present has voted (caller holds the lock).

    A tie shares the reasons and goes to one run-off between the leaders; a second tie, or a poll that fewer than
    two agents answered, goes to the user."""
    if _poll_owes(p) or not p["votes"]:
        stuck = "alone" if not _poll_owes(p) and not p["votes"] else None
    elif len(p["votes"]) < 2:
        stuck = "alone"
    else:
        tally = _tally(p)
        leaders = [o for o, n in tally.items() if n == max(tally.values())]
        if len(leaders) == 1:
            _poll_close(root, p, leaders[0], _t("poll.by_vote"))
            return
        stuck = "tie" if p.get("runoff") else None
        if not stuck:
            why = _ballots(p)
            p.setdefault("rounds", []).append({"votes": p["votes"], "reasons": p.get("reasons") or {}})
            p.update(runoff=leaders, votes={}, reasons={}, round_at=now_iso())
            _write_json(root / "polls" / f"{p['id']}.json", p)
            _notify(root, "warren", p["voters"] + [USER], _t("poll.runoff", id=p["id"], title=p["title"], options=", ".join(leaders), why=why),
                    "poll", f"P{p['id']}")
            return
    if stuck and p.get("stuck") != stuck:
        p["stuck"] = stuck
        _write_json(root / "polls" / f"{p['id']}.json", p)
        _notify(root, "warren", [p["by"], USER], _t(f"poll.stuck_{stuck}", id=p["id"], title=p["title"], why=_ballots(p)), "poll", f"P{p['id']}")


def cmd_poll(root: Path, a: argparse.Namespace) -> int:
    act = a.action
    if act == "list":
        for p in _items(root, "polls"):
            print(f"P{p['id']:<4} {p['status']:8s} {len(p['votes'])}/{len(p['voters'])} voted  {p['title']}"
                  + (f"  → {p['decision']}" if p.get("decision") else ""))
        return 0
    if act == "show":
        print(_poll_view(_item(root, "polls", a.id, "poll")[1]))
        return 0
    me = _require(root, a.me)
    _touch(root, me)
    if act == "create":
        options = list(dict.fromkeys(o.strip() for o in a.options.split(",") if o.strip()))
        if len(options) < 2:
            raise AstError("a poll needs at least 2 --options")
        voters = [n for n, x in _agents(root).items() if not x.get("stale")] if a.to == "all" else _recipients(root, me, a.to) + [me]
        voters = [v for v in voters if v != USER and not _is_helper(root, v)]
        if len(voters) < 2:
            raise AstError("a poll needs at least 2 agents to vote")
        with _locked(root):
            pid = _next_id(root / "polls")
            _write_json(root / "polls" / f"{pid}.json", {"id": pid, "title": a.title, "options": options, "by": me, "at": now_iso(),
                                                         "voters": voters, "votes": {}, "reasons": {}, "status": "open"})
        _notify(root, me, voters, _t("poll.created", id=pid, title=a.title, options=", ".join(options)), "poll", f"P{pid}")
        print(f"[wrn] poll P{pid} created; vote too: `wrn poll vote {pid} <option> --body \"why\"`")
        return 0
    with _locked(root):
        path, p = _item(root, "polls", a.id, "poll")
        if p["status"] != "open":
            raise AstError(f"P{p['id']} is already decided: {p['decision']}", EXIT_CONFLICT)
        left = p.get("runoff") or p["options"]
        if act == "vote":
            _forbid_helper(root, me, "poll vote")
            if a.option not in left:
                raise AstError(f"choose one of: {', '.join(left)}")
            why = _body(a, required=False).strip()
            if not why and me != USER:
                raise AstError("a vote needs its reason", hint=f'wrn poll vote {p["id"]} {a.option} --body "why, and what you checked"')
            if me not in p["voters"]:
                p["voters"].append(me)
            p["votes"][me] = a.option
            p.setdefault("reasons", {})[me] = why
            _write_json(path, p)
            print(f"[wrn] voted {a.option} on P{p['id']}")
        else:  # decide
            if me != USER:
                raise AstError("a poll is decided by its votes; only the user can settle it early", EXIT_CONFLICT,
                               hint=f"still missing: {', '.join(_poll_owes(p)) or '-'}")
            choice = a.option
            if not choice:
                tally = _tally(p)
                leaders = [o for o, n in tally.items() if n == max(tally.values())]
                if len(leaders) > 1:
                    raise AstError(f"tie ({' vs '.join(leaders)}); pass the option to decide")
                choice = leaders[0]
            if choice not in p["options"]:
                raise AstError(f"choose one of: {', '.join(p['options'])}")
            _poll_close(root, p, choice, USER)
            print(f"[wrn] P{p['id']} decided: {p['decision']}")
    _sweep(root)
    if act == "vote" and (p := _item(root, "polls", a.id, "poll")[1]).get("decision"):
        print(f"[wrn] P{p['id']} decided: {p['decision']}")
    return 0


# ── debates (unanimous consensus) ─────────────────────────────────────────────

def _owes(d: dict) -> list[str]:
    rev = len(d["revisions"])
    return [n for n in _present(d, d["participants"]) if d["stances"].get(n, {}).get("rev") != rev]


def _agreeing(d: dict) -> list[str]:
    rev = len(d["revisions"])
    return [n for n in _present(d, d["participants"]) if d["stances"].get(n, {}).get("rev") == rev and d["stances"][n]["stance"] == "agree"]


def _all_agree(d: dict) -> bool:
    return len(_agreeing(d)) == len(_present(d, d["participants"]))


def _verified(d: dict) -> bool:
    """Somebody other than the author of the current proposal checked it."""
    return any(n != d["revisions"][-1]["by"] for n in _agreeing(d))


def _consensus(root: Path, d: dict) -> bool:
    """Mark agreed when every participant that is present agrees with the current revision, and at least one of them
    did not write it (caller holds the lock). Absent agents never block, but silence is never counted as agreement."""
    if d["status"] != "open" or not _all_agree(d) or not _verified(d):
        return False
    d.update(status="agreed", outcome=d["revisions"][-1]["text"], closed_at=now_iso())
    note = _absent_note(d)
    _decide(root, f"debate#{d['id']} ({d['type']})", d["title"],
            _t("debate.consensus", names=", ".join(_agreeing(d)), outcome=(note + "\n\n" if note else "") + d["outcome"]), _t("debate.consensus_by"))
    return True


def _debate_view(d: dict) -> str:
    rev = len(d["revisions"])
    lines = [f"debate #{d['id']} [{d['status']}] ({d['type']}) {d['title']}  — by {d['by']}",
             _t("debate.current", rev=rev, by=d["revisions"][-1]["by"]), d["revisions"][-1]["text"], "", _t("debate.stances")]
    for n in d["participants"]:
        s = d["stances"].get(n)
        if n in (d.get("absent") or {}):
            lines.append(f"  {n:14s} {_t('debate.absent')}")
        elif not s or s["rev"] != rev:
            lines.append(f"  {n:14s} {_t('debate.owed')}")
        else:
            lines.append(f"  {n:14s} {s['stance']:7s} {s.get('reason', '')}")
    return "\n".join(lines)


def cmd_debate(root: Path, a: argparse.Namespace) -> int:
    act = a.action
    if act == "list":
        for d in _items(root, "debates"):
            if a.open and d["status"] != "open":
                continue
            owes = _owes(d) if d["status"] == "open" else []
            print(f"D{d['id']:<4} {d['status']:7s} {d['type']:8s} rev{len(d['revisions'])}  {d['title']}"
                  + (_t("debate.owed_list", names=", ".join(owes)) if owes else ""))
        return 0
    if act == "show":
        _, d = _item(root, "debates", a.id, "debate")
        print(_debate_view(d))
        if d["posts"]:
            print(_t("debate.discussion"))
            for x in d["posts"]:
                print(f"── {x['by']} · {x['at']}\n{x['body']}")
        return 0
    me = _require(root, a.me)
    _touch(root, me)
    body = _body(a, required=False).rstrip()
    if act == "open":
        _forbid_helper(root, me, "debate open")
        if not body:
            raise AstError("open needs --body with the concrete proposal everyone will agree or object to")
        others = [n for n, x in _agents(root).items() if not x.get("stale") and x.get("kind") != "helper"] if a.to == "all" else [n for n in _recipients(root, me, a.to) if not _is_helper(root, n)]
        participants = list(dict.fromkeys(([me] if me != USER else []) + [n for n in others if n != USER]))
        if not participants:
            raise AstError("no active agents to participate in debate")
        if len(participants) < 2 and me != USER:
            raise AstError("a debate needs at least 2 participants")
        with _locked(root):
            did = _next_id(root / "debates")
            d = {"id": did, "title": a.title, "type": a.type, "by": me, "at": now_iso(), "status": "open",
                 "participants": participants, "revisions": [{"by": me, "at": now_iso(), "text": body}],
                 "stances": {}, "posts": []}
            if me in participants:
                d["stances"][me] = {"rev": 1, "stance": "agree", "reason": _t("debate.proposer"), "at": now_iso()}
            _write_json(root / "debates" / f"{did}.json", d)
        _notify(root, me, participants + [USER], _t("debate.opened", id=did, type=a.type, title=a.title, body=body),
                "debate", f"debate#{did}")
        print(f"[wrn] debate D{did} opened with {', '.join(participants)}")
        return 0
    with _locked(root):
        path, d = _item(root, "debates", a.id, "debate")
        if d["status"] != "open":
            raise AstError(f"D{d['id']} is already {d['status']}", EXIT_CONFLICT)
        if d.get("unverified") and act in ("agree", "object") and me not in (USER, *d["participants"]) and not _is_helper(root, me):
            d["participants"].append(me)  # nobody was left to check it: any other agent may step in
        if act == "close":
            if me != USER:
                raise AstError("only the user can force-close a debate", EXIT_CONFLICT)
            d.update(status="closed", outcome=body or _t("debate.user_closed_outcome"), closed_at=now_iso())
            _decide(root, f"debate#{d['id']} ({d['type']})", d["title"], _t("debate.user_closed_decision", outcome=d["outcome"]), USER)
            note = _t("debate.user_closed_note", outcome=d["outcome"])
        elif me not in d["participants"] and me != USER and not (act == "say" and _is_helper(root, me)):
            raise AstError(f"{me} is not a participant of D{d['id']}", EXIT_CONFLICT)
        elif act == "say":
            if not body:
                raise AstError("say needs --body")
            d["posts"].append({"by": me, "at": now_iso(), "body": body})
            note = f"{me}: {body}"
        elif act == "propose":
            _forbid_helper(root, me, "debate propose")
            if not body:
                raise AstError("propose needs --body with the full revised proposal")
            d["revisions"].append({"by": me, "at": now_iso(), "text": body})
            d["stances"] = {me: {"rev": len(d["revisions"]), "stance": "agree", "reason": _t("debate.proposer"), "at": now_iso()}} if me in d["participants"] else {}
            note = _t("debate.new_rev", me=me, rev=len(d["revisions"]), body=body)
        else:  # agree / object
            _forbid_helper(root, me, f"debate {act}")
            if me == USER:
                raise AstError("the user is not a participant; use `say` or `close`")
            if act == "object" and not body:
                raise AstError("object needs --body with the reason (and ideally what would make you agree)")
            d["stances"][me] = {"rev": len(d["revisions"]), "stance": "agree" if act == "agree" else "object",
                                "reason": body, "at": now_iso()}
            note = f"{me}: {_t('debate.agree') if act == 'agree' else _t('debate.object')}" + (f" — {body}" if body else "")
        agreed = _consensus(root, d)
        _write_json(path, d)
    if agreed:
        done_hint = _t("debate.done_hint") if d["type"] == "done" else ""
        note = "\n".join(x for x in (note, _absent_note(d)) if x)
        _notify(root, me, d["participants"] + [USER], _t("debate.agreed", id=d["id"], title=d["title"], note=note, outcome=d["outcome"], hint=done_hint), "debate", f"debate#{d['id']}")
    else:
        _notify(root, me, d["participants"] + [USER], _t("debate.update", id=d["id"], title=d["title"], note=note), "debate", f"debate#{d['id']}")
    _sweep(root)
    print(_debate_view(_item(root, "debates", d["id"], "debate")[1]))
    return 0


# ── file locks + worktrees ────────────────────────────────────────────────────

def _norm(root: Path, path: str) -> str:
    p = Path(path).resolve()
    wt_root = (root / "worktrees").resolve()
    try:
        rel_wt = p.relative_to(wt_root)
        if len(rel_wt.parts) >= 2:
            return Path(*rel_wt.parts[1:]).as_posix()
    except ValueError:
        pass
    try:
        return p.relative_to(root.parent.resolve()).as_posix()
    except ValueError:
        return p.as_posix()


def _sibling(name: str):
    """Modules that sit next to this file; found even under `python -I` (no script dir on sys.path)."""
    here = str(Path(__file__).resolve().parent)
    if here not in sys.path:
        sys.path.insert(0, here)
    import importlib
    return importlib.import_module(name)


def _graph():
    return _sibling("warren_graph")


def _auto_lock_minutes(root: Path) -> float:
    try:
        return float(_config(root).get("auto_lock_minutes", DEFAULT_AUTO_LOCK_MIN))
    except (TypeError, ValueError):
        return DEFAULT_AUTO_LOCK_MIN


def _locks(root: Path) -> dict[str, dict]:
    """Locks in force: {path: {owner, at, note[, auto, used]}}. Automatic ones expire by themselves."""
    raw = _read_json(root / "locks.json", {}) or {}
    since = datetime.now(UTC) - timedelta(minutes=_auto_lock_minutes(root))
    return {k: v for k, v in raw.items() if isinstance(v, dict) and (not v.get("auto") or _parse_iso(v.get("used") or v.get("at", "")) > since)}


def _release_auto(root: Path, name: str | None) -> None:
    """The agent finished its task: give back what it was editing, unless it has another one (caller holds the lock)."""
    if not name or any(t["owner"] == name and t["status"] == "claimed" for t in _items(root, "tasks")):
        return
    locks = _locks(root)
    keep = {k: v for k, v in locks.items() if not (v.get("auto") and v["owner"] == name)}
    if len(keep) != len(locks):
        _write_json(root / "locks.json", keep)


def edit_guard(root: Path, me: str, files: list[str], in_worktree: bool) -> str | None:
    """Called by the hook right before `me` edits `files` (project-relative). Returns why not, or None after claiming them.

    Check and claim happen under one lock, so two agents can never both get the same file. It refuses instead of
    waiting: agents that wait for each other's files would deadlock. A worktree has its own copy of every file, so
    there only locks taken by hand count, and overlapping edits are reported because they will meet in a merge."""
    minutes = _auto_lock_minutes(root)
    files = [f for f in files if not Path(f).is_absolute() and not f.startswith((TUNNEL + "/", "../"))]
    if not files:
        return None
    with _locked(root):
        locks = _locks(root)
        for f in files:
            v = locks.get(f)
            if v and v["owner"] != me and not (in_worktree and v.get("auto")):
                tasks = ", ".join(f"#{t['id']}" for t in _items(root, "tasks") if t["owner"] == v["owner"] and t["status"] == "claimed")
                return _t("lock.editing" if v.get("auto") else "lock.held", path=f, owner=v["owner"], ago=_ago_short(v.get("at")),
                          task=f" ({_t('lock.task', ids=tasks)})" if tasks else "", note=f" ({v['note']})" if v.get("note") else "")
        if minutes > 0 and not in_worktree:
            for f in files:
                if f not in locks:
                    locks[f] = {"owner": me, "at": now_iso(), "note": "", "auto": True}
                if locks[f].get("auto"):
                    locks[f]["used"] = now_iso()
            _write_json(root / "locks.json", locks)
        if (root / "worktrees").is_dir():
            _note_overlap(root, me, files, in_worktree)
    return None


def _note_overlap(root: Path, me: str, files: list[str], in_worktree: bool) -> None:
    """Tell two agents once when they change the same file in different copies (caller holds the lock)."""
    ep = root / "edits.json"
    edits = _read_json(ep, {}) or {}
    agents = _agents(root)
    since = datetime.now(UTC) - timedelta(hours=4)
    here = "wt" if in_worktree else "main"
    for f in files:
        by = edits.setdefault(f, {})
        for n in list(by):
            if n not in agents or _parse_iso(by[n]["at"]) < since:
                del by[n]
        told = by.get(me, {}).get("told", [])
        for n, e in by.items():
            if n != me and n not in told and (in_worktree or e["in"] == "wt"):
                told = [*told, n]
                e["told"] = [*e.get("told", []), me]
                _notify(root, "warren", [me, n], _t("lock.overlap", path=f, a=me, b=n))
        by[me] = {"at": now_iso(), "in": here, "told": told}
    _write_json(ep, {f: by for f, by in edits.items() if by})


def cmd_lock(root: Path, action: str, me: str | None, paths: list[str], note: str, force: bool) -> int:
    lf = root / "locks.json"
    if action == "list":
        for k, v in sorted(_locks(root).items()):
            print(f"{k}  ← {v['owner']} since {v['at']}  {'(auto) ' if v.get('auto') else ''}{v.get('note', '')}")
        return 0
    me = _require(root, me)
    _touch(root, me)
    _forbid_helper(root, me, f"lock {action}")
    if not paths:
        raise AstError("give at least one path")
    keys = [_norm(root, x) for x in paths]
    with _locked(root):
        locks = _locks(root)
        if action == "add":
            taken = [f"{k} ({locks[k]['owner']})" for k in keys if k in locks and locks[k]["owner"] != me]
            if taken:  # all-or-nothing
                raise AstError("already locked: " + ", ".join(taken), EXIT_CONFLICT)
            for k in keys:
                locks[k] = {"owner": me, "at": now_iso(), "note": note}
        else:
            others = [k for k in keys if k in locks and locks[k]["owner"] != me and not (force and me == USER)]
            if others:
                raise AstError("not your lock: " + ", ".join(others) + " (the user may --force)", EXIT_CONFLICT)
            for k in keys:
                locks.pop(k, None)
        _write_json(lf, locks)
    print(f"[wrn] {action} {', '.join(keys)}")
    if action == "add" and (root / "graph.db").exists():  # opt-in: only once `wrn graph index` has been run
        try:
            for w in _graph().lock_warnings(root, sys.modules[__name__], me, keys)[:15]:
                print(f"[wrn graph] ⚠ {w}")
        except Exception as e:  # the graph is advisory: never fail a lock because of it
            print(_t("graph.impact_skipped", error=e))
    return 0


def _git(repo: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True, encoding="utf-8", errors="replace", check=False,
                          **NO_WINDOW)


def cmd_worktree(root: Path, action: str, me: str | None, base: str) -> int:
    repo = root.parent
    if _git(repo, "rev-parse", "--show-toplevel").returncode != 0:
        raise AstError(f"{repo} is not a git repository")
    if action == "list":
        sys.stdout.write(_git(repo, "worktree", "list").stdout)
        return 0
    me = _require(root, me)
    _touch(root, me)
    _forbid_helper(root, me, f"worktree {action}")
    path, branch = root / "worktrees" / me, f"warren/{me}"
    if _git(repo, "rev-parse", "--verify", "--quiet", branch).returncode != 0 and \
            _git(repo, "rev-parse", "--verify", "--quiet", f"ast/{me}").returncode == 0:
        branch = f"ast/{me}"  # made before the rename: keep working on it
    if action == "add":
        if path.exists():
            print(f"[wrn] worktree already at {path} (branch {branch})")
            return 0
        if base.startswith("-"):  # passed to `git worktree add`: never let it become an option
            raise AstError(f"invalid --base {base!r}")
        has_branch = _git(repo, "rev-parse", "--verify", "--quiet", branch).returncode == 0
        args = ["worktree", "add", str(path), branch] if has_branch else ["worktree", "add", "-b", branch, str(path), base]
        r = _git(repo, *args)
        if r.returncode != 0:
            raise AstError(r.stderr.strip())
        with _locked(root):
            ap = root / "agents" / f"{me}.json"
            a = _read_json(ap)
            if a:
                a["worktree"] = str(path)
                _write_json(ap, a)
        print(f"[wrn] worktree {path} on branch {branch}. work there; `wrn` commands still reach this tunnel.")
        return 0
    r = _git(repo, "worktree", "remove", str(path))  # refuses on uncommitted changes: never lose work
    if r.returncode != 0:
        raise AstError(r.stderr.strip() + " (commit or stash first; branch is kept)")
    with _locked(root):
        ap = root / "agents" / f"{me}.json"
        a = _read_json(ap)
        if a:
            a.pop("worktree", None)
            _write_json(ap, a)
    print(f"[wrn] removed worktree {path}; branch {branch} kept")
    return 0


# ── progress (permanent) ──────────────────────────────────────────────────────

def cmd_progress(progress_file: Path, *, sender: str, body: str, task: str, status: str, commit: str | None) -> int:
    ts = now_iso()
    safe_task = re.sub(r"\s+", "-", task.strip()) or "general"
    safe_status = re.sub(r"\s+", "-", status.strip()) or "in_progress"
    commit_suffix = f" · `{commit.strip()}`" if (commit and commit.strip()) else ""
    entry = (
        f"<!-- progress:start agent={sender} task={safe_task} status={safe_status} ts={ts} -->\n"
        f"### [{ts}] {sender} · {safe_task} · {safe_status}{commit_suffix}\n\n"
        f"{body.rstrip()}\n"
        "<!-- progress:end -->\n\n"
    )
    with _locked(progress_file.parent):
        with progress_file.open("a+", encoding="utf-8", newline="\n") as fh:
            fh.seek(0, os.SEEK_END)
            if fh.tell() == 0:
                fh.write(_t("progress.header"))
            fh.write(entry)
            fh.flush()
            os.fsync(fh.fileno())
    print(f"[progress] logged ({sender} · {safe_task} · {safe_status}) -> {progress_file}")
    return 0


def cmd_progress_log(progress_file: Path, *, sender: str | None, task: str | None, tail: int) -> int:
    if not progress_file.exists():
        print(f"[progress] no log yet at {progress_file}")
        return 0
    matches = list(_ENTRY_RE.finditer(progress_file.read_text(encoding="utf-8")))
    matches = [m for m in matches if (not sender or m.group("agent") == sender) and (not task or m.group("task") == task)]
    if tail > 0:
        matches = matches[-tail:]
    if not matches:
        print("[progress] no matching entries")
    for m in matches:
        sys.stdout.write(m.group("body").strip() + "\n\n")
    return 0


# ── overview ──────────────────────────────────────────────────────────────────

def _ago_short(ts: str | None) -> str:
    try:
        sec = (datetime.now(timezone.utc) - _parse_iso(ts or "")).total_seconds()
    except (ValueError, TypeError):
        return "-"
    return f"{sec:.0f}s" if sec < 90 else f"{sec / 60:.0f}m" if sec < 5400 else f"{sec / 3600:.0f}h" if sec < 172800 else f"{sec / 86400:.0f}d"


def cmd_status(root: Path, *, reap: bool = False) -> int:
    """Concise overview: only sections with something in them, then one line of totals."""
    if reap:
        _reap(root)
    print(f"tunnel: {root}")
    agents = _agents(root)
    live = sum(not a.get("stale") for a in agents.values())
    print(_paint(f"agents: {live} live / {len(agents)}", "1"))
    for n, a in agents.items():
        unread = len(_unread(root, n))
        flags = " ".join(x for x in ("STALE" if a.get("stale") else "", "waiting" if _is_waiting(root, n) else "",
                                     "helper/ro" if a.get("kind") == "helper" else "") if x)
        print(f"  {n:14s} {a.get('kind', ''):8s} {_ago_short(a.get('last_seen')):>4} ago"
              f"{'  ' + str(unread) + ' unread' if unread else ''}{'  [' + flags + ']' if flags else ''}  {a.get('role', '')}"
              .rstrip())
    debates = [d for d in _items(root, "debates") if d["status"] == "open"]
    print(f"open debates: {len(debates)}")
    for d in debates:
        print(f"  D{d['id']:<4} {d['type']:8s} {d['title']}  " + _t("debate.owed_status", names=", ".join(_owes(d)) or "-"))
    tasks = _items(root, "tasks")
    counts = {s: sum(t["status"] == s for t in tasks) for s in (*TASK_STATUSES, "waiting")}
    if tasks:
        print(_paint("tasks: " + " · ".join(f"{s} {n}" for s, n in counts.items() if n), "1"))
        for t in sorted((t for t in tasks if t["status"] != "done"), key=lambda t: (PRIORITIES[t.get("priority", "normal")], t["id"])):
            print("  " + _task_line(t))
    reviews = [r for r in _items(root, "reviews") if r["status"] == "pending"]
    if reviews:
        print("pending reviews: " + ", ".join(f"R{r['id']}({r['by']}→{','.join(r['reviewers'])})" for r in reviews))
    qs = [q for q in _items(root, "forum") if q["status"] == "open"]
    if qs:
        print(f"open questions: {len(qs)}")
    for q in qs:
        print(f"  Q{q['id']:<4} {len(q['posts'])} answers  {q['title']}")
    polls = [p for p in _items(root, "polls") if p["status"] == "open"]
    if polls:
        print("open polls: " + ", ".join(f"P{p['id']} {p['title']} ({len(p['votes'])}/{len(p['voters'])})" for p in polls))
    floor = _read_json(root / "floor.json", {"queue": []}).get("queue", [])
    if floor:
        print("floor: " + ", ".join(floor))
    locks = _locks(root)
    print(f"questions: {len(qs)} · polls: {len(polls)} · reviews: {len(reviews)} · "
          f"locks: {len(locks)} · user mailbox unread: {len(_unread(root, USER))}")
    try:
        for line in _activity().status_lines(root):
            print(line)
    except Exception:
        pass
    return 0


def cmd_log(root: Path, n: int, follow: bool) -> int:
    f = root / "transcript.md"
    f.touch()
    lines = f.read_text(encoding="utf-8").splitlines()
    sys.stdout.write("\n".join(lines[-n:]) + "\n" if lines else "")
    sys.stdout.flush()
    if not follow:
        return 0
    with f.open(encoding="utf-8") as fh:
        fh.seek(0, os.SEEK_END)
        try:
            while True:
                chunk = fh.read()
                if chunk:
                    sys.stdout.write(chunk)
                    sys.stdout.flush()
                time.sleep(0.5)
        except KeyboardInterrupt:
            return 0


def cmd_setup(target: Path, lang_opt: str | None = None) -> int:
    root = target.resolve() / TUNNEL
    legacy = next((target.resolve() / t for t in LEGACY_TUNNELS if (target.resolve() / t / ".lock").exists()), None)
    if legacy and not root.exists():  # a tunnel from before the rename: keep it (worktrees and history live there)
        root = legacy
    lg = set_lang(root, lang_opt)
    if root == legacy:
        print(_t("setup.legacy", root=root))
    for d in (*ITEM_DIRS, f"mail/{USER}"):
        (root / d).mkdir(parents=True, exist_ok=True)
    (root / ".lock").touch()  # marks a live tunnel (a committed copy inside a worktree has none)
    gi = root / ".gitignore"
    have = gi.read_text(encoding="utf-8").splitlines() if gi.exists() else []
    missing = [x for x in GITIGNORE if x not in have]
    if missing:  # messages are ephemeral; tasks/forum/progress/decisions can be committed
        gi.write_text("\n".join(have + missing) + "\n", encoding="utf-8")
    if lang_opt:  # remembered for every agent of this tunnel ($WARREN_LANG still wins per process)
        cfg = _config(root)
        cfg["lang"] = lg
        _write_json(root / "config.json", cfg)
    proto = root / "PROTOCOL.md"
    current = proto.read_text(encoding="utf-8") if proto.exists() else None
    if current is None or (current != RULES[lg] and current in RULES.values()):
        proto.write_text(RULES[lg], encoding="utf-8")  # new, or a stock copy in the other language
    elif current != RULES[lg]:  # keep project-local edits on re-run
        print(t("setup.proto_kept", path=proto))
    old = target.resolve() / ".cgt"  # import history from the 2-agent cgt tunnel
    for src, dst in ((old / "PROGRESS.md", root / "PROGRESS.md"), (old / "inbox" / "transcript.md", root / "transcript.md")):
        if src.exists() and not dst.exists():
            shutil.copy2(src, dst)
            print(_t("setup.imported", src=src))
    print(_t("setup.ready", root=root, lang=lg))
    return 0


def cmd_rule(root: Path | None, me: str | None) -> int:
    proto = root / "PROTOCOL.md" if root else None
    text = proto.read_text(encoding="utf-8") if proto and proto.exists() else rules_text()
    if root is None:
        sys.stdout.write(t("rule.no_tunnel") + "\n")
    else:
        agents = _agents(root)
        listing = ", ".join(f"{n}({a.get('role') or a.get('kind')})" for n, a in agents.items()) or "-"
        sys.stdout.write(t("rule.header", root=root, listing=listing) + "\n")
        if me and me not in agents:
            sys.stdout.write(t("rule.not_joined", me=me) + "\n")
    if me:
        text = text.replace("<me>", me)
        sys.stdout.write(t("rule.you_are", me=me) + "\n")
    sys.stdout.write("\n" + text)
    return 0


def cmd_decisions(root: Path, tail: int) -> int:
    f = root / "DECISIONS.md"
    if not f.exists():
        print("[wrn] no decisions yet")
        return 0
    text = f.read_text(encoding="utf-8")
    blocks = [b.strip() for b in re.split(r"(?m)^(?=## \[\d{4}-\d{2}-\d{2}T)", text) if b.lstrip().startswith("## [")]
    for b in blocks[-tail:] if tail > 0 else blocks:
        print(b + "\n")
    return 0


# ── Claude Code hooks ─────────────────────────────────────────────────────────

def cmd_hook(stdin_text: str, kind: str | None = None, event: str | None = None) -> int:
    """Agent hook entry point. Always exits 0 (except Kiro/Windsurf denials, which need exit 2).

    `--kind` other than claude: activity record + file-lock check only (warren_activity.hook).
    Claude Code (no --kind): PreToolUse/PostToolUse also go to the activity log; then, as before,
    inject unread mail into context and keep the agent from stopping mid-debate.
    Silent no-op (exit 0, no output) outside a tunnel or for sessions that never joined.
    """
    reply = None
    try:
        if (kind or "claude").lower() not in ("claude", "claude-code"):
            out, err, code = _activity().hook(stdin_text, kind, event)
            if out:
                print(out)
            if err:
                sys.stderr.write(err + "\n")
            return code
        ev = json.loads(stdin_text or "{}")
        name = ev.get("hook_event_name", "")
        if name in ("PreToolUse", "PostToolUse"):
            try:
                reply, _, _ = _activity().hook(stdin_text, "claude", None)
            except Exception:
                reply = None
            if name == "PreToolUse":
                if reply:
                    print(reply)
                return 0
        if ev.get("agent_id"):  # a subagent's tool call: it is not the session owner, so never consume its mail here
            return 0
        root = _find_tunnel(Path(ev.get("cwd") or os.getcwd()))
        me = _session_agent(root, ev.get("session_id")) if root else None
        if env_me := (_env("AGENT") or "").strip().lower():
            me = env_me if root and NAME_RE.match(env_me) and (root / "agents" / f"{env_me}.json").exists() else None
        if not me:
            return 0
        set_lang(root)
        inp = ev.get("tool_input")
        _touch(root, me, active=not _WAIT_CMD.search(str(inp.get("command", "")) if isinstance(inp, dict) else ""))
        if name == "Stop":
            debates = [d for d in _items(root, "debates") if d["status"] == "open" and me in d["participants"]]
            owed = [d for d in debates if me in _owes(d)]
            if owed:
                reason = "\n\n".join(_debate_view(d) for d in owed)
                reason = _t("hook.owed", me=me, views=reason)
            elif votes := [p for p in _items(root, "polls") if p["status"] == "open" and me in _poll_owes(p)]:
                reason = _t("hook.owed_poll", me=me, views="\n\n".join(_poll_view(p) for p in votes))
            elif debates and not _is_waiting(root, me):
                reason = _t("hook.open_debates", ids=", ".join("D" + str(d["id"]) for d in debates), me=me)
            elif not _is_waiting(root, me) and (msgs := _consume_unread(root, me)):
                reason = _t("hook.unread_stop", me=me, n=len(msgs), msgs="\n".join(_fmt(m) for m in msgs))
            else:
                return 0
            print(json.dumps({"decision": "block", "reason": reason}, ensure_ascii=False))
            return 0
        msgs = _consume_unread(root, me)
        if not msgs:
            return 0
        text = _t("hook.unread", me=me, n=len(msgs), msgs="\n".join(_fmt(m) for m in msgs))
        print(json.dumps({"hookSpecificOutput": {"hookEventName": name, "additionalContext": text}}, ensure_ascii=False))
    except Exception as e:  # a hook must never break the session
        sys.stderr.write(f"[wrn hook] {e}\n")
    return 0


def _is_hook_cmd(command: str) -> bool:
    s = command.strip()
    if not s:
        return False
    try:
        parts = [p.strip("\"'") for p in shlex.split(s, posix=False)]
    except ValueError:
        parts = [p.strip("\"'") for p in s.split()]
    # `... hook` or `... hook --kind <k> [--event pre|post]`
    if "hook" not in parts:
        return False
    at = len(parts) - 1 - parts[::-1].index("hook")
    tail = parts[at + 1:]
    if len(tail) % 2 or any(tail[i] not in ("--kind", "--event") for i in range(0, len(tail), 2)) or at < 1:
        return False
    for tok in parts[:at]:
        low = tok.replace("\\", "/").lower()
        base = low.rsplit("/", 1)[-1]
        if base.rsplit(".", 1)[0] in ("wrn", "warren", "ast") and base.rsplit(".", 1)[-1] in (base, "cmd", "exe", "bat", "ps1") \
                or any(x in low for x in ("agent_social_tunnel", "agent-social-tunnel", "/warren.py")):
            return True
    return False


def _format_hook_cmd(exe: str) -> str:
    if os.name == "nt":
        if exe.lower().endswith(".py"):
            return f'"{sys.executable}" "{exe}" hook'
        return f'"{exe}" hook' if " " in exe else f"{exe} hook"
    return f"{shlex.quote(exe)} hook" if " " in exe else f"{exe} hook"


def cmd_hook_install(settings_path: Path | None, kind: str | None = None, remove: bool = False, list_only: bool = False) -> int:
    """Install Warren's hook into one agent (default Claude Code); see warren_activity.SPEC for the 16 supported."""
    return _activity().cmd_hook_install(kind, settings_path, remove, list_only)


def _activity():
    mod = _sibling("warren_activity")
    mod.W = sys.modules[__name__]
    return mod


# ── web dashboard ─────────────────────────────────────────────────────────────

_PAGE = """<!doctype html><html lang="@@lang@@"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Warren dashboard</title><style>
:root{--bg:#fafafa;--fg:#1d1d1f;--card:#fff;--line:#ddd;--accent:#2563eb}
@media (prefers-color-scheme:dark){:root{--bg:#111;--fg:#eee;--card:#1b1b1b;--line:#333;--accent:#60a5fa}}
body{margin:0;padding:16px;background:var(--bg);color:var(--fg);font:14px/1.5 system-ui,sans-serif}
main{max-width:1100px;margin:auto;display:grid;gap:16px;grid-template-columns:repeat(auto-fit,minmax(320px,1fr))}
section{background:var(--card);border:1px solid var(--line);border-radius:8px;padding:12px;min-width:0}
pre{white-space:pre-wrap;word-break:break-word;margin:0;font:12px/1.45 ui-monospace,monospace;max-height:70vh;overflow:auto}
textarea{width:100%;box-sizing:border-box;min-height:80px;background:var(--bg);color:var(--fg);border:1px solid var(--line);border-radius:6px;padding:8px;font:inherit}
button{margin-top:8px;padding:6px 14px;border:0;border-radius:6px;background:var(--accent);color:#fff;font:inherit;cursor:pointer}
h2{font-size:14px;margin:0 0 8px}</style></head><body><main>
<section><h2>@@dash.say@@</h2><form id="f"><textarea name="body" required></textarea><button>@@dash.send@@</button> <span id="ok"></span></form>
<h2 style="margin-top:16px">@@dash.status@@</h2><pre id="status"></pre></section>
<section><h2>@@dash.chat@@</h2><pre id="log"></pre></section>
<section style="grid-column:1/-1"><h2>@@dash.activity@@ <select id="ag"><option value="">@@dash.all@@</option></select></h2>
<pre id="now" style="margin-bottom:8px"></pre><pre id="act"></pre></section></main><script>
const T=new URLSearchParams(location.search).get('t');
function keepEnd(el,txt){const atEnd=el.scrollTop+el.clientHeight>=el.scrollHeight-20;el.textContent=txt;if(atEnd)el.scrollTop=el.scrollHeight}
async function tick(){const r=await fetch('/api?t='+encodeURIComponent(T));if(!r.ok)return;const j=await r.json();
document.getElementById('status').textContent=j.status;keepEnd(document.getElementById('log'),j.log);
const sel=document.getElementById('ag');for(const n of j.agents||[]){if(![...sel.options].some(o=>o.value===n)){const o=document.createElement('option');o.value=o.textContent=n;sel.appendChild(o)}}
const a=await fetch('/api/activity?n=300&agent='+encodeURIComponent(sel.value)+'&t='+encodeURIComponent(T));if(!a.ok)return;const k=await a.json();
document.getElementById('now').textContent=k.now;keepEnd(document.getElementById('act'),k.text||@@js:dash.empty@@)}
document.getElementById('f').onsubmit=async e=>{e.preventDefault();const fd=new FormData(e.target);fd.append('t',T);
const r=await fetch('/say',{method:'POST',body:new URLSearchParams(fd)});const txt=await r.text();
document.getElementById('ok').textContent=r.ok?@@js:dash.sent@@:(@@js:dash.failed@@+txt.trim());
if(r.ok)e.target.reset();tick()};tick();setInterval(tick,3000);</script></body></html>"""


def _page() -> str:
    """The dashboard page in the tunnel's language."""
    def fill(m: re.Match) -> str:
        key = m.group(1)
        if key == "lang":
            return lang()
        if key.startswith("js:"):
            return json.dumps(_t(key[3:]), ensure_ascii=False).replace("<", "\\u003c")
        return html.escape(_t(key))
    return re.sub(r"@@([a-z:._]+)@@", fill, _PAGE)


def _capture(fn, *args, **kwargs) -> tuple[int, str]:
    buf = io.StringIO()
    rc = 0
    with _CAPTURE_LOCK:
        with redirect_stdout(buf), redirect_stderr(buf):
            try:
                res = fn(*args, **kwargs)
                rc = res if isinstance(res, int) else 0
            except AstError as e:
                buf.write(f"[wrn] {e}\n")
                rc = e.code
    return rc, buf.getvalue()


def _make_server(root: Path, port: int):
    """The dashboard / app server: 127.0.0.1 only, every call needs the secret token. Returns (server, url)."""
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
    from urllib.parse import parse_qs, urlparse

    token = secrets.token_urlsafe(16)  # other web pages can reach localhost: require the secret on every call

    class H(BaseHTTPRequestHandler):
        def log_message(self, *a) -> None:
            pass

        def _ok_request(self, t: str | None) -> bool:
            # Host check defeats DNS rebinding (an attacker's name resolving to 127.0.0.1); the token defeats CSRF
            # and other local pages. Compare bytes: compare_digest raises on non-ASCII str.
            host = (self.headers.get("Host") or "").rsplit(":", 1)[0].lower()
            origin = self.headers.get("Origin")  # browsers send it on cross-site POST/fetch: only our own page may call
            port = self.server.server_address[1]
            if origin is not None and origin.lower() not in (f"http://127.0.0.1:{port}", f"http://localhost:{port}"):
                return False
            return host in ("127.0.0.1", "localhost") and t is not None and \
                secrets.compare_digest(t.encode("utf-8"), token.encode("utf-8"))

        def _send(self, code: int, body: str, ctype: str = "text/plain; charset=utf-8") -> None:
            headers = {"Content-Type": ctype, "X-Content-Type-Options": "nosniff", "Referrer-Policy": "no-referrer",
                       "Cache-Control": "no-store", "X-Frame-Options": "DENY"}
            if ctype.startswith("text/html"):  # only our own inline script may run; nothing loads from elsewhere
                nonce = secrets.token_urlsafe(16)
                body = body.replace("<script>", f'<script nonce="{nonce}">')
                headers["Content-Security-Policy"] = (
                    f"default-src 'none'; script-src 'nonce-{nonce}'; style-src 'unsafe-inline'; img-src data:; "
                    "connect-src 'self'; base-uri 'none'; form-action 'self'; frame-ancestors 'none'")
            data = body.encode("utf-8")
            self.send_response(code)
            for k, v in headers.items():
                self.send_header(k, v)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def do_GET(self) -> None:
            u = urlparse(self.path)
            t = parse_qs(u.query).get("t", [None])[0]
            if not self._ok_request(t):
                return self._send(403, "forbidden")
            if u.path == "/":
                return self._send(200, _app().page(root), "text/html; charset=utf-8")
            if u.path == "/classic":
                return self._send(200, _page(), "text/html; charset=utf-8")
            if u.path == "/api/state":
                return self._send(200, json.dumps(_app().state(root), ensure_ascii=False), "application/json")
            if u.path == "/api":
                _, status_out = _capture(cmd_status, root)
                _, log_out = _capture(cmd_log, root, 300, False)
                return self._send(200, json.dumps({"status": status_out, "log": log_out, "agents": list(_agents(root))},
                                                  ensure_ascii=False), "application/json")
            if u.path == "/api/activity":
                q = parse_qs(u.query)
                try:
                    n = max(1, min(2000, int(q.get("n", ["200"])[0])))
                except ValueError:
                    n = 200
                data = _activity().api(root, q.get("agent", [""])[0] or None, n)
                return self._send(200, json.dumps(data, ensure_ascii=False), "application/json")
            self._send(404, "not found")

        def _drain(self, n: int) -> None:
            """Discard a refused body (bounded). Closing with unread data resets the connection, which can
            destroy the reply before the browser has read it."""
            left = min(n, 2_000_000)
            try:
                self.connection.settimeout(2)
                while left > 0:
                    chunk = self.rfile.read1(min(left, 65536))
                    if not chunk:
                        break
                    left -= len(chunk)
            except OSError:
                pass  # the client went away

        def do_POST(self) -> None:
            try:
                n = int(self.headers.get("Content-Length") or 0)
            except ValueError:
                return self._send(400, "bad length")
            if n < 0 or n > 100_000:
                self._send(413, "too large")
                self._drain(n)
                return None
            form = parse_qs(self.rfile.read(n).decode("utf-8", errors="replace"))
            path = urlparse(self.path).path
            if path not in ("/say", "/api/send", "/api/read") or not self._ok_request(form.get("t", [None])[0]):
                return self._send(403, "forbidden")
            if path == "/api/read":
                return self._send(200, str(_app().mark_read(root)))
            body = form.get("body", [""])[0]
            if not body.strip():
                return self._send(400, "empty")
            if path == "/api/send":
                try:
                    return self._send(200, _app().send(root, form.get("to", [""])[0], body))
                except AstError as e:
                    return self._send(400, str(e))
            rc, out = _capture(cmd_say, root, body, allow_agent_env=True)
            self._send(200 if rc == 0 else 400, html.escape(out))

    srv = ThreadingHTTPServer(("127.0.0.1", port), H)
    return srv, f"http://127.0.0.1:{srv.server_address[1]}/?t={token}"


def _app():
    mod = _sibling("warren_app")
    mod.W = sys.modules[__name__]
    return mod


def cmd_serve(root: Path, port: int) -> int:
    srv, url = _make_server(root, port)
    print(f"[wrn] dashboard: {url}  (Ctrl+C to stop; `wrn app` opens it as a window)", flush=True)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    return 0


# ── MCP server (stdio) ────────────────────────────────────────────────────────

def _mcp_inspect(args: list[str]) -> tuple[str | None, bool]:
    """Validate args for MCP safety and report whether the command may block."""
    buf = io.StringIO()
    try:
        with _CAPTURE_LOCK, redirect_stdout(buf), redirect_stderr(buf):
            ns = build_parser().parse_args(args)
    except SystemExit:
        return None, False
    # long-running servers, arbitrary shell, the API-key helper, and editing the user's agent configs stay with the user
    if ns.command in ("mcp", "serve", "app", "watch", "shell", "helper", "hook-install"):
        return "not available over MCP", False
    if ns.command == "log" and ns.follow:
        return "log --follow is not available over MCP", False
    if ns.command == "wait" and not ns.nowait and ns.timeout <= 0:
        return "wait over MCP requires --timeout N (> 0) or --nowait", False
    if ns.command == "floor" and ns.action == "request" and ns.timeout <= 0:
        return "floor request over MCP requires --timeout N (> 0)", False
    blocking = (ns.command == "wait" and not ns.nowait) or (ns.command == "floor" and ns.action == "request")
    return None, blocking


def cmd_mcp(root_hint: Path | None) -> int:
    """Minimal MCP stdio server exposing one tool, `warren`, that runs any wrn subcommand."""
    real_in, real_out = sys.stdin, sys.stdout
    os.environ["WARREN_MCP"] = "1"  # every MCP caller is an agent: never let it act as the human user
    reply_lock = threading.Lock()
    workers: list[threading.Thread] = []
    script_path = str(Path(__file__).resolve())
    tool = {
        "name": "warren",
        "description": ("Warren: talk to other coding agents and the user through the project's .warren/ folder. "
                        "Pass CLI arguments, e.g. [\"status\"], [\"check\",\"--for\",\"gemini\"], "
                        "[\"send\",\"--from\",\"gemini\",\"--to\",\"claude\",\"--body\",\"hi\"], "
                        "[\"wait\",\"--for\",\"gemini\",\"--timeout\",\"600\"]. Pass [\"--dir\",\"/path/.warren\", ...] if cwd is elsewhere. "
                        "Start with [\"rule\",\"--for\",\"<you>\"]. Always give wait/floor request a --timeout (or use check/--nowait)."),
        "inputSchema": {"type": "object", "properties": {
            "args": {"type": "array", "items": {"type": "string"}, "description": "wrn CLI arguments"},
            "stdin": {"type": "string", "description": "optional text piped to the command (message bodies)"}},
            "required": ["args"]},
    }

    def reply(mid, result=None, error=None) -> None:
        msg = {"jsonrpc": "2.0", "id": mid, **({"error": error} if error else {"result": result})}
        with reply_lock:
            real_out.write(json.dumps(msg, ensure_ascii=False) + "\n")
            real_out.flush()

    def run_blocking(mid, cmd_args: list[str], stdin_text: str) -> None:
        env = {**os.environ, "PYTHONUTF8": "1"}
        r = subprocess.run([sys.executable, script_path, *cmd_args], input=stdin_text, capture_output=True, text=True,
                           encoding="utf-8", errors="replace", env=env, check=False, **NO_WINDOW)
        out = r.stdout + r.stderr
        reply(mid, {"content": [{"type": "text", "text": f"{out}\n(exit {r.returncode})"}], "isError": r.returncode != 0})

    for line in real_in:
        if not line.strip():
            continue
        try:
            req = json.loads(line)
        except json.JSONDecodeError:
            continue
        if not isinstance(req, dict):
            continue
        method, mid = req.get("method"), req.get("id")
        if mid is None:
            continue  # notification
        if method == "initialize":
            reply(mid, {"protocolVersion": req.get("params", {}).get("protocolVersion", "2025-06-18"),
                        "capabilities": {"tools": {}}, "serverInfo": {"name": "warren", "version": "1"}})
        elif method == "tools/list":
            reply(mid, {"tools": [tool]})
        elif method == "tools/call":
            params = req.get("params") if isinstance(req.get("params"), dict) else {}
            arguments = params.get("arguments") if isinstance(params.get("arguments"), dict) else {}
            raw_args = arguments.get("args", [])
            if not isinstance(raw_args, list):
                reply(mid, {"content": [{"type": "text", "text": "args must be an array of strings"}], "isError": True})
                continue
            args = [str(x) for x in raw_args]
            if root_hint:
                args = ["--dir", str(root_hint), *args]
            reject, blocking = _mcp_inspect(args)
            if reject:
                reply(mid, {"content": [{"type": "text", "text": reject}], "isError": True})
                continue
            stdin_text = arguments.get("stdin", "")
            stdin_text = stdin_text if isinstance(stdin_text, str) else ""
            if blocking:
                t = threading.Thread(target=run_blocking, args=(mid, args, stdin_text), daemon=True)
                workers.append(t)
                t.start()
                continue
            buf = io.StringIO()
            with _CAPTURE_LOCK:
                sys.stdin = io.StringIO(stdin_text)
                try:
                    with redirect_stdout(buf), redirect_stderr(buf):
                        try:
                            code = main(args)
                        except SystemExit as e:  # argparse errors
                            code = e.code if isinstance(e.code, int) else 2
                finally:
                    sys.stdin = real_in
            reply(mid, {"content": [{"type": "text", "text": f"{buf.getvalue()}\n(exit {code})"}], "isError": code not in (0, None)})
        elif method == "ping":
            reply(mid, {})
        else:
            reply(mid, error={"code": -32601, "message": f"unknown method {method}"})
    for t in workers:
        t.join()
    return 0


# ── cli ───────────────────────────────────────────────────────────────────────

def _find_tunnel(start: Path) -> Path | None:
    for d in (start, *start.parents):
        for name in (TUNNEL, *LEGACY_TUNNELS):
            if (d / name / ".lock").exists():  # live tunnel; skips a committed copy inside a worktree
                return d / name
    return None


def _body(a: argparse.Namespace, required: bool = True) -> str:
    if getattr(a, "body_file", None):
        text = a.body_file.read_text(encoding="utf-8")
    elif getattr(a, "body", None) == "-":
        text = sys.stdin.read()
    elif getattr(a, "body", None) is not None:
        text = a.body
    elif required:
        text = sys.stdin.read()
    else:
        text = ""
    if required and not text.strip():
        raise AstError("empty body")
    return text


# ── CLI polish: names, errors, colour, help, version, doctor, completion ────────

def _norm_agent(name: str | None, *, quiet: bool = False) -> str | None:
    """Agent names are lowercase. Accept `Claude1` as `claude1` and say so once on stderr."""
    if not name or not isinstance(name, str):
        return name
    low = name.strip().lower()
    if low != name and not quiet and NAME_RE.match(low):
        sys.stderr.write(f"[wrn] note: agent names are lowercase; using {low!r} for {name!r}\n")
    return low


def _norm_agent_list(value: str | None) -> str | None:
    """`--to A,@Role,ALL` → names lowercased (roles and kinds already match case-insensitively)."""
    if not value or not isinstance(value, str):
        return value
    parts = [p.strip() for p in value.split(",")]
    out = [p if p.startswith("@") else (_norm_agent(p) or "") for p in parts]
    return ",".join(out)


def _use_color(stream) -> bool:
    if os.environ.get("NO_COLOR") is not None or _env("NO_COLOR"):
        return False
    if os.environ.get("FORCE_COLOR"):
        return True
    try:
        return stream.isatty() and os.environ.get("TERM") != "dumb"
    except (AttributeError, ValueError):
        return False


def _paint(text: str, code: str, stream=None) -> str:
    return f"\033[{code}m{text}\033[0m" if _use_color(stream or sys.stdout) else text


def _err(msg: str, hint: str | None = None) -> None:
    e = sys.stderr
    e.write(f"[wrn] {_paint('error:', '1;31', e)} {msg}\n")
    if hint:
        e.write(f"      {_paint('hint:', '36', e)} {hint}\n")


def _did_you_mean(word: str, choices) -> str | None:
    import difflib
    hit = difflib.get_close_matches(word, list(choices), n=1, cutoff=0.6)
    return hit[0] if hit else None


class _Parser(argparse.ArgumentParser):
    """argparse with Warren-style errors: `[wrn] error: ...` + a hint, exit 2, never a traceback."""

    def format_help(self) -> str:
        if self.prog == "wrn" and not self.epilog:
            self.epilog = _top_help()  # grouped command list, built once every subcommand is registered
        return super().format_help()

    def error(self, message: str):  # noqa: D401 - argparse API
        hint = f"see `{self.prog} --help`"
        m = re.search(r"invalid choice: '?([^'\s]+?)'? \(choose from (.*)\)", message)
        if m:
            choices = [c.strip(" '\"") for c in m.group(2).split(",")]
            message = (f"unknown command {m.group(1)!r}" if self.prog == "wrn"
                       else f"invalid choice {m.group(1)!r} (choose from {', '.join(choices)})")
            if close := _did_you_mean(m.group(1), choices):
                hint = f"did you mean `{self.prog} {close}`?"
        elif "unrecognized arguments" in message:
            hint = f"see `{self.prog} --help` for the flags it accepts"
        _err(message, hint)
        self.exit(EXIT_USAGE)


CMD_GROUPS: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("Core", ("setup", "join", "rule", "status", "send", "check", "wait", "task", "review", "ask", "answer",
              "resolve", "forum", "thread", "poll", "debate", "lock", "worktree", "progress", "progress-log",
              "log", "decisions", "say", "floor", "agents", "leave", "busy", "reap", "doctor", "version")),
    ("Optional", ("graph", "activity", "watch", "shell", "hook", "hook-install", "serve", "app", "mcp",
                  "helper", "completion")),
)

# command → (description, examples). Shown by `wrn <command> --help`.
CMD_HELP: dict[str, tuple[str, str]] = {
    "setup": ("Create a .warren/ tunnel in DIR (default: the current folder). Safe to re-run.",
              "wrn setup\nwrn setup path/to/project"),
    "rule": ("Print the team rules (.warren/PROTOCOL.md) with your name filled in. Read them after joining.",
             "wrn rule --for claude1"),
    "join": ("Register an agent in this tunnel and start the file watcher. Names are lowercase a-z 0-9 _ - "
             "(mixed case is lowercased). Re-joining keeps your history.\n\n"
             "From a Claude Code / Antigravity session the FIRST agent to join becomes that session's default "
             "identity; later agents joined from the same session (subagents) must pass --from/--for.",
             'wrn join claude1 --kind claude --role "backend"\nwrn join gemini1 --kind gemini --role "review"'),
    "leave": ("Unregister: releases your locks and re-opens your claimed tasks. Blocked while you are in an open debate.",
              "wrn leave --for claude1"),
    "agents": ("List registered agents with kind, role and last activity.", "wrn agents"),
    "status": ("One-screen overview: agents, open debates, tasks, reviews, questions, polls, floor and locks.",
               "wrn status\nwrn status --reap"),
    "log": ("Show the conversation transcript (all messages).", "wrn log -n 20\nwrn log -f"),
    "reap": ("Mark agents silent for longer than stale_minutes as stale and free what they hold.",
             "wrn reap\nwrn reap --minutes 30"),
    "busy": ("Tell Warren that you are in one long step (default 30 minutes, at most 120), so debates and polls keep waiting "
             "for you instead of marking you absent.", "wrn busy 45 --for claude1"),
    "decisions": ("Show the agreed decisions (DECISIONS.md).", "wrn decisions --tail 5"),
    "send": ("Send a message to one agent, several (a,b), everyone with a kind or role (@role), all, or the user.",
             'wrn send --from claude1 --to gemini1 --body "PR ready"\n'
             'wrn send --from claude1 --to @review,user --ref task#3 --body "done"\n'
             "echo long text | wrn send --from claude1 --to all"),
    "check": ("Print and mark read your unread mail, without blocking. Exit 0 even when empty.", "wrn check --for claude1"),
    "wait": ("Block until mail arrives, print it and mark it read. Exit 124 on --timeout.",
             "wrn wait --for claude1\nwrn wait --for claude1 --timeout 600\nwrn wait --for claude1 --rule2 --watch gemini1"),
    "say": ("(user only) Message every agent at once and reset the speaking queue.", 'wrn say "stop and summarise"'),
    "floor": ("Speaking queue after a user message: request a turn, speak, then mark done.",
              "wrn floor request --for claude1\nwrn floor done --for claude1\nwrn floor show"),
    "task": ("Shared task board with priorities and dependencies.",
             'wrn task add "Write tests" --from claude1 --priority high --after 2\n'
             "wrn task next --for claude1\nwrn task claim 3 --for claude1\n"
             'wrn task update 3 --status done --note "abc123" --for claude1\nwrn task list --status open'),
    "review": ("Ask other agents to review a change, then approve or request changes.",
               'wrn review request --from claude1 --to gemini1 --commit abc123 --task 3 --body "please check"\n'
               'wrn review approve 1 --from gemini1 --body "LGTM"\nwrn review list --pending'),
    "ask": ("Post a question to the forum (Q&A everyone can answer).", 'wrn ask "Which DB?" --from claude1 --body "pg or sqlite"'),
    "answer": ("Answer a forum question.", 'wrn answer 2 --from gemini1 --body "sqlite: no server"'),
    "resolve": ("Mark a question resolved (author or user), optionally accepting an answer.", "wrn resolve 2 --from claude1 --accept 1"),
    "forum": ("List forum questions.", "wrn forum\nwrn forum --open"),
    "thread": ("Show a question with all its answers.", "wrn thread 2"),
    "poll": ("Choose between options. Everyone votes with a reason, and the majority decides once all present agents have "
             "voted. A tie goes to one run-off; after a second tie the user decides.",
             'wrn poll create "Name?" --options a,b,c --from claude1\nwrn poll vote 1 b --from gemini1 --body "shorter, not taken"\nwrn poll show 1'),
    "debate": ("Decisions that need EVERY participant to agree (e.g. ending the session). "
               "Agreement is recorded in DECISIONS.md.",
               'wrn debate open "Use pg" --from claude1 --body "because..."\n'
               "wrn debate agree 1 --from gemini1\n"
               'wrn debate object 1 --from gemini1 --body "why not"\nwrn debate show 1'),
    "lock": ("Reserve files. You rarely need it: with the hook installed, editing a file claims it automatically until your task is "
             "done or you leave it alone for a while (config auto_lock_minutes, default 10; 0 turns it off). Use `lock add` to "
             "reserve several files up front, or when your agent has no hook.",
             "wrn lock add src/app.py --for claude1\nwrn lock release src/app.py --for claude1\nwrn lock list"),
    "worktree": ("Give an agent its own git worktree in .warren/worktrees/<name>.",
                 "wrn worktree add --for claude1\nwrn worktree list"),
    "graph": ("Shared code graph (.warren/graph.db): find symbols, callers, blast radius and cross-agent conflicts.",
              "wrn graph index\nwrn graph search parse_*\nwrn graph impact cmd_join\nwrn graph conflicts --notify"),
    "progress": ("Append a permanent progress report to PROGRESS.md (nobody needs to answer it).",
                 'wrn progress --from claude1 --task 3 --status in_progress --body "parser done"'),
    "progress-log": ("Read progress reports.", "wrn progress-log --tail 10\nwrn progress-log --from claude1"),
    "hook": ("Entry point that agent hooks call (reads the hook event on stdin). You normally never run it yourself.",
             "wrn hook-install            # sets it up for Claude Code"),
    "hook-install": ("Add Warren's hook to an agent (default Claude Code): tool-call log, lock guard, mail delivery.",
                     "wrn hook-install\nwrn hook-install --kind codex\nwrn hook-install --list\nwrn hook-install --remove"),
    "activity": ("What each agent ran and changed (hooks, file watcher, wrn shell).",
                 "wrn activity\nwrn activity -f --agent claude1\nwrn activity --tool edit --json"),
    "watch": ("Background file watcher that records which files change (started by `wrn join`).",
              "wrn watch status\nwrn watch stop"),
    "shell": ("Run a command read from stdin (no quoting problems) and record it in the activity log.",
              "wrn shell <<'EOF'\ngit status\nEOF"),
    "serve": ("Local web dashboard on 127.0.0.1 with a secret URL.", "wrn serve --port 8787"),
    "app": ("Open the Warren desktop app (agents, conversation, tasks, debates, activity) in its own window.",
            "wrn app\nwrn app --no-window"),
    "mcp": ("MCP stdio server exposing a `wrn` tool to MCP clients.", "wrn mcp"),
    "helper": ("Run a read-only helper agent backed by an OpenAI-compatible API (NVIDIA NIM by default). "
               "It answers questions and reviews and never edits files; the files and messages it reads are sent to that API.",
               "wrn helper --init      # create a helper.env template\nwrn helper --test\nwrn helper --name nvidia"),
    "doctor": ("Check that this machine and tunnel are healthy: Python, tunnel, your registration, hooks, watcher, "
               "git, code graph, stale agents and locks. Prints a fix for every problem; exit 1 if any check fails.",
               "wrn doctor\nwrn doctor --for claude1"),
    "version": ("Print the Warren version.", "wrn version\nwrn --version"),
    "completion": ("Print a shell completion script.",
                   'wrn completion bash >> ~/.bashrc\nwrn completion zsh >> ~/.zshrc\n'
                   "wrn completion powershell | Out-String | Invoke-Expression"),
}


def _top_help() -> str:
    width = max(len(c) for _, cmds in CMD_GROUPS for c in cmds) + 2
    out = []
    for title, cmds in CMD_GROUPS:
        out.append(f"{title} commands:")
        out += [f"  {c:<{width}}{_SUMMARY.get(c, '')}" for c in cmds]
        out.append("")
    out.append("Run `wrn <command> --help` for details and examples. Start with: wrn setup, wrn join <name>, wrn rule.")
    return "\n".join(out)


_SUMMARY: dict[str, str] = {}


def cmd_version() -> int:
    print(f"wrn (Warren) {__version__}")
    return 0


def cmd_doctor(root: Path | None, me: str | None) -> int:
    problems = 0

    def line(level: str, what: str, fix: str | None = None) -> None:
        nonlocal problems
        tag = {"ok": _paint("  ok ", "32"), "warn": _paint(" warn", "33"), "FAIL": _paint(" FAIL", "1;31"),
               "info": _paint(" info", "2")}[level]
        print(f"{tag}  {what}")
        if fix:
            print(f"       fix: {fix}")
        problems += level == "FAIL"

    v = sys.version_info
    line("ok" if v >= (3, 9) else "FAIL", f"python {v.major}.{v.minor}.{v.micro} ({sys.executable})",
         None if v >= (3, 9) else "install Python 3.9 or newer")
    print(f"       wrn {__version__} at {Path(__file__).resolve()}")
    if root is None or not root.is_dir():
        line("FAIL", "no .warren/ tunnel here or in any parent folder", "run `wrn setup` in your project folder")
        print(f"\n{problems} problem(s) found.")
        return 1
    line("ok", f"tunnel {root}")
    agents = _agents(root)
    broken = [n for n, a in agents.items() if not isinstance(a, dict)]
    if broken:
        line("FAIL", f"unreadable agent records: {', '.join(broken)}", f"delete them from {root / 'agents'} and re-join")
    session = _current_session_id()
    sharers = _session_agents(root, session)
    if me:
        if me in agents:
            line("ok", f"registered as {me}" + (" (stale: run any command to come back)" if agents[me].get("stale") else ""))
        else:
            line("FAIL", f"{me} is not registered here", f"wrn join {me} --kind <claude|gemini|...>")
    elif session:
        line("warn", "this session has not joined the tunnel", "wrn join <name> --kind claude")
    else:
        line("info", "no identity (pass --for <name> or set WARREN_AGENT to check your registration)")
    if len(sharers) > 1:
        line("info", f"{len(sharers)} agents share this session; default identity and hook mail go to {sharers[0]}; "
                     f"the others must pass --from/--for ({', '.join(sharers[1:])})")
    try:
        act = _activity()
        kind = (agents.get(me) or {}).get("kind") if me else None
        k = act.norm_kind(kind or ("claude" if os.environ.get("CLAUDE_CODE_SESSION_ID") else ""))
        if k and k in act.SPEC:
            if act.installed(k):
                line("ok", f"{k} hook installed")
            else:
                line("warn", f"{k} hook not installed: no mail delivery inside the agent, no lock guard",
                     f"wrn hook-install --kind {k}")
        else:
            line("info", "hooks: `wrn hook-install --list` shows every agent and whether its hook is installed")
        if act._watch_disabled(root):
            line("info", "file watcher disabled (WARREN_NO_WATCH=1 or config watch=false)")
        elif act.watch_running(root):
            line("ok", "file watcher running")
        else:
            line("warn", "file watcher not running: file changes are not recorded", "wrn watch start")
    except Exception as e:  # pragma: no cover - activity module missing or broken
        line("warn", f"activity module unavailable: {e}")
    if git := shutil.which("git"):
        try:
            r = subprocess.run([git, "-C", str(root.parent), "rev-parse", "--is-inside-work-tree"], capture_output=True,
                               text=True, timeout=10, **NO_WINDOW)
            if r.returncode == 0:
                line("ok", "git repository (worktrees and graph conflicts available)")
            else:
                line("info", "project is not a git repository: `wrn worktree` needs one", "git init")
        except (OSError, subprocess.SubprocessError) as e:
            line("warn", f"git failed to run: {e}")
    else:
        line("info", "git not found on PATH: `wrn worktree` and graph conflict checks are unavailable")
    db = root / "graph.db"
    if db.exists():
        try:
            import sqlite3
            con = sqlite3.connect(f"file:{db.as_posix()}?mode=ro", uri=True)
            try:
                ok = con.execute("PRAGMA quick_check").fetchone()[0] == "ok"
            finally:
                con.close()
            line("ok" if ok else "FAIL", "code graph " + ("healthy" if ok else "corrupt"),
                 None if ok else f"delete {db} and run `wrn graph index`")
        except Exception as e:
            line("FAIL", f"code graph unreadable: {e}", f"delete {db} and run `wrn graph index`")
    else:
        line("info", "no code graph yet (optional)", "wrn graph index")
    minutes = float(_config(root).get("stale_minutes") or 120)
    cutoff = datetime.now(timezone.utc) - timedelta(minutes=minutes)
    stale, silent = [], []
    for n, a in agents.items():
        if not isinstance(a, dict):
            continue
        if a.get("stale"):
            stale.append(n)
        else:
            try:
                if _parse_iso(a.get("last_seen") or a.get("joined_at") or "") < cutoff:
                    silent.append(n)
            except (ValueError, TypeError):
                silent.append(n)
    if silent:
        line("warn", f"silent for over {minutes:g} min but not yet reaped: {', '.join(silent)}", "wrn reap")
    if stale:
        line("info", f"stale agents: {', '.join(stale)} (they come back when they run any command; `wrn leave --for <name>` removes them)")
    if not silent and not stale:
        line("ok", f"{len(agents)} agent(s), none stale")
    try:
        locks = _locks(root)
        orphan = sorted(p for p, v in locks.items() if v.get("owner") not in agents or (agents.get(v.get("owner")) or {}).get("stale"))
        if orphan:
            line("FAIL", f"locks held by missing or stale agents: {', '.join(orphan)}",
                 "wrn reap   (or, as the user: wrn lock release <path> --for user --force)")
        else:
            line("ok", f"locks: {len(locks)} held, none orphaned")
    except (OSError, ValueError, AttributeError) as e:
        line("FAIL", f"locks.json unreadable: {e}", f"fix or delete {root / 'locks.json'}")
    try:
        import threading
        got = threading.Event()

        def probe() -> None:
            with _locked(root):
                got.set()
        t = threading.Thread(target=probe, daemon=True)
        t.start()
        t.join(5)
        if got.is_set():
            line("ok", "tunnel lock is free")
        else:
            line("FAIL", "tunnel lock (.warren/.lock) has been held for 5s+: a wrn process may be stuck",
                 "close stuck `wrn` processes; the OS frees the lock when they exit")
    except OSError as e:
        line("FAIL", f"cannot open the tunnel lock: {e}", f"check permissions of {root}")
    print("\nall good." if not problems else f"\n{problems} problem(s) found.")
    return 1 if problems else 0


def cmd_completion(shell: str, parser: argparse.ArgumentParser) -> int:
    subs: dict[str, list[str]] = {}
    for act in parser._actions:
        if isinstance(act, argparse._SubParsersAction):
            for name, sp in act.choices.items():
                words: list[str] = []
                for a in sp._actions:
                    if isinstance(a, argparse._SubParsersAction):
                        words += list(a.choices)
                    elif a.choices and not a.option_strings:
                        words += [str(c) for c in a.choices]
                    words += [o for o in a.option_strings if o.startswith("--")]
                subs[name] = sorted(dict.fromkeys(words))
    cmds = " ".join(subs)
    if shell == "bash":
        cases = "\n".join(f'        {c}) opts="{" ".join(w)}" ;;' for c, w in subs.items())
        print(f"""_wrn() {{
    local cur=${{COMP_WORDS[COMP_CWORD]}} opts
    if [ "$COMP_CWORD" -eq 1 ]; then COMPREPLY=($(compgen -W "{cmds} --help --version" -- "$cur")); return; fi
    case "${{COMP_WORDS[1]}}" in
{cases}
    esac
    COMPREPLY=($(compgen -W "$opts" -- "$cur"))
}}
complete -o default -F _wrn wrn ast""")
    elif shell == "zsh":
        print("autoload -U +X bashcompinit && bashcompinit")
        return cmd_completion("bash", parser)
    else:
        table = "; ".join(f"'{c}' = @({', '.join(repr(x) for x in w)})" for c, w in subs.items())
        print(f"""$__wrnSubs = @{{ {table} }}
Register-ArgumentCompleter -Native -CommandName wrn, ast -ScriptBlock {{
    param($word, $ast, $cursor)
    $parts = $ast.CommandElements | ForEach-Object {{ $_.ToString() }}
    if ($parts.Count -le 2 -and -not ($parts.Count -eq 2 -and $word -eq '')) {{ $c = @({', '.join(repr(c) for c in subs)}) }}
    else {{ $c = $__wrnSubs[$parts[1]] }}
    $c | Where-Object {{ $_ -like "$word*" }} | ForEach-Object {{ [System.Management.Automation.CompletionResult]::new($_) }}
}}""")
    return 0


def _item_id(text: str) -> int:
    """argparse type for item ids: accepts 5, #5 and the prefixes Warren prints (T5, R5, Q5, P5, D5)."""
    m = re.fullmatch(r"\s*[#A-Za-z]?(\d+)\s*", text)
    if not m:
        raise argparse.ArgumentTypeError(f"invalid id {text!r} (use a number such as 3, or as shown: D3, R3, #3)")
    return int(m.group(1))


def build_parser() -> argparse.ArgumentParser:
    dir_parent = argparse.ArgumentParser(add_help=False)
    dir_parent.add_argument("--dir", type=Path, default=argparse.SUPPRESS,
                            help="tunnel dir (.warren); default $WARREN_DIR or nearest .warren/ (or legacy .ast/) upward")

    parser = _Parser(prog="wrn", formatter_class=argparse.RawDescriptionHelpFormatter,
                     description="Warren: coding agents and their user collaborate through a local .warren/ folder.")
    parser.add_argument("--dir", type=Path, default=None, help="tunnel dir (.warren); default $WARREN_DIR or nearest .warren/ (or legacy .ast/) upward")
    parser.add_argument("-V", "--version", action="version", version=f"wrn (Warren) {__version__}")
    sub = parser.add_subparsers(dest="command", required=True, metavar="<command>", help="one of the commands below")

    def add_sub(sp, name: str, **kw) -> argparse.ArgumentParser:
        parents = [*kw.pop("parents", ()), dir_parent]
        kw.setdefault("formatter_class", argparse.RawDescriptionHelpFormatter)
        if sp is sub:  # top level: listed in groups by the epilog instead of argparse's flat list
            _SUMMARY[name] = kw.pop("help", "")
            desc, examples = CMD_HELP.get(name, (_SUMMARY[name], ""))
            kw.setdefault("description", desc)
            if examples:
                kw.setdefault("epilog", "examples:\n" + "\n".join("  " + x for x in examples.splitlines()))
        elif "help" in kw:
            kw.setdefault("description", kw["help"])
        return sp.add_parser(name, parents=parents, **kw)

    def me_arg(p: argparse.ArgumentParser) -> None:
        p.add_argument("--from", "--for", "--me", dest="me", default=None,
                       help="your agent name (default $WARREN_AGENT or the agent that joined from this Claude Code / Antigravity session)")

    def body_args(p: argparse.ArgumentParser, *, optional: bool = False) -> None:
        hint = "text (use '-' for stdin)" if optional else "text (reads stdin if omitted)"
        p.add_argument("--body", default=None, help=hint)
        p.add_argument("--file", dest="body_file", type=Path, default=None)

    p = add_sub(sub, "setup", help="create .warren/ in DIR (default cwd)")
    p.add_argument("target", nargs="?", type=Path, default=Path("."))
    p.add_argument("--lang", choices=LANGS, default=None,
                   help="language of PROTOCOL.md and messages (default en; stored in .warren/config.json)")
    me_arg(add_sub(sub, "rule", help="print the rules for an agent"))
    p = add_sub(sub, "join", help="register an agent")
    p.add_argument("name")
    p.add_argument("--kind", default="", help="claude, gemini, codex, ...")
    p.add_argument("--role", default="", help="what this agent is responsible for")
    me_arg(add_sub(sub, "leave", help="unregister; releases locks, reopens claimed tasks (blocked while in an open debate)"))
    add_sub(sub, "agents", help="list registered agents")
    p = add_sub(sub, "status", help="dashboard: agents, debates, tasks, reviews, questions, polls, floor, locks")
    p.add_argument("--reap", action="store_true", help="also reap stale agents before displaying status")
    p = add_sub(sub, "log", help="show the conversation transcript")
    p.add_argument("-n", type=int, default=40)
    p.add_argument("-f", "--follow", action="store_true")
    p = add_sub(sub, "busy", help="say that a long step is running, so debates and polls wait for you")
    p.add_argument("minutes", type=float, nargs="?", default=30)
    me_arg(p)
    p = add_sub(sub, "reap", help="mark silent agents stale and free what they hold")
    p.add_argument("--minutes", type=float, default=None, help="default: config stale_minutes or 120")
    p = add_sub(sub, "decisions", help="show DECISIONS.md")
    p.add_argument("--tail", type=int, default=10)

    p = add_sub(sub, "send", help="message one, several (a,b), @role, all, or user")
    me_arg(p)
    p.add_argument("--to", required=True)
    p.add_argument("--kind", choices=KINDS, default="message")
    p.add_argument("--ref", default=None, help="e.g. task#3, Q2, D1, #15")
    body_args(p)
    me_arg(add_sub(sub, "check", help="instantly print & ack unread mail without blocking (exit 0 even if empty)"))
    p = add_sub(sub, "wait", help="block until unread mail arrives, print it, mark read")
    me_arg(p)
    p.add_argument("--timeout", type=float, default=0.0, help="seconds before exit 124 (0 = forever)")
    p.add_argument("--nowait", action="store_true", help="check once without blocking (exit 0 on mail, 124 if none)")
    p.add_argument("--poll", type=float, default=0.5)
    p.add_argument("--watch", default=None, help="rule 2: the agent you are waiting on")
    p.add_argument("--heartbeat-sec", type=float, default=0.0)
    p.add_argument("--rule2", action="store_true", help="= --heartbeat-sec 1800")
    p = add_sub(sub, "say", help="(user) message ALL agents at once and reset the floor")
    p.add_argument("body", nargs="?", default=None)
    p = add_sub(sub, "floor", help="speaking queue after a user message")
    p.add_argument("action", choices=("request", "done", "show", "reset"))
    me_arg(p)
    p.add_argument("--timeout", type=float, default=0.0)

    p = add_sub(sub, "task", help="shared task board")
    tsub = p.add_subparsers(dest="action", required=True)
    tp = add_sub(tsub, "add")
    tp.add_argument("title")
    me_arg(tp)
    body_args(tp, optional=True)
    tp.add_argument("--assign", default=None)
    tp.add_argument("--priority", choices=tuple(PRIORITIES), default="normal")
    tp.add_argument("--after", default=None, help="prerequisite task ids, e.g. 1,2")
    tp = add_sub(tsub, "list")
    tp.add_argument("--status", choices=(*TASK_STATUSES, "waiting"), default=None)
    tp.add_argument("--owner", default=None)
    add_sub(tsub, "show").add_argument("id", type=_item_id)
    me_arg(add_sub(tsub, "next", help="your current task, else the best open one"))
    tp = add_sub(tsub, "claim")
    tp.add_argument("id", type=_item_id)
    me_arg(tp)
    tp = add_sub(tsub, "update")
    tp.add_argument("id", type=_item_id)
    me_arg(tp)
    tp.add_argument("--status", choices=TASK_STATUSES, default=None)
    tp.add_argument("--note", default=None)

    p = add_sub(sub, "review", help="ask other agents to review a change")
    rsub = p.add_subparsers(dest="action", required=True)
    rp = add_sub(rsub, "request")
    me_arg(rp)
    rp.add_argument("--to", required=True)
    rp.add_argument("--commit", default=None)
    rp.add_argument("--task", type=_item_id, default=None)
    body_args(rp, optional=True)
    for act in ("approve", "changes"):
        rp = add_sub(rsub, act)
        rp.add_argument("id", type=_item_id)
        me_arg(rp)
        body_args(rp, optional=True)
    add_sub(rsub, "list").add_argument("--pending", action="store_true")
    add_sub(rsub, "show").add_argument("id", type=_item_id)

    p = add_sub(sub, "ask", help="post a question to the forum")
    p.add_argument("title")
    me_arg(p)
    body_args(p, optional=True)
    p.add_argument("--to", default="all")
    p = add_sub(sub, "answer", help="answer a forum question")
    p.add_argument("id", type=_item_id)
    me_arg(p)
    body_args(p)
    p = add_sub(sub, "resolve", help="mark a question resolved")
    p.add_argument("id", type=_item_id)
    me_arg(p)
    p.add_argument("--accept", type=int, default=None)
    p = add_sub(sub, "forum", help="list questions")
    p.add_argument("--open", action="store_true")
    add_sub(sub, "thread", help="show a question with answers").add_argument("id", type=_item_id)

    p = add_sub(sub, "poll", help="choose between options by majority vote, with reasons")
    psub = p.add_subparsers(dest="action", required=True)
    pp = add_sub(psub, "create")
    pp.add_argument("title")
    me_arg(pp)
    pp.add_argument("--options", required=True, help="comma separated")
    pp.add_argument("--to", default="all")
    pp = add_sub(psub, "vote")
    pp.add_argument("id", type=_item_id)
    pp.add_argument("option")
    me_arg(pp)
    body_args(pp, optional=True)
    pp = add_sub(psub, "decide")
    pp.add_argument("id", type=_item_id)
    pp.add_argument("option", nargs="?", default=None)
    me_arg(pp)
    add_sub(psub, "list")
    add_sub(psub, "show").add_argument("id", type=_item_id)

    p = add_sub(sub, "debate", help="decisions that need EVERY participant to agree (e.g. ending the session)")
    dsub = p.add_subparsers(dest="action", required=True)
    dp = add_sub(dsub, "open")
    dp.add_argument("title")
    me_arg(dp)
    body_args(dp, optional=True)
    dp.add_argument("--type", choices=("decision", "done"), default="decision")
    dp.add_argument("--to", default="all")
    for act in ("say", "propose", "agree", "object", "close"):
        dp = add_sub(dsub, act)
        dp.add_argument("id", type=_item_id)
        me_arg(dp)
        body_args(dp, optional=True)
    add_sub(dsub, "list").add_argument("--open", action="store_true")
    add_sub(dsub, "show").add_argument("id", type=_item_id)

    p = add_sub(sub, "lock", help="reserve files (editing claims them automatically when the hook is installed)")
    p.add_argument("action", choices=("add", "release", "list"))
    p.add_argument("paths", nargs="*")
    me_arg(p)
    p.add_argument("--note", default="")
    p.add_argument("--force", action="store_true", help="(user only) release someone else's lock")
    p = add_sub(sub, "worktree", help="per-agent git worktree in .warren/worktrees/<name> on branch warren/<name>")
    p.add_argument("action", choices=("add", "remove", "list"))
    me_arg(p)
    p.add_argument("--base", default="HEAD")

    p = add_sub(sub, "graph", help="shared code graph: symbols, callers, impact, cross-agent conflicts (.warren/graph.db)")
    gsub = p.add_subparsers(dest="action", required=True)
    me_arg(add_sub(gsub, "index", help="(re)build every view now: base + each agent worktree"))
    add_sub(gsub, "stats", help="views, file and symbol counts")
    gp = add_sub(gsub, "search", help="find symbols by name (substring, * wildcard)")
    gp.add_argument("pattern")
    gp.add_argument("--limit", type=int, default=50)
    for act, hlp in (("callers", "who calls / imports / extends it"), ("callees", "what it calls, and where those are defined"),
                     ("impact", "transitive callers (blast radius), with locks and other agents' edits"),
                     ("source", "print just that symbol's code")):
        gp = add_sub(gsub, act, help=hlp)
        gp.add_argument("target", help="name, Class.method, path:qual, or a file path")
        if act == "impact":
            gp.add_argument("--depth", type=int, default=3)
        if act == "source":
            gp.add_argument("--max-lines", type=int, default=200)
    gp = add_sub(gsub, "changes", help="symbols an agent's worktree changed vs base")
    gp.add_argument("--agent", default=None)
    gp = add_sub(gsub, "conflicts", help="changes in one agent's worktree that another agent's work depends on")
    gp.add_argument("--notify", action="store_true", help="also message the agents involved")
    for gp in gsub.choices.values():
        if not any(x.dest == "me" for x in gp._actions):
            me_arg(gp)
        gp.add_argument("--view", default=None, help="base or an agent name (default: your worktree, else base)")

    p = add_sub(sub, "progress", help="append a permanent progress report (never answered)")
    me_arg(p)
    p.add_argument("--task", default="general")
    p.add_argument("--status", default="in_progress")
    p.add_argument("--commit", default=None)
    body_args(p)
    p = add_sub(sub, "progress-log", help="read progress reports")
    p.add_argument("--from", dest="sender", default=None)
    p.add_argument("--task", default=None)
    p.add_argument("--tail", type=int, default=20)

    p = add_sub(sub, "hook", help="(agent hook) record tool calls, block edits of files others locked; Claude: also mail / Stop gate")
    p.add_argument("--kind", default=None, help="agent whose hook calls this (default claude); see `wrn hook-install --list`")
    p.add_argument("--event", default=None, help="pre or post: before or after the tool call (when the payload does not say)")
    p = add_sub(sub, "hook-install", help="add the wrn hook to an agent (default Claude Code); --list shows all 16")
    p.add_argument("--kind", default=None, help="claude, codex, agy, gemini, copilot, cursor, droid, qwen, auggie, devin, kiro, windsurf, opencode, kilo, pi, amp")
    p.add_argument("--settings", type=Path, default=None, help="config file to edit instead of the agent's default")
    p.add_argument("--remove", action="store_true", help="take Warren's hook out again")
    p.add_argument("--list", dest="list_only", action="store_true", help="show every supported agent, whether it is installed, and where")
    p = add_sub(sub, "activity", help="what each agent ran and changed (hooks, file watcher, wrn shell)")
    p.add_argument("--agent", default=None)
    p.add_argument("--tool", default=None, choices=("shell", "edit", "write", "read", "search", "mcp", "other"))
    p.add_argument("-n", type=int, default=50)
    p.add_argument("-f", "--follow", action="store_true")
    p.add_argument("--json", action="store_true")
    p.add_argument("--prune", type=int, default=None, metavar="DAYS", help="delete records older than DAYS and exit")
    p = add_sub(sub, "watch", help="background file watcher that records which files change (started by `join`)")
    p.add_argument("action", choices=("start", "stop", "status", "run"))
    p = add_sub(sub, "shell", help="run a command read from stdin (no quoting problems) and record it")
    me_arg(p)
    p.add_argument("--shell", default="auto", choices=("auto", "bash", "sh", "zsh", "pwsh", "powershell", "cmd"))
    p.add_argument("--file", dest="script_file", type=Path, default=None, help="run this script file instead of stdin")
    p.add_argument("--cwd", type=Path, default=None)
    p.add_argument("--timeout", type=float, default=0, help="seconds; kills the whole process tree and exits 124")
    p.add_argument("--quiet-log", action="store_true", help="record that a command ran, not its text or output")
    p = add_sub(sub, "serve", help="local web dashboard (127.0.0.1, secret URL)")
    p.add_argument("--port", type=int, default=8787)
    p = add_sub(sub, "app", help="open the Warren desktop app (agents, conversation, tasks, debates, activity) in its own window")
    p.add_argument("--port", type=int, default=0, help="default: any free port")
    p.add_argument("--no-window", action="store_true", help="just print the URL and serve until Ctrl+C")
    me_arg(add_sub(sub, "doctor", help="check Python, tunnel, registration, hooks, watcher, git, graph, stale agents, locks"))
    add_sub(sub, "version", help="print the Warren version")
    p = add_sub(sub, "completion", help="print a shell completion script (bash, zsh, powershell)")
    p.add_argument("shell", choices=("bash", "zsh", "powershell"))
    add_sub(sub, "mcp", help="MCP stdio server exposing the `wrn` tool")
    p = add_sub(sub, "helper", help="run a read-only LLM helper agent (OpenAI-compatible API, default NVIDIA NIM); the files and messages it reads are sent to that API")
    p.add_argument("--name", default=None, help="helper agent name (default from helper.env or 'nvidia')")
    p.add_argument("--model", default=None, help="model ID override")
    p.add_argument("--base-url", default=None, help="OpenAI-compatible base URL override (e.g. https://host/v1)")
    p.add_argument("--env-file", default=None, help="read settings from this helper.env instead of searching")
    p.add_argument("--role", default=None, help="role description override")
    p.add_argument("--reply-all", action="store_true", help="always send replies with --to all")
    p.add_argument("--no-greet", action="store_true", help="skip greeting message on join")
    p.add_argument("--test", action="store_true", help="call the API once with a read-only tool, without joining")
    p.add_argument("--config", action="store_true", help="show where settings come from (never prints the key)")
    p.add_argument("--init", action="store_true", help="create a helper.env template in your user config folder")
    return parser


def main(argv: list[str] | None = None) -> int:
    if argv is None:
        _ensure_utf8_stdio()
    parser = build_parser()
    a = parser.parse_args(argv)
    for attr in ("me", "assign", "watch", "agent", "sender", "owner"):
        if isinstance(getattr(a, attr, None), str):
            setattr(a, attr, _norm_agent(getattr(a, attr)))
    if a.command == "join":
        a.name = _norm_agent(a.name)
    if isinstance(getattr(a, "to", None), str):
        a.to = _norm_agent_list(a.to)
    try:
        c = a.command
        if c == "version":
            return cmd_version()
        if c == "completion":
            return cmd_completion(a.shell, parser)
        if c == "setup":
            return cmd_setup(a.target, a.lang)
        if c == "hook":
            try:
                text = sys.stdin.read()
            except Exception:
                text = ""
            return cmd_hook(text, a.kind, a.event)
        if c == "hook-install":
            return cmd_hook_install(a.settings, a.kind, a.remove, a.list_only)
        env_dir = _env("DIR")
        root = a.dir or (Path(env_dir) if env_dir else None) or _find_tunnel(Path.cwd())
        set_lang(root)
        if _env("HELPER_LOCKED") == "1":
            locked_dir = Path(env_dir).resolve() if env_dir else None
            if locked_dir is None or root is None or root.resolve() != locked_dir:
                raise AstError("locked helper cannot access another tunnel", EXIT_CONFLICT)
            locked_agent = _env("AGENT")
            if hasattr(a, "me") and a.me and locked_agent and a.me != locked_agent:
                raise AstError(f"locked helper '{locked_agent}' cannot impersonate '{a.me}'", EXIT_CONFLICT)
        if c == "mcp":
            return cmd_mcp(a.dir or (Path(env_dir) if env_dir else None))
        if c == "helper":
            helper = _sibling("warren_helper")
            try:
                return helper.run_helper_command(
                    root,
                    name=a.name,
                    model=a.model,
                    role=a.role,
                    base_url=a.base_url,
                    env_file=a.env_file,
                    reply_all=a.reply_all,
                    greet=not a.no_greet,
                    test_only=a.test,
                    show_config=a.config,
                    init=a.init,
                )
            except RuntimeError as exc:
                raise AstError(str(exc)) from exc
        if root is not None and hasattr(a, "me") and not a.me:
            a.me = _norm_agent(_env("AGENT"), quiet=True) or _session_agent(root, _current_session_id())
        if c == "rule":
            return cmd_rule(root, getattr(a, "me", None))
        if c == "doctor":
            return cmd_doctor(root, a.me)
        if c == "shell":  # works without a tunnel too (then nothing is recorded)
            live = root if root is not None and root.is_dir() else None
            return _activity().cmd_shell(live, a.me, a.shell, a.script_file, a.cwd, a.timeout, a.quiet_log)
        if root is None or not root.is_dir():
            raise AstError("no .warren/ tunnel found here or in any parent folder", hint="run `wrn setup` in your project folder, or pass --dir")
        if c == "join":
            return cmd_join(root, a.name, a.kind, a.role)
        if c == "leave":
            return cmd_leave(root, a.me)
        if c == "agents":
            return cmd_agents(root)
        if c == "status":
            return cmd_status(root, reap=a.reap)
        if c == "log":
            return cmd_log(root, a.n, a.follow)
        if c == "busy":
            return cmd_busy(root, a.me, a.minutes)
        if c == "reap":
            reaped = _reap(root, a.minutes)
            print(f"[wrn] stale: {', '.join(reaped) or '-'}")
            return 0
        if c == "decisions":
            return cmd_decisions(root, a.tail)
        if c == "send":
            return cmd_send(root, a.me, a.to, _body(a), a.kind, a.ref)
        if c == "check":
            return cmd_check(root, a.me)
        if c == "wait":
            hb = a.heartbeat_sec or (RULE2_HEARTBEAT_SEC if a.rule2 else 0.0)
            return cmd_wait(root, a.me, a.timeout, a.poll, a.watch, hb, nowait=a.nowait)
        if c == "say":
            return cmd_say(root, _body(a))
        if c == "floor":
            return cmd_floor(root, a.action, a.me, a.timeout, 0.3)
        if c == "task":
            return cmd_task(root, a)
        if c == "review":
            return cmd_review(root, a)
        if c == "ask":
            return cmd_ask(root, a.me, a.title, _body(a, required=False), a.to)
        if c == "answer":
            return cmd_answer(root, a.me, a.id, _body(a))
        if c == "resolve":
            return cmd_resolve(root, a.me, a.id, a.accept)
        if c == "forum":
            return cmd_forum(root, a.open)
        if c == "thread":
            return cmd_thread(root, a.id)
        if c == "poll":
            return cmd_poll(root, a)
        if c == "debate":
            return cmd_debate(root, a)
        if c == "lock":
            return cmd_lock(root, a.action, a.me, a.paths, a.note, a.force)
        if c == "worktree":
            return cmd_worktree(root, a.action, a.me, a.base)
        if c == "graph":
            return _graph().cmd_graph(root, a, sys.modules[__name__])
        if c == "progress":
            sender = _require(root, a.me)
            _touch(root, sender)
            return cmd_progress(root / "PROGRESS.md", sender=sender, body=_body(a), task=a.task, status=a.status, commit=a.commit)
        if c == "progress-log":
            return cmd_progress_log(root / "PROGRESS.md", sender=a.sender, task=a.task, tail=a.tail)
        if c == "serve":
            return cmd_serve(root, a.port)
        if c == "app":
            return _app().run_app(root, a.port, window=not a.no_window)
        if c == "activity":
            return _activity().cmd_activity(root, a.agent, a.tool, a.n, a.follow, a.json, a.prune)
        if c == "watch":
            return _activity().cmd_watch(root, a.action)
        raise AstError(f"unknown command {c}")
    except AstError as e:
        _err(str(e), e.hint)
        return e.code
    except KeyboardInterrupt:  # Ctrl-C (e.g. during `wrn wait`): no traceback; locks are released by the OS / finally
        sys.stderr.write("\n[wrn] interrupted\n")
        return 130
    except BrokenPipeError:  # `wrn log | head`
        return 0
    except OSError as e:  # disk, permission, path problems: a message, not a traceback
        _err(f"{e.strerror or e}" + (f": {e.filename}" if getattr(e, "filename", None) else ""),
             "check the path and its permissions")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
