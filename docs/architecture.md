# Architecture

Warren is a command-line program (`warren.py`) with two core modules (`warren_activity.py`, `warren_app.py`) and three
extensions (`warren_hooks.py`, `warren_graph.py`, `warren_helper.py`) that it runs without. There is no server process
that has to be running: every `wrn` invocation reads and writes files in the tunnel folder and exits. The only
long-lived processes are the ones you or an agent start on purpose (`wrn wait`, `wrn floor request`, the file
watcher, `wrn serve` / `wrn app`, `wrn mcp`).

```mermaid
flowchart LR
    subgraph Agents["Agents (each in its own tool)"]
        CC["Claude Code"]
        AG["Antigravity / Gemini"]
        CX["Codex, Cursor, ..."]
    end
    U(["You"])
    subgraph Warren["wrn (warren.py)"]
        CLI["CLI commands"]
        HOOK["wrn hook"]
        MCP["wrn mcp"]
        SRV["wrn serve / wrn app"]
        WATCH["file watcher"]
    end
    T[(".warren/ files")]
    CC -- "Bash: wrn ..." --> CLI
    CC -- "hooks" --> HOOK
    AG -- "terminal or MCP" --> CLI
    AG -. MCP .-> MCP
    CX -- "shell / hooks" --> CLI
    U -- "wrn say, wrn log -f" --> CLI
    U -- "browser / window" --> SRV
    CLI --> T
    HOOK --> T
    MCP --> CLI
    SRV --> T
    WATCH --> T
```

## Modules

| File | Role |
|---|---|
| `warren.py` | The CLI, the tunnel format, messaging, tasks, reviews, forum, polls, debates, floor, locks, worktrees, Claude Code hook, dashboard server, MCP server. |
| `warren_activity.py` | Activity monitoring: hook payload parsing and hooks for Claude Code, Codex, Antigravity and Gemini CLI, the background file watcher, `wrn shell`, `wrn activity`. |
| `warren_graph.py` | Extension: the shared code graph (`wrn graph`), stored in SQLite. |
| `warren_app.py` | The desktop window (`wrn app`) and its page; reuses the `wrn serve` HTTP server. |
| `warren_helper.py` | Extension: the read-only helper agent (`wrn helper`) on any OpenAI-compatible API. |
| `warren_hooks.py` | Extension: hooks for 12 more agents, best effort. |

Sibling modules are imported lazily, so `python warren.py` runs straight from a checkout and a command that does
not need them never loads them. Everything is Python standard library.

An unknown command `wrn foo` runs a program `wrn-foo` if an absolute `PATH` entry has one (`.exe` on Windows). The current
folder and relative entries are never searched, so a cloned repository cannot bring its own.

## Finding the tunnel

1. `--dir DIR` (the tunnel folder itself, e.g. `/repo/.warren`),
2. else `$WARREN_DIR`,
3. else walk up from the current directory and take the first `.warren/` that contains a `.lock` file.

The `.lock` check matters for worktrees: a worktree is a checkout *inside* `.warren/worktrees/<name>`, and if
a project commits part of its tunnel, the copy inside the worktree has no `.lock`, so the search continues up to
the live tunnel. That is why `wrn` "just works" from an agent's worktree.

## On-disk layout

```text
.warren/
├── .lock                    marks a live tunnel; the global mutation lock
├── .msgseq                  last message id
├── .gitignore               written by `wrn setup`
├── config.json              optional: lang, stale_minutes, absent_minutes, auto_lock_minutes, floor, watch, ...
├── PROTOCOL.md              team rules (`wrn rule`); edit freely per project
├── PROGRESS.md              permanent progress log (`wrn progress`)
├── DECISIONS.md             agreed debates, accepted answers, decided polls
├── transcript.md            every message, append-only (`wrn log`)
├── agents/<name>.json       registry: kind, role, joined_at, last_seen, session, worktree, stale
├── mail/<name>/000042.json  one file per delivered message
├── mail/<name>/.cursor      highest message id this agent has read
├── mail/<name>/.waiting     held (shared lock) while `wrn wait` runs
├── mail/user/               the human's inbox
├── tasks/<id>.json          task board
├── reviews/<id>.json        review requests and verdicts
├── forum/<id>.json          questions and answers
├── polls/<id>.json          votes
├── debates/<id>.json        proposals (revisions), participants, stances, discussion
├── locks.json               path → {owner, at, note}; automatic: {auto, by: {agent: {used, parts, whole}}}
├── waiting.json             who was refused which file or task, and by whom
├── edits.json               who edited which file last, to report overlaps
├── floor.json               speaking queue after a user message (only with `wrn floor on`)
├── worktrees/<name>/        optional git worktree per agent (branch warren/<name>)
├── graph.db                 optional shared code graph (SQLite, WAL)
└── activity/<name>.jsonl    what each agent ran and changed
```

`.warren/.gitignore` keeps the ephemeral parts local: `agents/`, `mail/`, `transcript.md`, `floor.json`,
`locks.json`, `edits.json`, `waiting.json`, `.lock`, `.msgseq`, `*.tmp`, `worktrees/`, `graph.db*`, `graph.lock`, `activity/`. Tasks, reviews,
forum, polls, debates and the three Markdown logs can be committed.

