"""Warren desktop app: one window showing every agent, the conversation, tasks, debates, activity and file locks.

`wrn app` starts the local server (the same one as `wrn serve`, 127.0.0.1 + secret token) and opens it in a
chromeless browser window (Edge / Chrome / Chromium `--app` mode, own profile so closing the window ends the app).
Without such a browser it opens the default browser and serves until Ctrl+C.
Everything here is read-only except what the human user does: speak to all, message chosen agents, mark the inbox read.
stdlib only; warren.py binds itself as W before use.
"""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import threading
import webbrowser
from pathlib import Path

W = None  # the warren module
NO_WINDOW: dict = {"creationflags": 0x08000000} if os.name == "nt" else {}  # CREATE_NO_WINDOW

_HEAD = re.compile(r"^── #(\d+) \[([^\]]+)\] (\S+) → (.*?) · (\S+?)(?: \(re (.*)\))?$")


def messages(root: Path, limit: int = 400) -> list[dict]:
    f = root / "transcript.md"
    try:
        with open(f, "rb") as fh:
            fh.seek(0, os.SEEK_END)
            size = fh.tell()
            fh.seek(max(0, size - 600_000))
            text = fh.read().decode("utf-8", errors="replace")
    except OSError:
        return []
    out: list[dict] = []
    cur: dict | None = None
    for line in text.splitlines():
        m = _HEAD.match(line)
        if m:
            if cur:
                out.append(cur)
            cur = {"id": int(m[1]), "kind": m[2], "from": m[3], "to": [x.strip() for x in m[4].split(",")],
                   "at": m[5], "ref": m[6], "body": []}
        elif cur is not None:
            cur["body"].append(line)
    if cur:
        out.append(cur)
    for m in out:
        m["body"] = "\n".join(m["body"]).strip("\n")
    return out[-limit:]


def state(root: Path) -> dict:
    act = W._activity()
    agents_raw = W._agents(root)
    recs = act.read(root, n=400)
    last: dict[str, dict] = {}
    hooked: set[str] = set()
    for r in recs:
        last[r.get("agent", "")] = r
        if r.get("source") == "hook":
            hooked.add(r.get("agent", ""))
    locks = W._locks(root)
    tasks = W._items(root, "tasks")
    agents = []
    for n, a in agents_raw.items():
        a = a or {}
        k = act.norm_kind(a.get("kind"))
        agents.append({
            "name": n, "kind": a.get("kind", ""), "role": a.get("role", ""), "last_seen": a.get("last_seen"),
            "stale": bool(a.get("stale")), "waiting": W._is_waiting(root, n), "unread": len(W._unread(root, n)),
            "stage": "hook" if n in hooked else "file", "hookable": k in act.SPEC,
            "last": last.get(n), "locks": sorted(p for p, v in locks.items() if n in W._holders(v)),
            "tasks": [t["id"] for t in tasks if t.get("owner") == n and t.get("status") in ("claimed", "blocked", "review")],
        })
    debates = []
    for d in W._items(root, "debates"):
        rev = len(d.get("revisions", []))
        debates.append({**d, "owes": W._owes(d) if d.get("status") == "open" else [], "rev": rev,
                        "current": (d.get("revisions") or [{}])[-1].get("text", "")})
    unknown = sum(1 for r in recs if str(r.get("agent", "")).endswith("?") or r.get("agent") in ("unknown", "_unknown"))
    return {
        "tunnel": str(root), "project": root.parent.name,
        "agents": agents, "messages": messages(root),
        "inbox": [m["id"] for m in W._unread(root, W.USER)],
        "tasks": tasks, "debates": debates,
        "reviews": W._items(root, "reviews"), "questions": W._items(root, "forum"), "polls": W._items(root, "polls"),
        "floor": (W._read_json(root / "floor.json", {"queue": []}) or {}).get("queue", []),
        "locks": locks, "activity": recs, "watch": act.watch_running(root), "unknown": unknown,
    }


def send(root: Path, to: str, body: str) -> str:
    """The human user speaks: empty `to` = everyone (new floor round, like `wrn say`), else chosen agents."""
    if not body.strip():
        raise W.WarrenError("empty message")
    if not to.strip():
        rc, out = W._capture(W.cmd_say, root, body, allow_agent_env=True)
        if rc:
            raise W.WarrenError(out.strip().removeprefix("[wrn] "))
        return out.strip()
    names = W._recipients(root, W.USER, to)
    mid = W.deliver(root, W.USER, names, body, "user")
    return f"[wrn] sent #{mid} user → {', '.join(names)}"


def mark_read(root: Path) -> int:
    return len(W._consume_unread(root, W.USER))


# ── UI language ───────────────────────────────────────────────────────────────

def ui_lang(root: Path | None = None) -> str:
    """"en" or "ko". Uses warren's i18n `lang()` when present, else the same rules: $WARREN_LANG >
    .warren/config.json "lang" > "ko" if the tunnel's PROTOCOL.md has Hangul > "en"."""
    fn = getattr(W, "lang", None)
    if callable(fn):
        try:
            v = fn()
            if v in APP_TEXT:
                return v
        except Exception:
            pass
    v = (os.environ.get("WARREN_LANG") or "").strip().lower()[:2]
    if v in APP_TEXT:
        return v
    if root is not None:
        try:
            v = str((json.loads((root / "config.json").read_text(encoding="utf-8")) or {}).get("lang") or "").lower()[:2]
            if v in APP_TEXT:
                return v
        except (OSError, ValueError, AttributeError):
            pass
        try:
            if re.search(r"[\uac00-\ud7a3]", (root / "PROTOCOL.md").read_text(encoding="utf-8", errors="replace")):
                return "ko"
        except OSError:
            pass
    return "en"


def page(root: Path | None = None, lang: str | None = None) -> str:
    """The app page with its UI text table injected as `const L = {...}`."""
    code = lang if lang in APP_TEXT else ui_lang(root)
    table = {**APP_TEXT["en"], **APP_TEXT[code], "lang": code}
    data = json.dumps(table, ensure_ascii=False).replace("<", "\\u003c")  # can't close the <script>
    return PAGE_TEMPLATE.replace("/*L*/{}", data, 1).replace('lang="en"', f'lang="{code}"', 1)


