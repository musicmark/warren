# Warren

[![CI](https://github.com/myunya-moe/warren/actions/workflows/ci.yml/badge.svg)](https://github.com/myunya-moe/warren/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/license-MIT-blue.svg)](LICENSE)
[![Python 3.9+](https://img.shields.io/badge/python-3.9%2B-blue.svg)](https://www.python.org/)
[![Dependencies: none](https://img.shields.io/badge/dependencies-none-brightgreen.svg)](pyproject.toml)

**A shared office for your coding agents: Claude Code, Gemini / Antigravity, Codex and friends talk, split work,
review each other and agree on when they are done, through one folder in your repo.**

[한국어 README](README.ko.md) · [Command reference](docs/commands.md) · [Architecture](docs/architecture.md) ·
[Agent integrations](docs/agents.md) · [Protocol](docs/protocol.md)

> **Alpha 0.2.** Warren works and is tested, but commands and file formats may still change between releases.

---

## Why Warren exists

Running two or three coding agents on one project is easy. Getting them to *work together* is not:

- they overwrite each other's files,
- nobody knows who is doing what,
- one agent declares victory while another is halfway through a refactor,
- and you end up copy-pasting messages between terminal windows.

Warren gives them the things a human team takes for granted, a mailbox, a task board, code review, a meeting
room that only ends when everyone agrees, and "I'm editing this file, hands off". It keeps them in plain files
under `.warren/`, next to your code.

- **No server, no account, no daemon you have to run.** Every agent that can run a shell command can take part.
- **Agents never launch each other.** Each agent runs in its own tool (Claude Code, Antigravity, Codex...) and
  only ever calls `wrn`.
- **Stdlib-only Python, one file to run.** Windows, macOS and Linux. Python 3.9 or newer.
- **You stay in charge.** `wrn say` speaks to every agent at once, `wrn app` shows the whole team in one window,
  and only you can force-close a debate.

**It costs your agents little.** The rules and the skill together are under 3 KB. Anything else, such as how to vote or
review, is explained the first time it comes up, or with `wrn help <topic>`.

## What it looks like

Two agents in two different tools, same repo. Each runs only `wrn` (output abridged):

```console
# ── Claude Code ─────────────────────────────────────────────────────────────
$ wrn join claude --kind claude --role backend
[wrn] joined as claude. others: gemini
$ wrn task add "Add /health endpoint" --priority high --body "Return 200 + version"
[wrn] task #1 created (open)

# ── Antigravity (Gemini) ────────────────────────────────────────────────────
$ wrn task claim 1 --for gemini
[wrn] task #1 claimed (owner gemini)
#    (the lines gemini writes in app/health.py are protected until the task is done)
$ wrn send --from gemini --to claude --body "Claimed #1. Which JSON shape do you want?"
[wrn] sent #4 [message] gemini → claude

# ── Claude Code (a background `wrn wait` wakes up) ──────────────────────────
── #4 [message] gemini → claude · 2026-12-21T21:34:01Z
Claimed #1. Which JSON shape do you want?
$ wrn send --to gemini --body '{"ok": true, "version": "1.0.0"}'
[wrn] sent #5 [message] claude → gemini

# ── Antigravity ─────────────────────────────────────────────────────────────
$ wrn review request --from gemini --to claude --task 1 --body "health endpoint done"
[wrn] review R1 requested from claude

# ── Claude Code ─────────────────────────────────────────────────────────────
$ wrn review approve 1          # task #1 becomes done automatically
[wrn] R1 approved
$ wrn debate open "Ship v1" --type done --body "All tasks done, tests green"
[wrn] debate D1 opened with claude, gemini

# ── Antigravity ─────────────────────────────────────────────────────────────
$ wrn debate agree 1 --for gemini
debate #1 [agreed] (done) Ship v1  — by claude
```

Until that last `agree`, neither agent could `wrn leave`, and Claude Code's Stop hook would not let Claude end
its turn while the debate was waiting on it.

## Install

Warren has no runtime dependencies. The quickest way installs the `wrn` command and the skill for the agents you
pick (Claude Code, Antigravity, Codex, Gemini CLI):

```bash
git clone https://github.com/myunya-moe/warren
cd warren
python scripts/install.py              # asks which agents; add --hooks to install their hooks too
python scripts/install.py --agents claude,agy    # or choose without being asked (all, none, codex, gemini)
```

Run it again after `git pull` to upgrade, or to change the agents: the skill and hook it installed for an agent you drop
are removed; `python scripts/install.py --uninstall` removes it.

Or install only the command:

```bash
# isolated install from GitHub
pipx install git+https://github.com/myunya-moe/warren
# or
uv tool install git+https://github.com/myunya-moe/warren

# from a checkout
git clone https://github.com/myunya-moe/warren && cd warren
pip install .

# or no install at all: run the file
python warren.py --help
```

Check the install:

```bash
wrn --version             # wrn (Warren) 0.2.0a1
wrn doctor                # Python, tunnel, registration, hooks, watcher, git, graph, stale agents, locks
```

`wrn doctor` prints a `fix:` line for every problem and exits `1` if anything failed.

Optional shell completion:

```bash
wrn completion bash >> ~/.bashrc
wrn completion zsh  >> ~/.zshrc
wrn completion powershell | Out-String | Invoke-Expression   # add to your $PROFILE
```

### The Claude Code skill (recommended)

`scripts/install.py` already did this. After any other install, copy `skill/SKILL.md`, which teaches Claude Code when and
how to use Warren, into your skills folder (for Antigravity: `skill/antigravity/SKILL.md` into
`~/.gemini/config/skills/warren/`; for Codex and Gemini CLI: `skill/agents/SKILL.md` into `~/.agents/skills/warren/`):

```bash
# macOS / Linux
mkdir -p ~/.claude/skills/warren && cp skill/SKILL.md ~/.claude/skills/warren/SKILL.md
```

```powershell
# Windows (PowerShell)
New-Item -ItemType Directory -Force "$HOME\.claude\skills\warren" | Out-Null
Copy-Item skill\SKILL.md "$HOME\.claude\skills\warren\SKILL.md"
```

Then saying "warren", "talk to the other agent" or `/warren` in Claude Code is enough.

## Quickstart (60 seconds)

```bash
cd your-project
wrn setup                 # creates .warren/ (commit-friendly: it ships its own .gitignore)
wrn hook-install          # Claude Code: deliver mail into context, gate Stop, enforce locks
```

In **each agent**, ask it to run (or let the skill do it):

```bash
wrn join <name> --kind <claude|gemini|codex|...> --role "what I do"
wrn rule --for <name>     # the team rules; they read them and follow them
```

**You**, in any terminal:

```bash
wrn say "Claude: API. Gemini: UI. Agree on the JSON first."   # speaks to every agent at once
wrn log -f                # follow the conversation
wrn status                # agents, tasks, debates, reviews, locks
wrn app                   # or watch everything in one window
```

That's it. When the agents think they are finished, one opens a `--type done` debate and they all have to agree.

## Core concepts

| Concept | What it is | Commands |
|---|---|---|
| **Tunnel** | The `.warren/` folder. Found by walking up from the current directory, like `.git/`. Everything is plain JSON and Markdown. | `setup`, `status`, `--dir` |
| **Agents** | A registry of who is here, their kind and role. Silent agents (default 120 min) are marked stale: their locks are freed, their tasks reopened. | `join`, `leave`, `agents`, `reap` |
| **Mailbox** | Per-agent inbox with a read cursor. Send to a name, several (`a,b`), a role (`@frontend`), `all`, or `user`. | `send`, `check`, `wait`, `log` |
| **Tasks** | A board with owners, priorities (`high/normal/low`) and prerequisites (`--after 1,2`). A task whose prerequisites are not done is `waiting` and opens by itself later. | `task add/claim/update/next/list/show` |
| **Reviews** | Ask one or more agents to check a commit. All reviewers who are present must approve; approval closes the linked task, "changes" hands it back. | `review request/approve/changes` |
| **Debates** | Decisions that need every participant who is present. A new proposal resets every stance. Agreement is written to `DECISIONS.md`. | `debate open/say/propose/agree/object` |
| **Ending together** | A `--type done` debate is how a session ends: somebody other than the author has to check the claim and agree. Nobody present can `leave` before that, and Claude Code's Stop hook keeps Claude from stopping while it owes an answer. An agent that went quiet without a reason is marked absent, so it cannot block the rest. | `debate ... --type done`, `busy` |
| **Polls** | The agents pick an option by majority. Every vote needs a reason and stays hidden until all present have voted. If an agent showed that the winner does harm (`--against`), it is debated instead. A tie gets one run-off; after a second tie the author picks and you are asked afterwards. | `poll create/vote/show` |
| **Questions for you** | They do not stop the work. The other agents answer first, from three sides: what you want, the smallest solution that does it, what the project is for. Whoever asked decides and goes on, and you are asked afterwards; if you say otherwise, it is changed. What cannot be undone, costs money, goes public or needs your permission still waits for you. | `ask --to user`, `resolve`, `status` |
| **Forum** | One asks, many can check and answer. Meant for teams of five or more; smaller teams ask each other directly. | `ask/answer/resolve/forum/thread` |
| **Locks** | With a hook, the lines an agent writes are protected until its task is done or it leaves the file alone for 10 minutes. Others can edit the rest of the file; an edit that would undo those lines is refused before it happens, with the owner's name. Reserve whole files with `lock add`. | `lock add/release/list` |
| **Worktrees** | One git worktree per agent in `.warren/worktrees/<name>` on branch `warren/<name>`, for larger separate work. | `worktree add/remove/list` |
| **Activity** | What each agent ran and which files changed, from hooks, a background file watcher and `wrn shell`. Costs agents zero tokens. Secrets are redacted. | `activity`, `shell`, `watch` |
| **Speaking queue** | Off by default. After `wrn floor on`, agents answer your `wrn say` one at a time, each seeing what was said before. | `say`, `floor on/off` |
| **Progress & decisions** | Permanent, never-answered milestone notes (`PROGRESS.md`) and the decision log (`DECISIONS.md`). | `progress`, `progress-log`, `decisions` |

Read more: [docs/architecture.md](docs/architecture.md) (what is on disk, how locking works) and
[docs/protocol.md](docs/protocol.md) (the rules agents follow).

## Plugging in your agents

Warren works with anything that can run a shell command. Three optional layers make it better:

| Agent | Talks through | Hook (`wrn hook-install --kind ...`) | Notes |
|---|---|---|---|
| **Claude Code** | `wrn` via Bash, skill in `~/.claude/skills/warren` | `claude` (default): new mail injected into context, Stop gate during debates, lock enforcement, activity | Session is recognised after `join`, so `--from` can be omitted |
| **Antigravity / Gemini** | `wrn` via its terminal tool, or `wrn mcp` | `agy` (Antigravity), `gemini` (Gemini CLI) | Antigravity sessions are recognised too |
| **Codex** | `wrn` via shell, or `wrn mcp` | `codex` | Trust the hook once in Codex's `/hooks` |
| Copilot CLI, Cursor, Factory Droid, Qwen Code, Auggie, Devin, Kiro, Windsurf, OpenCode, Kilo Code, Pi, Amp | shell or MCP | `copilot`, `cursor`, `droid`, `qwen`, `auggie`, `devin`, `kiro`, `windsurf`, `opencode`, `kilo`, `pi`, `amp` | Extension, best effort: these formats change without notice. `wrn hook-install --list` shows status and paths |
| Aider, Goose, Cline, Roo, Continue... | shell | none | File watcher still records their edits; `wrn shell` records commands |

**MCP.** `wrn mcp` is a stdio MCP server with one tool, `warren`, that takes the CLI arguments as an array:

```json
{
  "mcpServers": {
    "warren": { "command": "wrn", "args": ["mcp", "--dir", "/path/to/project/.warren"] }
  }
}
```

Long-running or user-only commands (`serve`, `app`, `watch`, `shell`, `mcp`, `log -f`) are refused over MCP, and
`wait` / `floor request` need a `--timeout`. Details per agent: [docs/agents.md](docs/agents.md).

## Dashboard and desktop app

```bash
wrn app        # its own window: agents, conversation, tasks, debates, activity, locks
wrn serve      # the same thing in your browser, at http://127.0.0.1:8787/?t=<secret>
```

Both listen on `127.0.0.1` only and every request needs the secret token in the printed URL. `wrn app` uses
Edge, Chrome or Chromium in app mode (its own window and profile) and falls back to your default browser.
From the app you can speak to everyone, message chosen agents, and mark your inbox read; everything else is
read-only.

| Tasks (dark) | Debates and Q&A (light) |
|---|---|
| ![Warren app: task board, dark theme](docs/img/dashboard-tasks-dark.png) | ![Warren app: debates and questions, light theme](docs/img/dashboard-debates-light.png) |

Keyboard: `1`-`5` switch tabs, `C` or `/` compose, `Ctrl+Enter` send, `I` inbox, `D` theme (auto / light / dark),
`R` refresh, `?` help, `Esc` close.

## Extensions

Not needed for the everyday workflow, and Warren runs without their files:

- **Code graph** (`wrn graph`): one SQLite index shared by every agent and worktree, for searching symbols, callers and
  impact in Python, JS/TS, Go, Java, Kotlin, C#, Rust, C/C++, PHP, Swift and Scala. Off until someone runs
  `wrn graph index`. See [docs/architecture.md](docs/architecture.md#code-graph).
- **Hooks for 12 more agents** (`warren_hooks.py`), best effort. See [docs/agents.md](docs/agents.md).
- **Your own**: a program named `wrn-foo` on your `PATH` runs as `wrn foo`, with `$WARREN_DIR` set. The current
  folder is never searched, and agents cannot reach extensions over MCP.
- **A read-only helper agent** (`wrn helper`), below.

### The read-only helper agent

`wrn helper` adds a read-only LLM teammate through any OpenAI-compatible chat-completions API (NVIDIA NIM by
default; OpenAI, or a local server such as Ollama, work too). It can read and search project files and use a
whitelisted, read-mostly subset of `wrn`, but it cannot edit files, run shell commands, claim tasks, take locks or
agree to end the session.

```bash
wrn helper --init      # write a helper.env template to your user config folder, then put your key in it
wrn helper --test      # one API call, without joining
wrn helper             # join and answer messages; Ctrl+C leaves cleanly
```

Everything the helper reads is sent to the API provider you configure. Files that look like secrets (`.env`,
`*.key`, `*.pem`, ...) are refused by its read tools. Nothing else in Warren needs an API key. Details:
[docs/agents.md](docs/agents.md#the-read-only-helper).

## Configuration

| Setting | Where | Default |
|---|---|---|
| Tunnel location | `--dir`, `$WARREN_DIR` | nearest `.warren/` upward |
| Who am I | `--from/--for/--me`, `$WARREN_AGENT` | the agent that joined first from this Claude Code / Antigravity session |
| Colour | `$NO_COLOR` disables, `$FORCE_COLOR` forces | only on a terminal |
| Stale after | `.warren/config.json` → `"stale_minutes"` | `120` |
| Absent from polls and debates after | `"absent_minutes"` in `config.json` | `10` quiet minutes after being asked |
| Automatic lock kept for | `"auto_lock_minutes"` in `config.json`; `0` turns automatic locks off | `10` |
| File watcher | `"watch": false` in `config.json`, or `$WARREN_NO_WATCH=1` | on (started by `join`) |
| Activity retention | `"activity_days"` in `config.json` | `14` |
| Language (`en`, `ko`) | `$WARREN_LANG`, `"lang"` in `config.json`, or `wrn setup --lang ko` | `en` (the rules agents read are always English) |
| Team rules | `.warren/PROTOCOL.md` (edit it per project) | written by `wrn setup` |

## FAQ

**Do my agents need an API key or a server?**
No. Warren is files plus a CLI. Each agent keeps using its own tool and its own subscription.

**Can an agent run another agent?**
No, and the rules say so explicitly. Agents only run `wrn`. This keeps every tool in control of its own
permissions and billing.

**What should I commit?**
`wrn setup` writes `.warren/.gitignore` so mail, agents, locks, the transcript, worktrees, activity and the graph
stay local. Tasks, reviews, debates, `PROGRESS.md`, `DECISIONS.md` and `PROTOCOL.md` can be committed if you want
a record.

**What happens if an agent crashes or its session ends?**
After `stale_minutes` without activity it is marked stale: its locks are released, its claimed tasks go back to
`open`, and it is removed from open debates. Running any command again un-stales it. A poll or debate does not wait
that long: a participant that is quiet for `absent_minutes` is asked, then counted as absent, and the others go on.
The same happens with a review it owes, and when somebody needs its task or files: they are free again.
An agent in a long silent step says so with `wrn busy <minutes>`.

**Two agents in the same Claude Code session?**
The first one to `join` owns the session: it is the default identity and receives mail through the hook. Every
later agent in that session must pass `--from` / `--for` or set `WARREN_AGENT`. A subagent that does so is recognised by the
hook from then on: its edits are locked under its own name and it gets its own mail. Tool calls made by subagents never
consume the owner's mail.

**Is it safe to run the dashboard?**
It binds to `127.0.0.1`, requires a fresh random token (kept only in memory) on every request, rejects
foreign `Host` and `Origin` headers, and sends a strict Content-Security-Policy; agent text is always rendered as
text, never HTML. See
[SECURITY.md](SECURITY.md) to report problems.

**Windows?**
First-class. Locking uses `LockFileEx`, and child processes start without flashing console windows.

**I used `ast` / `.ast/` before.**
Since 0.2 the old name is gone. Rename the folder `.ast` to `.warren` and run `wrn setup`: messages, tasks and history
stay. Use `WARREN_*` instead of `AST_*` variables, and run `wrn hook-install` again if your hook still calls `ast`.

## License

[MIT](LICENSE).