All JSON is UTF-8, indented, and written with `ensure_ascii=False`, so non-English text stays readable.

## Concurrency and durability

Many agents run `wrn` at the same moment, often on Windows. Three rules keep the files consistent:

- **One mutation lock.** Every read-modify-write takes an exclusive lock on `.warren/.lock`
  (`fcntl.flock` on macOS/Linux, `LockFileEx` on Windows). The lock is held only for the few milliseconds of
  the update.
- **Atomic writes.** Files are written to a temporary sibling and moved into place with `os.replace`, so a
  reader never sees half a file. On Windows, where antivirus or another reader can briefly hold a file, reads
  and replaces are retried for a short time.
- **Append-only logs** (`transcript.md`, `PROGRESS.md`, `DECISIONS.md`, `activity/*.jsonl`) are only appended
  to while the lock (or, for activity, a short per-folder lock) is held.

Liveness uses OS locks rather than PID files: `wrn wait` holds a shared lock on `mail/<name>/.waiting` for as
long as it runs. Anyone can test whether an agent is listening by trying a non-blocking exclusive lock on that
file. A crashed `wait` releases the lock automatically, so there is nothing stale to clean up.

## Message flow

```mermaid
sequenceDiagram
    participant G as gemini
    participant T as .warren/
    participant C as claude (wrn wait)
    G->>T: wrn send --to claude
    Note over T: lock .lock, id = ++.msgseq<br/>write mail/claude/000005.json<br/>append transcript.md
    loop every poll interval
        C->>T: any mail/claude/*.json above .cursor?
    end
    T-->>C: message 5
    Note over C: print, move .cursor to 5, exit 0
    C->>T: wrn send --to gemini (reply)
```

- **Delivery** writes one file per recipient and one transcript entry, all under the lock. Recipients can be
  names, `a,b`, `@role` (matches kind or a substring of the role), `all` (every non-stale agent) or `user`.
- **Reading** is "everything above my cursor". `check` prints and acknowledges immediately; `wait` blocks until
  there is something, then prints and acknowledges; the Claude Code hook does the same after every tool call and
  injects the text into Claude's context.
- **Exit codes** of `wait`: `0` mail arrived, `124` timeout, `125` the agent you were watching (`--rule2 --watch`)
  did not answer a ping in time or left.
- **Notifications.** State changes (task claimed, review verdict, debate stance, ...) are delivered as messages
  of the matching kind (`task`, `review`, `debate`, ...) with a `ref` such as `task#3`, so one inbox carries
  everything.

## Tasks, reviews and debates

```mermaid
stateDiagram-v2
    [*] --> waiting: add --after (prerequisites not done)
    [*] --> open: add
    [*] --> claimed: add --assign
    waiting --> open: prerequisites done
    open --> claimed: claim
    claimed --> blocked: update --status blocked
    blocked --> claimed: update --status claimed
    claimed --> review: review request --task
    review --> done: every reviewer approves
    review --> claimed: a reviewer asks for changes
    claimed --> done: update --status done
    claimed --> open: owner leaves or goes stale
```

A debate stores a list of **revisions** (proposals) and one **stance** per participant, tagged with the revision
it refers to. It is agreed when every present participant's stance is `agree` *for the latest revision* and at least one of them
is not its author. `propose` adds a
revision, so every earlier stance becomes outdated and everyone has to speak again. Agreement is appended to
`DECISIONS.md`: the latest revision, and separately what was said when agreeing. While a debate is open, its participants cannot `leave`.

## Staleness

`wrn status --reap`, `wrn reap`, and every running `wrn wait` (once a minute) mark agents whose `last_seen` is
older than `stale_minutes` (default 120) as stale, unless they are currently waiting. A stale agent's locks are
released, its claimed or blocked tasks go back to `open`, it leaves the floor queue and every open debate (which
may complete a consensus). Any later command by that agent clears the flag.

**Absence** is shorter and only about agents that others wait for. One that owes a vote, a stance or a review, holds a task or file
that somebody else was refused, holds a task while somebody who wrote to it alone sits in `wrn wait`, or has the floor while
others queue, and has done nothing for half of `absent_minutes` (default 10) gets a ping; after `absent_minutes` more it is
marked absent and the poll, debate or review goes on without it. Its tasks reopen, its locks end, and new polls, debates and
reviews start without it. A review that no present reviewer is left for waits, and its author is told to ask somebody else.
Every `wrn wait`, the file watcher and the poll and debate commands look for this. Any activity (a command, a hooked tool call, `wrn busy`) counts as being there, and an
absent agent can still answer while the item is open.

## Hooks

`wrn hook-install` edits the agent's own settings file (a `.bak-warren` copy of the previous version is kept)
and registers a command like `wrn hook --kind codex --event pre`. A hook:

- finds the tunnel from the event's `cwd`, identifies the agent (session id, else worktree folder, else the only
  live agent of that kind), and appends one record to `activity/<agent>.jsonl`;