APP_TEXT: dict[str, dict] = {
    "en": {
        "locale": "en-US",
        "title": "Warren",
        "tab.chat": "Conversation", "tab.tasks": "Tasks", "tab.talk": "Debates & Q&A", "tab.activity": "Activity",
        "tab.files": "Files",
        "agents": "Agents", "you": "You",
        "conn.connecting": "Connecting…", "conn.live": "Live", "conn.offline": "Offline",
        "conn.paused": "Paused (window hidden)",
        "err.offline": "Can't reach the Warren server. Is `wrn serve` / `wrn app` still running? Retrying in {s}s.",
        "err.forbidden": "This link is no longer valid (the server was restarted). Reopen it with `wrn app` or `wrn serve`.",
        "err.retry": "Retry now",
        "inbox": "Inbox", "inbox.title": "Messages agents sent to you (I)", "inbox.back": "← All messages",
        "to": "To", "to.all": "Everyone (new floor round)", "to.hint": "Click to add/remove as recipient",
        "composer.ph": "Message the agents…  Ctrl+Enter to send", "send": "Send",
        "sent.to": "Sent → {to}", "sent.all": "Sent to everyone (new floor round)", "send.fail": "Failed: {e}",
        "st.stale": "Quiet for a long time (stale)", "st.wait": "Waiting for messages", "st.on": "Active",
        "no.record": "No activity yet", "hook.on": "Hooked", "hook.off": "File watch only", "locks": "{n} locked",
        "unread": "Unread messages",
        "no.agents": "No agents yet. In an agent session run `wrn join <name>`.",
        "watch.on": "File watch: on", "watch.off": "File watch: off (starts when an agent joins)",
        "floor": "Floor queue: {q}", "unknown": "Records from unknown agents: {n}",
        "empty.chat": "No messages yet. Say something below — every agent will hear it.",
        "empty.inbox": "Nothing addressed to you.",
        "col.waiting": "Waiting", "col.open": "Open", "col.claimed": "In progress", "col.blocked": "Blocked",
        "col.review": "In review", "col.done": "Done",
        "p.high": "high", "p.normal": "normal", "p.low": "low", "after": "after #{ids}",
        "empty.tasks": "No tasks yet. Agents add them with `wrn task add`.",
        "debates": "Debates", "questions": "Questions", "polls": "Polls", "reviews": "Reviews",
        "no.debates": "No debates", "no.questions": "No questions", "no.polls": "No polls", "no.reviews": "No reviews",
        "d.open": "open", "d.agreed": "agreed", "d.type.done": "end session", "d.rev": "proposal {n}",
        "s.agree": "agrees", "s.object": "objects", "s.pending": "pending", "s.absent": "absent",
        "q.open": "open", "q.resolved": "resolved", "q.decided": "decided for you, please confirm", "q.you": "you: ", "q.answers": "{n} answers",
        "poll.open": "open", "poll.decided": "decided", "poll.moved": "in debate D{id}", "poll.votes": "{n}/{m} voted",
        "f.agent": "All agents", "f.tool": "All tools", "f.src": "All sources", "f.blocked": "Blocked only",
        "th.time": "Time", "th.agent": "Agent", "th.src": "Source", "th.tool": "Tool", "th.detail": "Detail",
        "th.result": "Result", "th.file": "File", "th.owner": "Owner", "th.note": "Note", "th.who": "Who",
        "th.when": "When", "blocked": "blocked", "phase.pre": "pre", "phase.post": "post",
        "more": "Showing the latest {n}.",
        "empty.activity": "No activity yet. File watch starts on `wrn join`; tool hooks via `wrn hook-install --kind <kind>`.",
        "locked": "Locked files", "recent": "Recently changed files", "no.locks": "No locked files",
        "no.recent": "No changes recorded yet",
        "tool.shell": "shell", "tool.edit": "edit", "tool.write": "write", "tool.read": "read", "tool.search": "search",
        "tool.mcp": "MCP", "tool.other": "other",
        "src.hook": "hook", "src.watch": "watch", "src.shell": "shell",
        "k.message": "message", "k.user": "user", "k.task": "task", "k.question": "question", "k.answer": "answer",
        "k.review": "review", "k.poll": "poll", "k.debate": "debate", "k.wait-request": "wait request", "k.done": "done",
        "theme": "Theme: {m} (D)", "theme.auto": "auto", "theme.light": "light", "theme.dark": "dark",
        "help": "Keyboard shortcuts (?)", "help.title": "Keyboard shortcuts", "help.close": "Close",
        "kb.tabs": "Switch tabs", "kb.compose": "Write a message", "kb.send": "Send", "kb.inbox": "Toggle inbox",
        "kb.theme": "Cycle theme", "kb.refresh": "Refresh now", "kb.help": "Show this help", "kb.esc": "Close / leave field",
        "updated": "Updated {t}",
    },
    "ko": {
        "locale": "ko-KR",
        "tab.chat": "대화", "tab.tasks": "작업", "tab.talk": "토론·질문", "tab.activity": "활동", "tab.files": "파일",
        "agents": "에이전트", "you": "나",
        "conn.connecting": "연결 중…", "conn.live": "실시간", "conn.offline": "연결 끊김",
        "conn.paused": "일시 정지 (창 숨김)",
        "err.offline": "Warren 서버에 연결할 수 없습니다. `wrn serve` / `wrn app`이 아직 실행 중인가요? {s}초 뒤 다시 시도합니다.",
        "err.forbidden": "이 링크는 더 이상 유효하지 않습니다(서버가 다시 시작됨). `wrn app` 또는 `wrn serve`로 다시 여세요.",
        "err.retry": "지금 다시 시도",
        "inbox": "받은 메시지", "inbox.title": "에이전트가 사용자에게 보낸 메시지 (I)", "inbox.back": "← 전체 대화",
        "to": "받는 사람", "to.all": "전체 (새 발언 라운드)", "to.hint": "클릭: 받는 사람에 추가/빼기",
        "composer.ph": "에이전트에게 말하기…  Ctrl+Enter로 보내기", "send": "보내기",
        "sent.to": "보냄 → {to}", "sent.all": "모두에게 보냄 (새 발언 라운드)", "send.fail": "실패: {e}",
        "st.stale": "오래 조용함(stale)", "st.wait": "메시지 대기 중", "st.on": "활동 중",
        "no.record": "아직 기록 없음", "hook.on": "훅 연결", "hook.off": "파일 감시만", "locks": "잠금 {n}",
        "unread": "안 읽은 메시지",
        "no.agents": "아직 참여한 에이전트가 없습니다. 에이전트 세션에서 `wrn join <이름>`을 실행하세요.",
        "watch.on": "파일 감시: 켜짐", "watch.off": "파일 감시: 꺼짐 (에이전트가 join하면 켜짐)",
        "floor": "발언 대기: {q}", "unknown": "출처 모를 기록 {n}건",
        "empty.chat": "아직 대화가 없습니다. 아래에 쓰면 모든 에이전트가 듣습니다.",
        "empty.inbox": "사용자에게 온 메시지가 없습니다.",
        "col.waiting": "대기(선행)", "col.open": "열림", "col.claimed": "진행 중", "col.blocked": "막힘",
        "col.review": "리뷰", "col.done": "완료",
        "p.high": "높음", "p.normal": "보통", "p.low": "낮음", "after": "선행 #{ids}",
        "empty.tasks": "작업이 없습니다. 에이전트가 `wrn task add`로 만듭니다.",
        "debates": "토론", "questions": "질문", "polls": "투표", "reviews": "리뷰",
        "no.debates": "토론 없음", "no.questions": "질문 없음", "no.polls": "투표 없음", "no.reviews": "리뷰 없음",
        "d.open": "진행 중", "d.agreed": "합의됨", "d.type.done": "종료 합의", "d.rev": "안 {n}",
        "s.agree": "동의", "s.object": "반대", "s.pending": "대기", "s.absent": "불참",
        "q.open": "열림", "q.resolved": "해결", "q.decided": "먼저 처리함 · 확인해 주세요", "q.you": "사용자: ", "q.answers": "답변 {n}",
        "poll.open": "진행 중", "poll.decided": "확정", "poll.moved": "토론 D{id}에서 진행", "poll.votes": "{n}/{m}명",
        "f.agent": "모든 에이전트", "f.tool": "모든 도구", "f.src": "모든 출처", "f.blocked": "차단만",
        "th.time": "시각", "th.agent": "에이전트", "th.src": "출처", "th.tool": "도구", "th.detail": "내용",
        "th.result": "결과", "th.file": "파일", "th.owner": "주인", "th.note": "메모", "th.who": "누가",
        "th.when": "언제", "blocked": "차단", "phase.pre": "전", "phase.post": "후",
        "more": "최근 {n}건만 표시합니다.",
        "empty.activity": "기록이 없습니다. 파일 감시는 `wrn join` 때 켜지고, 훅은 `wrn hook-install --kind <종류>`로 켭니다.",
        "locked": "잠긴 파일", "recent": "최근 바뀐 파일", "no.locks": "잠긴 파일 없음", "no.recent": "아직 기록 없음",
        "tool.shell": "명령", "tool.edit": "수정", "tool.write": "작성", "tool.read": "읽기", "tool.search": "검색",
        "tool.mcp": "MCP", "tool.other": "기타",
        "src.hook": "훅", "src.watch": "감시", "src.shell": "셸",
        "k.message": "메시지", "k.user": "사용자", "k.task": "작업", "k.question": "질문", "k.answer": "답변",
        "k.review": "리뷰", "k.poll": "투표", "k.debate": "토론", "k.wait-request": "대기 요청", "k.done": "종료",
        "theme": "테마: {m} (D)", "theme.auto": "자동", "theme.light": "밝게", "theme.dark": "어둡게",
        "help": "단축키 (?)", "help.title": "단축키", "help.close": "닫기",
        "kb.tabs": "탭 바꾸기", "kb.compose": "메시지 쓰기", "kb.send": "보내기", "kb.inbox": "받은 메시지 보기/끄기",
        "kb.theme": "테마 바꾸기", "kb.refresh": "지금 새로고침", "kb.help": "이 도움말", "kb.esc": "닫기 / 입력칸 나가기",
        "updated": "{t} 갱신",
    },
}


