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
    locks = W._read_json(root / "locks.json", {}) or {}
    tasks = W._items(root, "tasks")
    agents = []
    for n, a in agents_raw.items():
        a = a or {}
        k = act.norm_kind(a.get("kind"))
        agents.append({
            "name": n, "kind": a.get("kind", ""), "role": a.get("role", ""), "last_seen": a.get("last_seen"),
            "stale": bool(a.get("stale")), "waiting": W._is_waiting(root, n), "unread": len(W._unread(root, n)),
            "stage": "hook" if n in hooked else "file", "hookable": k in act.SPEC,
            "last": last.get(n), "locks": sorted(p for p, v in locks.items() if v.get("owner") == n),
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
        raise W.AstError("empty message")
    if not to.strip():
        rc, out = W._capture(W.cmd_say, root, body, allow_agent_env=True)
        if rc:
            raise W.AstError(out.strip().removeprefix("[wrn] "))
        return out.strip()
    names = W._recipients(root, W.USER, to)
    mid = W.deliver(root, W.USER, names, body, "user")
    return f"[wrn] sent #{mid} user → {', '.join(names)}"


def mark_read(root: Path) -> int:
    return len(W._consume_unread(root, W.USER))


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


def run_app(root: Path, port: int, window: bool = True) -> int:
    srv, url = W._make_server(root, port)
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    exe = _browser() if window else None
    try:
        if exe:
            profile = Path(W.__file__).resolve().parent / "app-profile"
            profile.mkdir(exist_ok=True)
            print(f"[wrn] Warren app: {root}  (close the window to quit)", flush=True)
            p = subprocess.Popen([exe, f"--app={url}", f"--user-data-dir={profile}", "--no-first-run",
                                  "--no-default-browser-check", "--window-size=1440,920", "--disable-extensions"],
                                 stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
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


PAGE = r"""<!doctype html><html lang="ko"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Warren</title>
<link rel="icon" href="data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 32 32'%3E%3Crect width='32' height='32' rx='8' fill='%23356b5a'/%3E%3Cpath d='M7 11l3.5 11L16 13l5.5 9L25 11' fill='none' stroke='%23fff' stroke-width='2.6' stroke-linecap='round' stroke-linejoin='round'/%3E%3C/svg%3E">
<style>
:root{--bg:#f6f5f1;--panel:#fff;--side:#efede7;--fg:#22211f;--mut:#6f6c66;--line:#e2dfd7;--acc:#356b5a;--acc2:#e8f0ec;
--ok:#2f7d4f;--warn:#a36a00;--bad:#b3362c;--info:#2f5fa3;--chip:#f1efe9;--me:#eaf1ee;--r:10px;
--mono:ui-monospace,"Cascadia Mono",Consolas,monospace}
@media (prefers-color-scheme:dark){:root{--bg:#161615;--panel:#1e1e1c;--side:#1a1a18;--fg:#ecebe7;--mut:#9b988f;--line:#2f2e2b;
--acc:#7cc2a6;--acc2:#20302a;--ok:#6cc08a;--warn:#e0ad4d;--bad:#ee7b70;--info:#83aee8;--chip:#262624;--me:#1f2b26}}
*{box-sizing:border-box}html,body{height:100%;margin:0}
body{background:var(--bg);color:var(--fg);font:14px/1.5 "Segoe UI Variable","Segoe UI",system-ui,sans-serif;display:grid;grid-template-columns:288px 1fr;overflow:hidden}
button,select,textarea,input{font:inherit;color:inherit}
aside{background:var(--side);border-right:1px solid var(--line);display:flex;flex-direction:column;min-height:0}
.brand{padding:16px 16px 10px;display:flex;align-items:center;gap:10px}
.logo{width:30px;height:30px;border-radius:8px;background:var(--acc);display:grid;place-items:center;color:#fff;font-weight:700}
.brand b{font-size:15px;display:block}.brand small{color:var(--mut);display:block;max-width:200px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.sec{padding:8px 16px 4px;color:var(--mut);font-size:12px;font-weight:600;display:flex;justify-content:space-between}
#agents{overflow:auto;padding:0 8px 8px;flex:1}
.ag{display:block;width:100%;text-align:left;background:none;border:1px solid transparent;border-radius:var(--r);padding:9px 10px;margin:2px 0;cursor:pointer}
.ag:hover{background:var(--panel)}.ag.sel{background:var(--panel);border-color:var(--acc)}
.ag .top{display:flex;align-items:center;gap:8px}.ag .nm{font-weight:600}.ag .kd{color:var(--mut);font-size:12px}
.ag .role{color:var(--mut);font-size:12px;margin:1px 0 0 16px;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.ag .now{font-size:12px;margin:3px 0 0 16px;font-family:var(--mono);color:var(--fg);opacity:.85;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.dot{width:8px;height:8px;border-radius:50%;background:var(--mut);flex:none}.dot.on{background:var(--ok)}.dot.wait{background:var(--info)}.dot.stale{background:var(--bad)}
.badge{margin-left:auto;font-size:11px;padding:0 7px;border-radius:9px;background:var(--acc);color:#fff}
.tag{font-size:11px;padding:1px 7px;border-radius:9px;background:var(--chip);color:var(--mut);white-space:nowrap}
.tag.hook{color:var(--ok)}.tag.bad{color:var(--bad)}.tag.warn{color:var(--warn)}.tag.info{color:var(--info)}
.foot{border-top:1px solid var(--line);padding:10px 16px;font-size:12px;color:var(--mut);display:grid;gap:4px}
main{display:flex;flex-direction:column;min-width:0;min-height:0}
header{display:flex;align-items:center;gap:4px;padding:10px 16px;border-bottom:1px solid var(--line);background:var(--panel)}
.tab{border:0;background:none;padding:7px 12px;border-radius:8px;cursor:pointer;color:var(--mut);font-weight:600}
.tab.on{background:var(--acc2);color:var(--acc)}.tab .n{font-size:11px;margin-left:5px;opacity:.8}
header .sp{flex:1}#conn{font-size:12px;color:var(--mut)}
#inboxBtn{border:1px solid var(--line);background:var(--panel);border-radius:8px;padding:5px 10px;cursor:pointer}
#inboxBtn.has{border-color:var(--acc);color:var(--acc);font-weight:600}
.view{flex:1;overflow:auto;padding:16px 20px;min-height:0}.view[hidden]{display:none}
#chatWrap{display:flex;flex-direction:column;flex:1;min-height:0}#chatWrap[hidden]{display:none}
#chat{flex:1;overflow:auto;padding:16px 20px}
.msg{max-width:820px;margin:0 0 12px;padding:10px 12px;background:var(--panel);border:1px solid var(--line);border-radius:var(--r)}
.msg.me{margin-left:auto;background:var(--me)}.msg.sys{opacity:.75}
.msg .hd{display:flex;gap:8px;align-items:center;font-size:12px;color:var(--mut);margin-bottom:4px;flex-wrap:wrap}.msg .hd b{color:var(--fg);font-size:13px}
.msg .bd{white-space:pre-wrap;word-break:break-word}
.empty{color:var(--mut);text-align:center;padding:48px 0}
.composer{border-top:1px solid var(--line);background:var(--panel);padding:10px 16px 14px}
.to{display:flex;gap:6px;align-items:center;flex-wrap:wrap;margin-bottom:8px;font-size:12px;color:var(--mut)}
.chip{border:1px solid var(--line);background:var(--chip);border-radius:14px;padding:2px 10px;cursor:pointer;font-size:12px}
.chip.on{background:var(--acc);border-color:var(--acc);color:#fff}
.row{display:flex;gap:8px}textarea{flex:1;min-height:58px;max-height:200px;resize:vertical;background:var(--bg);border:1px solid var(--line);border-radius:var(--r);padding:9px 11px}
textarea:focus,select:focus{outline:2px solid var(--acc);outline-offset:-1px}
.btn{border:0;background:var(--acc);color:#fff;border-radius:var(--r);padding:0 18px;font-weight:600;cursor:pointer}.btn:disabled{opacity:.5}
#sendMsg{font-size:12px;color:var(--mut);margin-top:6px;min-height:18px}
.cols{display:grid;grid-template-columns:repeat(6,minmax(180px,1fr));gap:12px;align-items:start;min-width:1100px}
.col h3{font-size:12px;color:var(--mut);margin:0 0 8px;text-transform:uppercase;letter-spacing:.04em}
.card{background:var(--panel);border:1px solid var(--line);border-radius:var(--r);padding:10px 12px;margin-bottom:8px}
.card .t{font-weight:600}.card .m{font-size:12px;color:var(--mut);display:flex;gap:6px;flex-wrap:wrap;margin-top:6px}
.card .x{font-size:13px;white-space:pre-wrap;word-break:break-word;margin-top:6px;color:var(--fg);opacity:.9}
.grid2{display:grid;grid-template-columns:repeat(auto-fit,minmax(380px,1fr));gap:16px;align-items:start}
h2{font-size:14px;margin:0 0 10px}
.st{display:inline-flex;gap:4px;align-items:center;font-size:12px;padding:2px 8px;border-radius:9px;background:var(--chip)}
.st.agree{color:var(--ok)}.st.object{color:var(--bad)}.st.pending{color:var(--mut)}
.bar{height:6px;border-radius:3px;background:var(--acc);margin-top:3px}
.filters{display:flex;gap:8px;margin-bottom:12px;align-items:center;flex-wrap:wrap}
select{background:var(--panel);border:1px solid var(--line);border-radius:8px;padding:4px 8px}
table{width:100%;border-collapse:collapse;font-size:13px}td,th{text-align:left;padding:6px 8px;border-bottom:1px solid var(--line);vertical-align:top}
th{font-size:12px;color:var(--mut);font-weight:600}
td.mono{font-family:var(--mono);font-size:12px;word-break:break-all}tr.blk td{color:var(--bad)}
.src{font-size:11px;padding:1px 6px;border-radius:6px;background:var(--chip)}
</style></head><body>
<aside>
 <div class="brand"><div class="logo">W</div><div><b>Warren</b><small id="proj">…</small></div></div>
 <div class="sec"><span>에이전트</span><span id="agCount"></span></div>
 <div id="agents"></div>
 <div class="foot"><div id="watchLine"></div><div id="floorLine"></div><div id="unkLine"></div></div>
</aside>
<main>
 <header>
  <button class="tab on" data-tab="chat">대화<span class="n" id="nChat"></span></button>
  <button class="tab" data-tab="tasks">작업<span class="n" id="nTasks"></span></button>
  <button class="tab" data-tab="talk">토론·질문<span class="n" id="nTalk"></span></button>
  <button class="tab" data-tab="activity">활동<span class="n" id="nAct"></span></button>
  <button class="tab" data-tab="files">파일</button>
  <span class="sp"></span><span id="conn">연결 중…</span>
  <button id="inboxBtn" title="에이전트가 사용자에게 보낸 메시지">받은 메시지</button>
 </header>
 <div id="chatWrap">
  <div id="chat"></div>
  <div class="composer">
   <div class="to"><span>받는 사람</span><span id="toChips"></span></div>
   <div class="row"><textarea id="body" placeholder="에이전트에게 말하기 (Ctrl+Enter로 보내기)"></textarea><button class="btn" id="sendBtn">보내기</button></div>
   <div id="sendMsg"></div>
  </div>
 </div>
 <div class="view" id="v-tasks" hidden></div>
 <div class="view" id="v-talk" hidden></div>
 <div class="view" id="v-activity" hidden>
  <div class="filters"><select id="fAgent"><option value="">모든 에이전트</option></select>
   <select id="fTool"><option value="">모든 도구</option><option>shell</option><option>edit</option><option>write</option><option>read</option><option>search</option><option>mcp</option><option>other</option></select>
   <select id="fSrc"><option value="">모든 출처</option><option value="hook">훅</option><option value="watch">파일 감시</option><option value="shell">wrn shell</option></select>
   <label><input type="checkbox" id="fBlk"> 차단만</label></div>
  <div id="actList"></div>
 </div>
 <div class="view" id="v-files" hidden></div>
</main>
<script>
const T=new URLSearchParams(location.search).get('t');let S=null,tab='chat',to=new Set(),inboxOnly=false,lastMsgId=0;
const $=id=>document.getElementById(id);
function h(tag,attrs,...kids){const e=document.createElement(tag);for(const[k,v]of Object.entries(attrs||{})){if(v==null||v===false)continue;
 if(k==='class')e.className=v;else if(k.startsWith('on'))e.addEventListener(k.slice(2),v);else e.setAttribute(k,v===true?'':v)}
 for(const k of kids.flat()){if(k==null||k===false)continue;e.append(k instanceof Node?k:document.createTextNode(String(k)))}return e}
function ago(ts){if(!ts)return'';const s=Math.max(0,(Date.now()-Date.parse(ts))/1000);if(s<60)return Math.floor(s)+'초 전';if(s<3600)return Math.floor(s/60)+'분 전';
 if(s<86400)return Math.floor(s/3600)+'시간 전';return Math.floor(s/86400)+'일 전'}
function clock(ts){const d=new Date(ts);return isNaN(d)?'':d.toLocaleTimeString('ko-KR',{hour:'2-digit',minute:'2-digit',second:'2-digit',hour12:false})}
const KIND={message:'메시지',user:'사용자',task:'작업',question:'질문',answer:'답변',review:'리뷰',poll:'투표',debate:'토론',ping:'ping',pong:'pong','wait-request':'대기 요청',done:'종료'};
const TOOL={shell:'명령',edit:'수정',write:'작성',read:'읽기',search:'검색',mcp:'MCP',other:'기타'};
const SRC={hook:'훅',watch:'감시',shell:'셸'};
async function load(){try{const r=await fetch('/api/state?t='+encodeURIComponent(T),{cache:'no-store'});if(!r.ok)throw 0;S=await r.json();
 $('conn').textContent='● 실시간';$('conn').style.color='var(--ok)';render()}catch(e){$('conn').textContent='● 연결 끊김';$('conn').style.color='var(--bad)'}}
function render(){renderSide();renderCounts();if(tab==='chat')renderChat();if(tab==='tasks')renderTasks();if(tab==='talk')renderTalk();if(tab==='activity')renderAct();if(tab==='files')renderFiles()}
function renderSide(){$('proj').textContent=S.project+' · '+S.tunnel;$('proj').title=S.tunnel;$('agCount').textContent=S.agents.length;
 const box=$('agents');box.replaceChildren(...S.agents.map(a=>{const st=a.stale?'stale':a.waiting?'wait':'on';
  const now=a.last?`${TOOL[a.last.tool]||a.last.tool} · ${a.last.summary||''}`:'아직 기록 없음';
  return h('button',{class:'ag'+(to.has(a.name)?' sel':''),title:'클릭: 받는 사람에 추가/빼기',onclick:()=>{to.has(a.name)?to.delete(a.name):to.add(a.name);render()}},
   h('div',{class:'top'},h('span',{class:'dot '+st,title:a.stale?'오래 조용함(stale)':a.waiting?'메시지 대기 중':'활동 중'}),h('span',{class:'nm'},a.name),h('span',{class:'kd'},a.kind),
    a.unread?h('span',{class:'badge',title:'안 읽은 메시지'},a.unread):null),
   a.role?h('div',{class:'role'},a.role):null,
   h('div',{class:'now',title:now},(a.last?ago(a.last.ts)+' · ':'')+now),
   h('div',{class:'role'},h('span',{class:'tag '+(a.stage==='hook'?'hook':'')},a.stage==='hook'?'훅 연결':'파일 감시만'),' ',
    a.locks.length?h('span',{class:'tag warn',title:a.locks.join('\n')},'잠금 '+a.locks.length):null,' ',
    a.tasks.length?h('span',{class:'tag info'},'작업 #'+a.tasks.join(', #')):null))}));
 if(!S.agents.length)box.append(h('div',{class:'empty'},'아직 참여한 에이전트가 없습니다'));
 $('watchLine').textContent='파일 감시: '+(S.watch?'켜짐':'꺼짐 (에이전트가 join하면 켜짐)');
 $('floorLine').textContent='발언 대기: '+(S.floor.join(' → ')||'-');
 $('unkLine').textContent=S.unknown?`출처 모를 기록 ${S.unknown}건`:'';
 const ib=$('inboxBtn');ib.textContent='받은 메시지'+(S.inbox.length?' '+S.inbox.length:'');ib.className=S.inbox.length?'has':'';if(inboxOnly)ib.textContent='← 전체 대화'}
function renderCounts(){$('nChat').textContent=S.messages.length||'';const open=S.tasks.filter(t=>t.status!=='done').length;$('nTasks').textContent=open||'';
 const talk=S.debates.filter(d=>d.status==='open').length+S.questions.filter(q=>q.status==='open').length+S.polls.filter(p=>p.status==='open').length+S.reviews.filter(r=>r.status==='pending').length;
 $('nTalk').textContent=talk||'';$('nAct').textContent=S.activity.length||''}
function renderChat(){const c=$('chat');const atEnd=c.scrollTop+c.clientHeight>=c.scrollHeight-40;
 let ms=S.messages;if(inboxOnly)ms=ms.filter(m=>m.to.includes('user'));
 c.replaceChildren(...(ms.length?ms.map(m=>{const me=m.from==='user';const sys=['task','review','poll','debate','question','answer'].includes(m.kind)&&!me;
  return h('div',{class:'msg'+(me?' me':'')+(sys?' sys':'')},h('div',{class:'hd'},h('b',{},me?'나 (user)':m.from),'→',m.to.join(', '),
   m.kind!=='message'?h('span',{class:'tag'},KIND[m.kind]||m.kind):null,m.ref?h('span',{class:'tag'},m.ref):null,h('span',{title:m.at},clock(m.at)),h('span',{},'#'+m.id)),
   h('div',{class:'bd'},m.body))}):[h('div',{class:'empty'},inboxOnly?'사용자에게 온 메시지가 없습니다':'아직 대화가 없습니다')]));
 const newest=ms.length?ms[ms.length-1].id:0;if(atEnd||newest!==lastMsgId&&ms.length&&ms[ms.length-1].from==='user')c.scrollTop=c.scrollHeight;lastMsgId=newest;
 const chips=[h('span',{class:'chip'+(to.size?'':' on'),onclick:()=>{to.clear();render()}},'전체 (발언 라운드)')];
 for(const a of S.agents)chips.push(h('span',{class:'chip'+(to.has(a.name)?' on':''),onclick:()=>{to.has(a.name)?to.delete(a.name):to.add(a.name);render()}},a.name));
 $('toChips').replaceChildren(...chips)}
function renderTasks(){const cols=[['waiting','대기(선행)'],['open','열림'],['claimed','진행 중'],['blocked','막힘'],['review','리뷰'],['done','완료']];
 const P={high:'높음',normal:'보통',low:'낮음'};
 $('v-tasks').replaceChildren(S.tasks.length?h('div',{class:'cols'},cols.map(([k,l])=>{const ts=S.tasks.filter(t=>t.status===k).sort((a,b)=>({high:0,normal:1,low:2}[a.priority||'normal']-{high:0,normal:1,low:2}[b.priority||'normal'])||a.id-b.id);
  return h('div',{class:'col'},h('h3',{},`${l} ${ts.length}`),ts.map(t=>h('div',{class:'card'},h('div',{class:'t'},`#${t.id} ${t.title}`),
   h('div',{class:'m'},h('span',{class:'tag'+(t.priority==='high'?' bad':'')},P[t.priority||'normal']),t.owner?h('span',{class:'tag info'},t.owner):null,
    (t.after||[]).length?h('span',{class:'tag'},'선행 #'+t.after.join(', #')):null),
   t.body?h('div',{class:'x'},t.body.length>240?t.body.slice(0,240)+'…':t.body):null)))})):h('div',{class:'empty'},'작업이 없습니다 — 에이전트가 wrn task add로 만듭니다'))}
function stance(d,n){const s=(d.stances||{})[n];if(!s||s.rev!==d.rev)return'pending';return s.stance}
function renderTalk(){const v=$('v-talk');const blocks=[];
 const ds=[...S.debates].sort((a,b)=>(a.status==='open'?0:1)-(b.status==='open'?0:1)||b.id-a.id);
 blocks.push(h('div',{},h('h2',{},'토론'),ds.length?ds.map(d=>h('div',{class:'card'},h('div',{class:'t'},`D${d.id} ${d.title}`),
  h('div',{class:'m'},h('span',{class:'tag '+(d.status==='open'?'warn':d.status==='agreed'?'hook':'')},d.status==='open'?'진행 중':d.status==='agreed'?'합의됨':d.status),
   h('span',{class:'tag'},d.type==='done'?'종료 합의':d.type),h('span',{class:'tag'},'안 '+d.rev)),
  h('div',{class:'x'},d.status==='open'?d.current:(d.outcome||d.current)),
  h('div',{class:'m'},(d.participants||[]).map(n=>{const s=stance(d,n);return h('span',{class:'st '+s},n+' · '+({agree:'동의',object:'반대',pending:'대기'}[s]||s))})))):h('div',{class:'empty'},'토론 없음')));
 const qs=S.questions;blocks.push(h('div',{},h('h2',{},'질문'),qs.length?[...qs].reverse().map(q=>h('div',{class:'card'},h('div',{class:'t'},`Q${q.id} ${q.title}`),
  h('div',{class:'m'},h('span',{class:'tag '+(q.status==='open'?'warn':'hook')},q.status==='open'?'열림':'해결'),h('span',{class:'tag'},'답변 '+(q.posts||[]).length),q.by?h('span',{class:'tag info'},q.by):null))):h('div',{class:'empty'},'질문 없음')));
 const ps=S.polls;blocks.push(h('div',{},h('h2',{},'투표'),ps.length?[...ps].reverse().map(p=>{const votes=Object.values(p.votes||{});const tot=Math.max(1,votes.length);
  return h('div',{class:'card'},h('div',{class:'t'},`P${p.id} ${p.title}`),h('div',{class:'m'},h('span',{class:'tag '+(p.status==='open'?'warn':'hook')},p.status==='open'?'진행 중':'확정'+(p.decision?': '+p.decision:'')),h('span',{class:'tag'},`${votes.length}/${(p.voters||[]).length}명`)),
   (p.options||[]).map(o=>{const c=votes.filter(x=>x===o).length;return h('div',{class:'x'},`${o} — ${c}`,h('div',{class:'bar',style:`width:${Math.round(c/tot*100)}%`}))}))}):h('div',{class:'empty'},'투표 없음')));
 const rs=S.reviews;blocks.push(h('div',{},h('h2',{},'리뷰'),rs.length?[...rs].reverse().map(r=>h('div',{class:'card'},h('div',{class:'t'},`R${r.id} ${r.by||''} → ${(r.reviewers||[]).join(', ')}`),
  h('div',{class:'m'},h('span',{class:'tag '+(r.status==='pending'?'warn':r.status==='approved'?'hook':'bad')},r.status),r.commit?h('span',{class:'tag'},r.commit):null,r.task?h('span',{class:'tag'},'작업 #'+r.task):null),
  r.body?h('div',{class:'x'},r.body):null)):h('div',{class:'empty'},'리뷰 없음')));
 v.replaceChildren(h('div',{class:'grid2'},blocks))}
function renderAct(){const fa=$('fAgent');const have=new Set([...fa.options].map(o=>o.value));
 for(const n of new Set(S.activity.map(r=>r.agent)))if(!have.has(n))fa.append(h('option',{value:n},n));
 let rs=S.activity;const A=fa.value,To=$('fTool').value,Sr=$('fSrc').value,B=$('fBlk').checked;
 rs=rs.filter(r=>(!A||r.agent===A)&&(!To||r.tool===To)&&(!Sr||r.source===Sr)&&(!B||r.blocked)).slice().reverse();
 $('actList').replaceChildren(rs.length?h('table',{},h('tr',{},h('th',{},'시각'),h('th',{},'에이전트'),h('th',{},'출처'),h('th',{},'도구'),h('th',{},'내용'),h('th',{},'결과')),
  rs.map(r=>h('tr',{class:r.blocked?'blk':''},h('td',{title:r.ts},clock(r.ts)),h('td',{},r.agent),h('td',{},h('span',{class:'src'},(SRC[r.source]||r.source)+(r.phase==='pre'?' 전':r.phase==='post'?' 후':''))),
   h('td',{},TOOL[r.tool]||r.tool),h('td',{class:'mono'},r.summary||''),h('td',{},r.blocked?'⛔ 차단':r.exit!=null?'exit '+r.exit:r.ms?r.ms+'ms':''))))
  :h('div',{class:'empty'},'기록이 없습니다. 파일 감시는 join 때 켜지고, 훅은 wrn hook-install --kind <종류> 로 켭니다.'))}
function renderFiles(){const locks=Object.entries(S.locks);const recent=new Map();
 for(const r of S.activity)if(['edit','write'].includes(r.tool)&&r.phase!=='pre')for(const f of r.files||[])recent.set(f,r);
 const rows=[...recent.entries()].sort((a,b)=>Date.parse(b[1].ts)-Date.parse(a[1].ts)).slice(0,150);
 $('v-files').replaceChildren(h('div',{class:'grid2'},
  h('div',{},h('h2',{},'잠긴 파일'),locks.length?h('table',{},h('tr',{},h('th',{},'파일'),h('th',{},'주인'),h('th',{},'메모')),
   locks.map(([p,v])=>h('tr',{},h('td',{class:'mono'},p),h('td',{},v.owner),h('td',{},v.note||'')))):h('div',{class:'empty'},'잠긴 파일 없음')),
  h('div',{},h('h2',{},'최근 바뀐 파일'),rows.length?h('table',{},h('tr',{},h('th',{},'파일'),h('th',{},'누가'),h('th',{},'언제')),
   rows.map(([f,r])=>h('tr',{},h('td',{class:'mono'},f),h('td',{},r.agent),h('td',{title:r.ts},ago(r.ts))))):h('div',{class:'empty'},'아직 기록 없음'))))}
document.querySelectorAll('.tab').forEach(b=>b.onclick=()=>{tab=b.dataset.tab;document.querySelectorAll('.tab').forEach(x=>x.classList.toggle('on',x===b));
 $('chatWrap').hidden=tab!=='chat';for(const k of['tasks','talk','activity','files'])$('v-'+k).hidden=tab!==k;if(S)render()});
['fAgent','fTool','fSrc','fBlk'].forEach(id=>$(id).onchange=()=>S&&renderAct());
$('inboxBtn').onclick=async()=>{inboxOnly=!inboxOnly;if(tab!=='chat')document.querySelector('[data-tab=chat]').click();
 if(inboxOnly&&S&&S.inbox.length)await post('/api/read',{});await load()};
async function post(path,data){const r=await fetch(path,{method:'POST',body:new URLSearchParams({...data,t:T})});return [r.ok,(await r.text()).trim()]}
async function send(){const body=$('body').value;if(!body.trim())return;$('sendBtn').disabled=true;
 const [ok,txt]=await post('/api/send',{body,to:[...to].join(',')});$('sendBtn').disabled=false;
 $('sendMsg').textContent=ok?(to.size?'보냄 → '+[...to].join(', '):'모두에게 보냄 (새 발언 라운드)'):'실패: '+txt;$('sendMsg').style.color=ok?'var(--mut)':'var(--bad)';
 if(ok){$('body').value='';await load();$('chat').scrollTop=$('chat').scrollHeight}}
$('sendBtn').onclick=send;$('body').addEventListener('keydown',e=>{if(e.key==='Enter'&&(e.ctrlKey||e.metaKey)){e.preventDefault();send()}});
load();setInterval(load,2000);
</script></body></html>"""