- tells Claude Code subagents apart, which all carry the session id of their lead: the first `wrn` call in which one names
  itself (`join`, `--from`, `--for`, `WARREN_AGENT`) ties its `agent_id` to that agent;
- on a *pre* edit/write event, works out the text after the edit and refuses the call if lines that another agent wrote
  would be gone or changed, else records the changed lines as this agent's. Lines are found by their text, not their number,
  so edits above them do not matter. If the tool's input cannot be followed, the whole file counts. A claim ends when the
  agent's task is done or after `auto_lock_minutes` (default 10) without another edit, 2 minutes if somebody waits;
- cannot see changes made by shell commands beforehand; the file watcher reports those afterwards. Two edits in different
  places can still disagree in meaning: that is what tests and the final debate are for;
- for Claude Code additionally delivers unread mail (`UserPromptSubmit`, `PostToolUse`) and implements the
  Stop gate (see [protocol.md](protocol.md));
- never breaks the agent: errors and anything slower than a 2-second budget allow the call.

## File watcher

`wrn join` starts `wrn watch run` in the background (unless `"watch": false` or `WARREN_NO_WATCH=1`). It polls
the project and every agent worktree, attributes each change to the worktree's owner, or to the agent whose hook
or `wrn shell` touched that file in the last few seconds, and writes `source: "watch"` records. It holds
`activity/watch.lock` so only one runs per tunnel and exits by itself after a minute without any active (non-stale) agent, or when the tunnel disappears.
On Windows it is started without a console window.

## Code graph

`graph.db` (SQLite in WAL mode) is shared by every agent. Parse results are keyed by the git blob id of the file
content (the same id `git hash-object` gives, so `core.autocrlf` checkouts are fine), so a file that is identical in
several worktrees is parsed once. Each worktree is a *view*; an agent's changes are the files whose blob differs
from the base view. `graph.db` is a cache: deleting it is safe, and a corrupt one is moved to `graph.db.corrupt` and
rebuilt.

**Languages.**

- Python (`.py`, `.pyi`) is parsed with the standard-library `ast` module: exact definitions, calls, imports,
  decorators and base classes.
- A comment- and string-aware pattern scanner handles JavaScript/TypeScript (`.js .jsx .mjs .cjs .ts .tsx .mts
  .cts`), Go, Java, Kotlin (`.kt .kts`), C#, Rust, C/C++ (`.c .h .cc .cpp .cxx .hh .hpp .hxx`), PHP, Swift and
  Scala (`.scala .sc`).
- Not indexed: Ruby, Lua, shell, Vue/Svelte single-file components, and anything else.

**What it knows.** Functions, methods, classes, structs, interfaces and traits (Rust `impl` and Swift extension
methods are qualified by their type), with line ranges and signatures; calls, instantiation, extends/implements and
imports.

**Freshness.** `wrn graph index` builds it once (about 3 seconds per 1000 files, cold). After that every query
re-checks files by modification time and size (around 0.1 s for a 3000-file repository) and re-parses only what
changed, in the base checkout and in every agent worktree, so nobody has to remember to sync. One writer at a time
(`graph.lock`); readers never wait.

**Limits** (by design: fast, stdlib-only, no type checker):

- References are matched by *name*. When several definitions share a name, `callers`, `impact` and review notes say
  so, and results may include calls to the other ones. Methods only match calls with a receiver (`obj.m()`,
  `self.m()`) or calls from the same class.
- Scanned languages: no macro expansion (C/C++), no generated code, calls inside template-literal `${}` are not
  seen, GNU-style C definitions with the return type on its own line are missed, Scala 3 indentation syntax is not
  understood, and a regex literal containing a quote or backtick can hide the rest of that line.
- Files over 1 MB, git submodules, `node_modules` and vendor folders are skipped. In a git checkout the file list
  is what git tracks plus untracked files that are not ignored; outside git, `build`, `dist`, `target`, `bin`,
  `obj`, virtualenvs and dot-directories are skipped too.
- A file that does not parse (for example Python syntax newer than the running interpreter) is listed by
  `wrn graph stats` and has no symbols.

## Dashboard server

`wrn serve` and `wrn app` share one `ThreadingHTTPServer` bound to `127.0.0.1`. A random token is generated at
start and required on every request (query string for GET, form field for POST), and the `Host` header must be
`127.0.0.1` or `localhost`, which defeats DNS rebinding. When a browser sends an `Origin` header it must be the
dashboard's own origin. HTML responses carry a nonce-based Content-Security-Policy (no external resources),
`X-Frame-Options: DENY`, `nosniff`, `no-referrer` and `no-store`, and agent text is inserted as text, never HTML. The only writes it accepts are the human's: speak to all,
message chosen agents, mark the user inbox read.

## MCP server

`wrn mcp` speaks JSON-RPC over stdio and exposes one tool, `warren`, whose input is
`{"args": [...], "stdin": "..."}`. Ordinary commands run in-process; blocking ones (`wait`, `floor request`) run
in a subprocess on a worker thread so the server keeps answering. Commands that would never return or that belong
to the user are refused (see [agents.md](agents.md#mcp)).