# ── the window ────────────────────────────────────────────────────────────────

def _browser() -> str | None:
    names = ["msedge", "chrome", "google-chrome", "chromium", "chromium-browser", "brave"]
    for n in names:
        if p := shutil.which(n):
            return p
    if os.name == "nt":
        for base in filter(None, (os.environ.get("ProgramFiles(x86)"), os.environ.get("ProgramFiles"), os.environ.get("LOCALAPPDATA"))):
            for rel in (r"Microsoft\Edge\Application\msedge.exe", r"Google\Chrome\Application\chrome.exe",
                        r"BraveSoftware\Brave-Browser\Application\brave.exe"):
                p = Path(base) / rel
                if p.exists():
                    return str(p)
    elif sys.platform == "darwin":
        for p in ("/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge",
                  "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"):
            if Path(p).exists():
                return p
    return None


def _profile_dir() -> Path:
    """The app window's private browser profile: a per-user cache dir, never the install or project folder."""
    if os.name == "nt":
        base = Path(os.environ.get("LOCALAPPDATA") or Path.home() / "AppData" / "Local")
    elif sys.platform == "darwin":
        base = Path.home() / "Library" / "Caches"
    else:
        base = Path(os.environ.get("XDG_CACHE_HOME") or Path.home() / ".cache")
    p = base / "warren" / "app-profile"
    try:
        p.mkdir(parents=True, exist_ok=True)
    except OSError:  # read-only home etc.: fall back to a temp dir
        import tempfile
        p = Path(tempfile.gettempdir()) / "warren-app-profile"
        p.mkdir(parents=True, exist_ok=True)
    return p


def run_app(root: Path, port: int, window: bool = True) -> int:
    srv, url = W._make_server(root, port)
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    exe = _browser() if window else None
    try:
        if exe:
            profile = _profile_dir()
            print(f"[wrn] Warren app: {root}  (close the window to quit)", flush=True)
            p = subprocess.Popen([exe, f"--app={url}", f"--user-data-dir={profile}", "--no-first-run",
                                  "--no-default-browser-check", "--window-size=1440,920", "--disable-extensions"],
                                 stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, **NO_WINDOW)
            p.wait()
        else:
            print(f"[wrn] Warren app: {url}  (Ctrl+C to stop)", flush=True)
            if window:
                webbrowser.open(url)
            t.join()
    except KeyboardInterrupt:
        pass
    finally:
        srv.shutdown()
    return 0


PAGE_TEMPLATE = r"""<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<meta name="color-scheme" content="light dark"><title>Warren</title>
<link rel="icon" href="data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 32 32'%3E%3Crect width='32' height='32' rx='8' fill='%23356b5a'/%3E%3Cpath d='M7 11l3.5 11L16 13l5.5 9L25 11' fill='none' stroke='%23fff' stroke-width='2.6' stroke-linecap='round' stroke-linejoin='round'/%3E%3C/svg%3E">
<script>try{const m=localStorage.getItem('warren.theme');if(m==='light'||m==='dark')document.documentElement.dataset.theme=m}catch(e){}</script>
<style>
:root{--bg:#f6f5f1;--panel:#fff;--side:#efede7;--fg:#22211f;--mut:#6f6c66;--line:#e2dfd7;--acc:#356b5a;--acc2:#e8f0ec;--onacc:#fff;
--ok:#2f7d4f;--warn:#9a6400;--bad:#b3362c;--info:#2f5fa3;--chip:#e9e6de;--me:#eaf1ee;--shadow:0 1px 2px rgba(0,0,0,.05);--r:10px;
--mono:ui-monospace,"Cascadia Mono",SFMono-Regular,Menlo,Consolas,monospace}
:root[data-theme=dark]{--bg:#161615;--panel:#1e1e1c;--side:#1a1a18;--fg:#ecebe7;--mut:#a29f96;--line:#2f2e2b;--acc:#7cc2a6;--acc2:#20302a;--onacc:#10201a;
--ok:#6cc08a;--warn:#e0ad4d;--bad:#ee7b70;--info:#83aee8;--chip:#262624;--me:#1f2b26;--shadow:none}
@media (prefers-color-scheme:dark){:root:not([data-theme=light]){--bg:#161615;--panel:#1e1e1c;--side:#1a1a18;--fg:#ecebe7;--mut:#a29f96;--line:#2f2e2b;
--acc:#7cc2a6;--acc2:#20302a;--onacc:#10201a;--ok:#6cc08a;--warn:#e0ad4d;--bad:#ee7b70;--info:#83aee8;--chip:#262624;--me:#1f2b26;--shadow:none}}
*{box-sizing:border-box}html,body{height:100%;margin:0}
body{background:var(--bg);color:var(--fg);font:14px/1.5 "Segoe UI Variable","Segoe UI",system-ui,-apple-system,"Apple SD Gothic Neo","Malgun Gothic",sans-serif;
 display:grid;grid-template-columns:288px 1fr;overflow:hidden;-webkit-font-smoothing:antialiased}
button,select,textarea,input{font:inherit;color:inherit}
:focus-visible{outline:2px solid var(--acc);outline-offset:2px}
code{font-family:var(--mono);font-size:.92em;background:var(--chip);padding:0 4px;border-radius:4px}
aside{background:var(--side);border-right:1px solid var(--line);display:flex;flex-direction:column;min-height:0}
.brand{padding:16px 16px 10px;display:flex;align-items:center;gap:10px}
.logo{width:30px;height:30px;border-radius:8px;background:#356b5a;display:grid;place-items:center;flex:none}
.brand b{font-size:15px;display:block}.brand small{color:var(--mut);display:block;max-width:210px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.sec{padding:8px 16px 4px;color:var(--mut);font-size:12px;font-weight:600;display:flex;justify-content:space-between;text-transform:uppercase;letter-spacing:.04em}
#agents{overflow:auto;padding:0 8px 8px;flex:1}
.ag{display:block;width:100%;text-align:left;background:none;border:1px solid transparent;border-radius:var(--r);padding:9px 10px;margin:2px 0;cursor:pointer}
.ag:hover{background:var(--panel)}.ag.sel{background:var(--panel);border-color:var(--acc)}
.ag .top{display:flex;align-items:center;gap:8px}.ag .nm{font-weight:600}.ag .kd{color:var(--mut);font-size:12px}
.ag .role{color:var(--mut);font-size:12px;margin:1px 0 0 16px;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.ag .now{font-size:12px;margin:3px 0 0 16px;font-family:var(--mono);opacity:.85;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.ag .tags{margin:5px 0 0 16px;display:flex;gap:4px;flex-wrap:wrap}
.dot{width:8px;height:8px;border-radius:50%;background:var(--mut);flex:none}.dot.on{background:var(--ok)}.dot.wait{background:var(--info)}.dot.stale{background:var(--bad)}
.badge{margin-left:auto;font-size:11px;padding:0 7px;border-radius:9px;background:var(--acc);color:var(--onacc);font-weight:600}
.tag{font-size:11px;padding:1px 7px;border-radius:9px;background:var(--chip);color:var(--mut);white-space:nowrap}
.tag.ok{color:var(--ok)}.tag.bad{color:var(--bad)}.tag.warn{color:var(--warn)}.tag.info{color:var(--info)}
.foot{border-top:1px solid var(--line);padding:10px 16px;font-size:12px;color:var(--mut);display:grid;gap:4px}
main{display:flex;flex-direction:column;min-width:0;min-height:0}
header{display:flex;align-items:center;gap:4px;padding:10px 16px;border-bottom:1px solid var(--line);background:var(--panel);flex-wrap:wrap}
.tab{border:0;background:none;padding:7px 12px;border-radius:8px;cursor:pointer;color:var(--mut);font-weight:600}
.tab:hover{color:var(--fg)}.tab.on{background:var(--acc2);color:var(--acc)}.tab .n{font-size:11px;margin-left:5px;opacity:.8}
header .sp{flex:1}
#conn{font-size:12px;color:var(--mut);display:inline-flex;align-items:center;gap:6px;margin-right:6px}
#conn::before{content:"";width:7px;height:7px;border-radius:50%;background:currentColor}#conn.live{color:var(--ok)}#conn.off{color:var(--bad)}
.hbtn{border:1px solid var(--line);background:var(--panel);border-radius:8px;padding:5px 10px;cursor:pointer;min-width:32px}
.hbtn:hover{border-color:var(--mut)}#inboxBtn.has{border-color:var(--acc);color:var(--acc);font-weight:600}
#banner{display:none;padding:9px 16px;background:var(--bad);color:#fff;font-size:13px;align-items:center;gap:12px}
#banner.show{display:flex}#banner button{border:1px solid rgba(255,255,255,.6);background:none;color:#fff;border-radius:6px;padding:2px 10px;cursor:pointer}
.view{flex:1;overflow:auto;padding:16px 20px;min-height:0}.view[hidden]{display:none}
#chatWrap{display:flex;flex-direction:column;flex:1;min-height:0}#chatWrap[hidden]{display:none}
#chat{flex:1;overflow:auto;padding:16px 20px}
.day{text-align:center;color:var(--mut);font-size:12px;margin:8px 0 12px;display:flex;align-items:center;gap:10px}
.day::before,.day::after{content:"";flex:1;border-top:1px solid var(--line)}
.msg{max-width:820px;margin:0 0 12px;padding:10px 12px;background:var(--panel);border:1px solid var(--line);border-radius:var(--r);box-shadow:var(--shadow)}
.msg.me{margin-left:auto;background:var(--me)}.msg.sys{opacity:.78}.msg.tome{border-left:3px solid var(--acc)}
.msg .hd{display:flex;gap:8px;align-items:center;font-size:12px;color:var(--mut);margin-bottom:4px;flex-wrap:wrap}.msg .hd b{color:var(--fg);font-size:13px}
.msg .hd .tm{margin-left:auto}
.msg .bd{white-space:pre-wrap;word-break:break-word}
.empty{color:var(--mut);text-align:center;padding:48px 16px}
.composer{border-top:1px solid var(--line);background:var(--panel);padding:10px 16px 14px}
#toChips{display:flex;gap:6px;flex-wrap:wrap}.to{display:flex;gap:6px;align-items:center;flex-wrap:wrap;margin-bottom:8px;font-size:12px;color:var(--mut)}
.chip{border:1px solid var(--line);background:var(--chip);border-radius:14px;padding:2px 10px;cursor:pointer;font-size:12px}
.chip.on{background:var(--acc);border-color:var(--acc);color:var(--onacc)}
.row{display:flex;gap:8px}textarea{flex:1;min-height:58px;max-height:200px;resize:vertical;background:var(--bg);border:1px solid var(--line);border-radius:var(--r);padding:9px 11px}
textarea:focus,select:focus{outline:2px solid var(--acc);outline-offset:-1px}
.btn{border:0;background:var(--acc);color:var(--onacc);border-radius:var(--r);padding:0 18px;font-weight:600;cursor:pointer}.btn:disabled{opacity:.5;cursor:default}
#sendMsg{font-size:12px;color:var(--mut);margin-top:6px;min-height:18px}#sendMsg.bad{color:var(--bad)}
.cols{display:grid;grid-template-columns:repeat(6,minmax(150px,1fr));gap:12px;align-items:start;min-width:930px}
.col h3{font-size:12px;color:var(--mut);margin:0 0 8px;text-transform:uppercase;letter-spacing:.04em;display:flex;justify-content:space-between}
.card{background:var(--panel);border:1px solid var(--line);border-radius:var(--r);padding:10px 12px;margin-bottom:8px;box-shadow:var(--shadow)}
.card .t{font-weight:600;word-break:break-word}.card .m{font-size:12px;color:var(--mut);display:flex;gap:6px;flex-wrap:wrap;margin-top:6px}
.card .x{font-size:13px;white-space:pre-wrap;word-break:break-word;margin-top:6px;opacity:.9}
.colempty{border:1px dashed var(--line);border-radius:var(--r);padding:14px;text-align:center;color:var(--mut);font-size:12px}
.grid2{display:grid;grid-template-columns:repeat(auto-fit,minmax(380px,1fr));gap:16px;align-items:start}
h2{font-size:13px;margin:0 0 10px;color:var(--mut);text-transform:uppercase;letter-spacing:.04em}
.st{display:inline-flex;gap:4px;align-items:center;font-size:12px;padding:2px 8px;border-radius:9px;background:var(--chip)}
.st.agree{color:var(--ok)}.st.object{color:var(--bad)}.st.pending{color:var(--mut)}.st.absent{color:var(--mut);text-decoration:line-through}
.track{height:6px;border-radius:3px;background:var(--chip);margin-top:3px;overflow:hidden}.bar{height:100%;background:var(--acc)}
.filters{display:flex;gap:8px;margin-bottom:12px;align-items:center;flex-wrap:wrap;font-size:13px}
select{background:var(--panel);border:1px solid var(--line);border-radius:8px;padding:4px 8px}
table{width:100%;border-collapse:collapse;font-size:13px}td,th{text-align:left;padding:6px 8px;border-bottom:1px solid var(--line);vertical-align:top}
th{font-size:12px;color:var(--mut);font-weight:600;position:sticky;top:-16px;background:var(--bg)}
td.mono{font-family:var(--mono);font-size:12px;word-break:break-all}tr.blk td{color:var(--bad)}td.nw{white-space:nowrap}
.src{font-size:11px;padding:1px 6px;border-radius:6px;background:var(--chip)}
.note{color:var(--mut);font-size:12px;margin-top:8px}
#help{position:fixed;inset:0;background:rgba(0,0,0,.35);display:none;place-items:center;z-index:9}#help.show{display:grid}
#help .box{background:var(--panel);border:1px solid var(--line);border-radius:14px;padding:18px 22px;min-width:320px;box-shadow:0 10px 40px rgba(0,0,0,.25)}
#help h3{margin:0 0 10px;font-size:15px}#help td{border:0;padding:4px 8px}
kbd{font-family:var(--mono);font-size:12px;border:1px solid var(--line);border-bottom-width:2px;border-radius:5px;padding:0 6px;background:var(--chip)}
@media (max-width:760px){body{grid-template-columns:1fr;grid-template-rows:auto 1fr}aside{max-height:34vh;border-right:0;border-bottom:1px solid var(--line)}}
@media (prefers-reduced-motion:no-preference){.msg.new{animation:fade .25s ease-out}@keyframes fade{from{opacity:0;transform:translateY(4px)}to{opacity:1}}}
</style></head><body>
<aside>
 <div class="brand"><div class="logo"><svg width="20" height="20" viewBox="0 0 32 32" aria-hidden="true"><path d="M5 9l4.2 14L16 11.5 22.8 23 27 9" fill="none" stroke="#fff" stroke-width="3" stroke-linecap="round" stroke-linejoin="round"/></svg></div>
  <div><b>Warren</b><small id="proj">…</small></div></div>
 <div class="sec"><span id="lAgents"></span><span id="agCount"></span></div>
 <div id="agents"></div>
 <div class="foot"><div id="watchLine"></div><div id="floorLine"></div><div id="unkLine"></div></div>
</aside>
<main>
 <header>
  <button class="tab on" data-tab="chat"><span class="l"></span><span class="n" id="nChat"></span></button>
  <button class="tab" data-tab="tasks"><span class="l"></span><span class="n" id="nTasks"></span></button>
  <button class="tab" data-tab="talk"><span class="l"></span><span class="n" id="nTalk"></span></button>
  <button class="tab" data-tab="activity"><span class="l"></span><span class="n" id="nAct"></span></button>
  <button class="tab" data-tab="files"><span class="l"></span><span class="n" id="nFiles"></span></button>
  <span class="sp"></span><span id="conn"></span>
  <button class="hbtn" id="inboxBtn"></button>
  <button class="hbtn" id="themeBtn" aria-label="theme"></button>
  <button class="hbtn" id="helpBtn">?</button>
 </header>
 <div id="banner" role="alert"><span id="bannerText"></span><button id="retryBtn"></button></div>
 <div id="chatWrap">
  <div id="chat" aria-live="polite"></div>
  <div class="composer">
   <div class="to"><span id="lTo"></span><span id="toChips"></span></div>
   <div class="row"><textarea id="body"></textarea><button class="btn" id="sendBtn"></button></div>
   <div id="sendMsg"></div>
  </div>
 </div>
 <div class="view" id="v-tasks" hidden></div>
 <div class="view" id="v-talk" hidden></div>
 <div class="view" id="v-activity" hidden>
  <div class="filters"><select id="fAgent"></select><select id="fTool"></select><select id="fSrc"></select>
   <label><input type="checkbox" id="fBlk"> <span id="lBlk"></span></label></div>
  <div id="actList"></div>
 </div>
 <div class="view" id="v-files" hidden></div>
</main>
<div id="help" role="dialog" aria-modal="true"><div class="box"><h3 id="helpTitle"></h3><table id="helpTable"></table>
 <div style="text-align:right;margin-top:10px"><button class="hbtn" id="helpClose"></button></div></div></div>
<script>
const L=/*L*/{};
const T=new URLSearchParams(location.search).get('t');
const TABS=['chat','tasks','talk','activity','files'],POLL=2000,MAX_ROWS=400;
let S=null,raw='',tab='chat',to=new Set(),inboxOnly=false,lastAt=0,fails=0,timer=null,forbidden=false;
const $=id=>document.getElementById(id);
const tr=(k,v)=>{let s=L[k]??k;for(const[a,b]of Object.entries(v||{}))s=s.split('{'+a+'}').join(b);return s};
function h(tag,attrs,...kids){const e=document.createElement(tag);for(const[k,v]of Object.entries(attrs||{})){if(v==null||v===false)continue;
 if(k==='class')e.className=v;else if(k.startsWith('on'))e.addEventListener(k.slice(2),v);else e.setAttribute(k,v===true?'':v)}
 for(const k of kids.flat()){if(k==null||k===false)continue;e.append(k instanceof Node?k:document.createTextNode(String(k)))}return e}
/* `code` spans in UI text */
function rich(s){return s.split(/(`[^`\n]+`)/).map(p=>p.startsWith('`')&&p.endsWith('`')&&p.length>1?h('code',{},p.slice(1,-1)):p)}
/* ── time ── */
const LOC=L.locale||undefined,RTF=new Intl.RelativeTimeFormat(LOC,{numeric:'auto',style:'short'});
const fFull=new Intl.DateTimeFormat(LOC,{dateStyle:'full',timeStyle:'medium'}),fTime=new Intl.DateTimeFormat(LOC,{hour:'2-digit',minute:'2-digit',hour12:false}),
 fDay=new Intl.DateTimeFormat(LOC,{month:'short',day:'numeric'}),fDayY=new Intl.DateTimeFormat(LOC,{year:'numeric',month:'short',day:'numeric'}),
 fHead=new Intl.DateTimeFormat(LOC,{weekday:'long',year:'numeric',month:'long',day:'numeric'});
const ms=ts=>{const t=Date.parse(ts);return isNaN(t)?null:t};
const sameDay=(a,b)=>a.getFullYear()===b.getFullYear()&&a.getMonth()===b.getMonth()&&a.getDate()===b.getDate();
function ago(ts){const t=ms(ts);if(t==null)return'';const s=Math.round((t-Date.now())/1000),a=Math.abs(s);
 if(a<45)return RTF.format(0,'second');if(a<3600)return RTF.format(Math.round(s/60),'minute');if(a<86400)return RTF.format(Math.round(s/3600),'hour');
 return RTF.format(Math.round(s/86400),'day')}
function stamp(ts){const t=ms(ts);if(t==null)return'';const d=new Date(t),n=new Date();if(sameDay(d,n))return fTime.format(d);
 return (d.getFullYear()===n.getFullYear()?fDay:fDayY).format(d)+' '+fTime.format(d)}
/* time elements carry data-ts + data-f and are refreshed in place (no re-render) */
const tm=(ts,f,cls)=>h('time',{datetime:ts||'','data-ts':ts||'','data-f':f,class:cls,title:ms(ts)!=null?fFull.format(new Date(ms(ts))):''},f==='ago'?ago(ts):stamp(ts));
function refreshTimes(root){for(const e of (root||document).querySelectorAll('time[data-ts]')){const v=e.dataset.f==='ago'?ago(e.dataset.ts):stamp(e.dataset.ts);if(e.textContent!==v)e.textContent=v}
 if(lastAt)$('conn').title=tr('updated',{t:ago(new Date(lastAt).toISOString())})}
/* re-render a container only when its data changed: keeps scroll, selection, hover and focus stable */
function patch(el,data,build){const sig=JSON.stringify(data);if(el._sig===sig)return false;el._sig=sig;el.replaceChildren(...[build()].flat().filter(x=>x!=null));return true}
/* ── data ── */
async function load(){clearTimeout(timer);if(forbidden)return;
 if(document.hidden){setConn('paused');return}
 try{const r=await fetch('/api/state?t='+encodeURIComponent(T),{cache:'no-store'});
  if(r.status===403){forbidden=true;banner(tr('err.forbidden'),false);setConn('off');return}
  if(!r.ok)throw new Error(r.status);const txt=await r.text();fails=0;lastAt=Date.now();banner(null);setConn('live');
  if(txt!==raw){raw=txt;S=JSON.parse(txt);render()}refreshTimes();timer=setTimeout(load,POLL)}
 catch(e){fails++;const wait=Math.min(30,2**Math.min(fails,5));setConn('off');if(fails>1)banner(tr('err.offline',{s:wait}),true);timer=setTimeout(load,wait*1000)}}
function setConn(s){const c=$('conn');c.className=s==='live'?'live':s==='off'?'off':'';c.textContent=tr({live:'conn.live',off:'conn.offline',paused:'conn.paused'}[s]||'conn.connecting')}
function banner(msg,retry){const b=$('banner');b.classList.toggle('show',!!msg);if(msg){$('bannerText').replaceChildren(...rich(msg));$('retryBtn').hidden=!retry}}
function render(){if(!S)return;renderSide();renderCounts();({chat:renderChat,tasks:renderTasks,talk:renderTalk,activity:renderAct,files:renderFiles})[tab]()}
const TOOLN=t=>L['tool.'+t]||t,SRCN=s=>L['src.'+s]||s,KINDN=k=>L['k.'+k]||k;
function toggleTo(n){to.has(n)?to.delete(n):to.add(n);$('agents')._sig=null;$('toChips')._sig=null;render()}
function renderSide(){$('proj').textContent=S.project;$('proj').title=S.tunnel;$('agCount').textContent=S.agents.length||'';document.title=(S.inbox.length?'('+S.inbox.length+') ':'')+'Warren · '+S.project;
 patch($('agents'),[S.agents,[...to]],()=>S.agents.length?S.agents.map(a=>{const st=a.stale?'stale':a.waiting?'wait':'on';
  const now=a.last?`${TOOLN(a.last.tool)} · ${a.last.summary||''}`:tr('no.record');
  return h('button',{class:'ag'+(to.has(a.name)?' sel':''),title:tr('to.hint'),'aria-pressed':to.has(a.name)?'true':'false',onclick:()=>toggleTo(a.name)},
   h('div',{class:'top'},h('span',{class:'dot '+st,title:tr('st.'+st)}),h('span',{class:'nm'},a.name),h('span',{class:'kd'},a.kind),
    a.unread?h('span',{class:'badge',title:tr('unread')},a.unread):null),
   a.role?h('div',{class:'role',title:a.role},a.role):null,
   h('div',{class:'now',title:now},a.last?[tm(a.last.ts,'ago'),' · ']:null,now),
   h('div',{class:'tags'},h('span',{class:'tag '+(a.stage==='hook'?'ok':'')},tr(a.stage==='hook'?'hook.on':'hook.off')),
    a.locks.length?h('span',{class:'tag warn',title:a.locks.join('\n')},tr('locks',{n:a.locks.length})):null,
    a.tasks.length?h('span',{class:'tag info'},'#'+a.tasks.join(' #')):null))}):h('div',{class:'empty'},...rich(tr('no.agents'))));
 $('watchLine').textContent=tr(S.watch?'watch.on':'watch.off');
 $('floorLine').textContent=tr('floor',{q:S.floor.join(' → ')||'—'});
 $('unkLine').textContent=S.unknown?tr('unknown',{n:S.unknown}):'';
 const ib=$('inboxBtn');ib.textContent=inboxOnly?tr('inbox.back'):tr('inbox')+(S.inbox.length?' '+S.inbox.length:'');ib.classList.toggle('has',!!S.inbox.length&&!inboxOnly)}
function renderCounts(){$('nChat').textContent=S.messages.length||'';$('nTasks').textContent=S.tasks.filter(t=>t.status!=='done').length||'';
 $('nTalk').textContent=S.debates.filter(d=>d.status==='open').length+S.questions.filter(q=>q.status!=='resolved').length+S.polls.filter(p=>p.status==='open').length+S.reviews.filter(r=>r.status==='pending').length||'';
 $('nAct').textContent=S.activity.length||'';$('nFiles').textContent=Object.keys(S.locks).length||''}
/* chat: append-only while the view mode is unchanged, so existing bubbles never redraw */
const chat={mode:null,ids:[],lastDay:null};
function msgNode(m,isNew){const me=m.from==='user',sys=['task','review','poll','debate','question','answer'].includes(m.kind)&&!me,tome=!me&&m.to.includes('user');
 return h('div',{class:'msg'+(me?' me':'')+(sys?' sys':'')+(tome?' tome':'')+(isNew?' new':''),id:'m'+m.id},
  h('div',{class:'hd'},h('b',{},me?tr('you'):m.from),'→ '+m.to.map(x=>x==='user'?tr('you'):x).join(', '),
   !['message','user'].includes(m.kind)?h('span',{class:'tag'},KINDN(m.kind)):null,m.ref?h('span',{class:'tag'},m.ref):null,
   h('span',{class:'tm'},tm(m.at,'stamp')),h('span',{},'#'+m.id)),h('div',{class:'bd'},...rich(m.body)))}
function dayKey(ts){const t=ms(ts);return t==null?'':new Date(t).toDateString()}
function renderChat(){const c=$('chat');const atEnd=c.scrollTop+c.clientHeight>=c.scrollHeight-40;
 let list=S.messages;if(inboxOnly)list=list.filter(m=>m.to.includes('user'));
 const mode=(inboxOnly?'i':'a')+':'+(list[0]?list[0].id:0);let added=0;
 if(mode!==chat.mode||!list.length){chat.mode=mode;chat.ids=[];chat.lastDay=null;c.replaceChildren();
  if(!list.length)c.append(h('div',{class:'empty'},...rich(tr(inboxOnly?'empty.inbox':'empty.chat'))))}
 const known=new Set(chat.ids),first=!chat.ids.length;let lastNew=null;
 for(const m of list){if(known.has(m.id))continue;const dk=dayKey(m.at);
  if(dk&&dk!==chat.lastDay){chat.lastDay=dk;c.append(h('div',{class:'day'},fHead.format(new Date(ms(m.at)))))}
  c.append(msgNode(m,!first));chat.ids.push(m.id);added++;lastNew=m}
 if(added&&(first||atEnd||lastNew.from==='user'))c.scrollTop=c.scrollHeight;
 patch($('toChips'),[S.agents.map(a=>a.name),[...to]],()=>[h('button',{class:'chip'+(to.size?'':' on'),onclick:()=>{to.clear();$('agents')._sig=null;$('toChips')._sig=null;render()}},tr('to.all')),
  ...S.agents.map(a=>h('button',{class:'chip'+(to.has(a.name)?' on':''),onclick:()=>toggleTo(a.name)},a.name))])}
const PR={high:0,normal:1,low:2};
function renderTasks(){patch($('v-tasks'),S.tasks,()=>S.tasks.length?h('div',{class:'cols'},['waiting','open','claimed','blocked','review','done'].map(k=>{
  const ts=S.tasks.filter(t=>t.status===k).sort((a,b)=>(PR[a.priority||'normal']-PR[b.priority||'normal'])||a.id-b.id);
  return h('div',{class:'col'},h('h3',{},h('span',{},tr('col.'+k)),h('span',{},ts.length)),ts.length?ts.map(t=>h('div',{class:'card'},h('div',{class:'t'},`#${t.id} ${t.title}`),
   h('div',{class:'m'},h('span',{class:'tag'+(t.priority==='high'?' bad':'')},tr('p.'+(t.priority||'normal'))),t.owner?h('span',{class:'tag info'},t.owner):null,
    (t.after||[]).length?h('span',{class:'tag'},tr('after',{ids:t.after.join(', #')})):null,t.updated_at||t.created_at?tm(t.updated_at||t.created_at,'ago','tag'):null),
   t.body?h('div',{class:'x'},t.body.length>240?t.body.slice(0,240)+'…':t.body):null)):h('div',{class:'colempty'},'—'))}))
  :h('div',{class:'empty'},...rich(tr('empty.tasks'))))}
function stance(d,n){if((d.absent||{})[n])return'absent';const s=(d.stances||{})[n];if(!s||s.rev!==d.rev)return'pending';return s.stance}
function renderTalk(){patch($('v-talk'),[S.debates,S.questions,S.polls,S.reviews],()=>{
 const ds=[...S.debates].sort((a,b)=>(a.status==='open'?0:1)-(b.status==='open'?0:1)||b.id-a.id);
 const sec=(title,items,none,fn)=>h('div',{},h('h2',{},title),items.length?items.map(fn):h('div',{class:'colempty'},none));
 return h('div',{class:'grid2'},
  sec(tr('debates'),ds,tr('no.debates'),d=>h('div',{class:'card'},h('div',{class:'t'},`D${d.id} ${d.title}`),
   h('div',{class:'m'},h('span',{class:'tag '+(d.status==='open'?'warn':d.status==='agreed'?'ok':'')},L['d.'+d.status]||d.status),
    h('span',{class:'tag'},d.type==='done'?tr('d.type.done'):d.type),h('span',{class:'tag'},tr('d.rev',{n:d.rev}))),
   h('div',{class:'x'},d.status==='open'?d.current:(d.outcome||d.current)),
   h('div',{class:'m'},(d.participants||[]).map(n=>{const s=stance(d,n);return h('span',{class:'st '+s},n+' · '+tr('s.'+s))})))),
  sec(tr('questions'),[...S.questions].reverse(),tr('no.questions'),q=>h('div',{class:'card'},h('div',{class:'t'},`Q${q.id} ${q.title}`),
   h('div',{class:'m'},h('span',{class:'tag '+(q.status==='resolved'?'ok':'warn')},tr('q.'+q.status)),h('span',{class:'tag'},tr('q.answers',{n:(q.posts||[]).length})),q.by?h('span',{class:'tag info'},q.by):null),
   q.decision?h('div',{class:'x'},q.decision):null,q.user_said?h('div',{class:'x'},tr('q.you')+q.user_said):null)),
  sec(tr('polls'),[...S.polls].reverse(),tr('no.polls'),p=>{const votes=Object.values(p.votes||{});const tot=Math.max(1,votes.length);
   return h('div',{class:'card'},h('div',{class:'t'},`P${p.id} ${p.title}`),h('div',{class:'m'},h('span',{class:'tag '+(p.status==='open'?'warn':'ok')},p.status==='open'?tr('poll.open'):p.status==='moved'?tr('poll.moved',{id:p.debate}):tr('poll.decided')+(p.decision?': '+p.decision:'')),
    h('span',{class:'tag'},tr('poll.votes',{n:votes.length,m:(p.voters||[]).length}))),
    (p.runoff||p.options||[]).map(o=>{const c=votes.filter(x=>x===o).length;return h('div',{class:'x'},`${o} — ${c}`,h('div',{class:'track'},h('div',{class:'bar',style:`width:${Math.round(c/tot*100)}%`})))}))}),
  sec(tr('reviews'),[...S.reviews].reverse(),tr('no.reviews'),r=>h('div',{class:'card'},h('div',{class:'t'},`R${r.id} ${r.by||''} → ${(r.reviewers||[]).join(', ')}`),
   h('div',{class:'m'},h('span',{class:'tag '+(r.status==='pending'?'warn':r.status==='approved'?'ok':'bad')},r.status),r.commit?h('span',{class:'tag'},String(r.commit).slice(0,10)):null,r.task?h('span',{class:'tag'},'#'+r.task):null),
   r.body?h('div',{class:'x'},r.body):null)))})}
function fillSelect(sel,first,vals,label){const want=JSON.stringify(vals);if(sel._v===want)return;sel._v=want;const cur=sel.value;
 sel.replaceChildren(h('option',{value:''},first),...vals.map(v=>h('option',{value:v},label?label(v):v)));sel.value=vals.includes(cur)?cur:''}
function renderAct(){fillSelect($('fAgent'),tr('f.agent'),[...new Set(S.activity.map(r=>r.agent))].sort());
 fillSelect($('fTool'),tr('f.tool'),['shell','edit','write','read','search','mcp','other'],TOOLN);fillSelect($('fSrc'),tr('f.src'),['hook','watch','shell'],SRCN);
 const A=$('fAgent').value,To=$('fTool').value,Sr=$('fSrc').value,B=$('fBlk').checked;
 const all=S.activity.filter(r=>(!A||r.agent===A)&&(!To||r.tool===To)&&(!Sr||r.source===Sr)&&(!B||r.blocked)).slice().reverse(),rs=all.slice(0,MAX_ROWS);
 patch($('actList'),[rs,A,To,Sr,B],()=>rs.length?[h('table',{},h('thead',{},h('tr',{},['th.time','th.agent','th.src','th.tool','th.detail','th.result'].map(k=>h('th',{},tr(k))))),
  h('tbody',{},rs.map(r=>h('tr',{class:r.blocked?'blk':''},h('td',{class:'nw'},tm(r.ts,'stamp')),h('td',{},r.agent),
   h('td',{},h('span',{class:'src'},SRCN(r.source)+(r.phase==='pre'?' · '+tr('phase.pre'):r.phase==='post'?' · '+tr('phase.post'):''))),
   h('td',{},TOOLN(r.tool)),h('td',{class:'mono'},r.summary||''),h('td',{class:'nw'},r.blocked?'⛔ '+tr('blocked'):r.exit!=null?'exit '+r.exit:r.ms?r.ms+' ms':''))))),
  all.length>rs.length?h('div',{class:'note'},tr('more',{n:rs.length})):null]
  :h('div',{class:'empty'},...rich(tr('empty.activity'))))}
function renderFiles(){const locks=Object.entries(S.locks);const recent=new Map();
 for(const r of S.activity)if(['edit','write'].includes(r.tool)&&r.phase!=='pre')for(const f of r.files||[])recent.set(f,r);
 const rows=[...recent.entries()].sort((a,b)=>(ms(b[1].ts)||0)-(ms(a[1].ts)||0)).slice(0,150);
 patch($('v-files'),[locks,rows.map(([f,r])=>[f,r.agent,r.ts])],()=>h('div',{class:'grid2'},
  h('div',{},h('h2',{},tr('locked')),locks.length?h('table',{},h('thead',{},h('tr',{},h('th',{},tr('th.file')),h('th',{},tr('th.owner')),h('th',{},tr('th.note')))),
   h('tbody',{},locks.map(([p,v])=>h('tr',{},h('td',{class:'mono'},p),h('td',{},v.owner),h('td',{},v.note||''))))):h('div',{class:'colempty'},tr('no.locks'))),
  h('div',{},h('h2',{},tr('recent')),rows.length?h('table',{},h('thead',{},h('tr',{},h('th',{},tr('th.file')),h('th',{},tr('th.who')),h('th',{},tr('th.when')))),
   h('tbody',{},rows.map(([f,r])=>h('tr',{},h('td',{class:'mono'},f),h('td',{},r.agent),h('td',{class:'nw'},tm(r.ts,'ago')))))):h('div',{class:'colempty'},tr('no.recent')))))}
/* ── interaction ── */
function setTab(k){if(!TABS.includes(k))return;tab=k;document.querySelectorAll('.tab').forEach(x=>{const on=x.dataset.tab===k;x.classList.toggle('on',on);x.setAttribute('aria-selected',on)});
 $('chatWrap').hidden=k!=='chat';for(const v of TABS.slice(1))$('v-'+v).hidden=k!==v;try{history.replaceState(null,'','#'+k)}catch(e){}render()}
document.querySelectorAll('.tab').forEach((b,i)=>{b.querySelector('.l').textContent=tr('tab.'+b.dataset.tab);b.title=tr('tab.'+b.dataset.tab)+' ('+(i+1)+')';b.onclick=()=>setTab(b.dataset.tab)});
['fAgent','fTool','fSrc','fBlk'].forEach(id=>$(id).onchange=()=>S&&renderAct());
async function post(path,data){try{const r=await fetch(path,{method:'POST',body:new URLSearchParams({...data,t:T})});return [r.ok,(await r.text()).trim()]}catch(e){return [false,tr('conn.offline')]}}
async function toggleInbox(){inboxOnly=!inboxOnly;if(tab!=='chat')setTab('chat');if(inboxOnly&&S&&S.inbox.length)await post('/api/read',{});raw='';await load()}
$('inboxBtn').onclick=toggleInbox;$('inboxBtn').title=tr('inbox.title');
async function send(){const body=$('body').value;if(!body.trim())return;$('sendBtn').disabled=true;
 const [ok,txt]=await post('/api/send',{body,to:[...to].join(',')});$('sendBtn').disabled=false;
 const m=$('sendMsg');m.textContent=ok?(to.size?tr('sent.to',{to:[...to].join(', ')}):tr('sent.all')):tr('send.fail',{e:txt});m.className=ok?'':'bad';
 if(ok){$('body').value='';await load();$('chat').scrollTop=$('chat').scrollHeight}}
$('sendBtn').onclick=send;$('sendBtn').textContent=tr('send');$('body').placeholder=tr('composer.ph');$('lTo').textContent=tr('to');$('lAgents').textContent=tr('agents');$('lBlk').textContent=tr('f.blocked');
$('body').addEventListener('keydown',e=>{if(e.key==='Enter'&&(e.ctrlKey||e.metaKey)){e.preventDefault();send()}});
/* theme: auto (follow OS) → light → dark */
const THEMES=['auto','light','dark'];
function theme(){try{return localStorage.getItem('warren.theme')||'auto'}catch(e){return'auto'}}
function applyTheme(m){if(m==='auto')delete document.documentElement.dataset.theme;else document.documentElement.dataset.theme=m;
 try{localStorage.setItem('warren.theme',m)}catch(e){}const b=$('themeBtn');b.textContent={auto:'◐',light:'☀',dark:'☾'}[m];b.title=tr('theme',{m:tr('theme.'+m)})}
$('themeBtn').onclick=()=>applyTheme(THEMES[(THEMES.indexOf(theme())+1)%3]);applyTheme(theme());
/* help + shortcuts */
const KB=[['1 – 5','kb.tabs'],['C  /','kb.compose'],['Ctrl+Enter','kb.send'],['I','kb.inbox'],['D','kb.theme'],['R','kb.refresh'],['?','kb.help'],['Esc','kb.esc']];
$('helpTitle').textContent=tr('help.title');$('helpClose').textContent=tr('help.close');$('helpBtn').title=tr('help');
$('helpTable').replaceChildren(...KB.map(([k,d])=>h('tr',{},h('td',{},...k.split('  ').map(x=>h('kbd',{},x))),h('td',{},tr(d)))));
const help=on=>$('help').classList.toggle('show',on);$('helpBtn').onclick=()=>help(true);$('helpClose').onclick=()=>help(false);$('help').onclick=e=>{if(e.target.id==='help')help(false)};
$('retryBtn').textContent=tr('err.retry');$('retryBtn').onclick=()=>{fails=0;load()};
document.addEventListener('keydown',e=>{if(e.key==='Escape'){if($('help').classList.contains('show'))help(false);else document.activeElement&&document.activeElement.blur();return}
 const tg=e.target.tagName;if(e.ctrlKey||e.metaKey||e.altKey||tg==='TEXTAREA'||tg==='INPUT'||tg==='SELECT')return;
 const k=e.key.toLowerCase();if(k>='1'&&k<='5'){setTab(TABS[+k-1]);e.preventDefault()}
 else if(k==='c'||k==='/'){setTab('chat');$('body').focus();e.preventDefault()}else if(k==='i')toggleInbox();
 else if(k==='d')$('themeBtn').click();else if(k==='r'){raw='';load()}else if(k==='?')help(true)});
document.addEventListener('visibilitychange',()=>{if(!document.hidden)load()});
setInterval(refreshTimes,15000);
setConn('connecting');if(TABS.includes(location.hash.slice(1)))setTab(location.hash.slice(1));
load();
</script></body></html>"""

PAGE = page(lang="en")  # backward-compatible alias: the English page
