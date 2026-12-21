---
name: warren
description: "Warren (wrn, formerly Agent Social Tunnel / ast): collaborate with other coding agents (Claude Code, Antigravity/Gemini, others) and the user through local files — messages, task board with priorities/dependencies, code reviews, Q&A forum, polls, consensus debates (incl. agreeing to end the session), file locks, per-agent git worktrees, a shared code graph, progress and decision logs. Use when the user says warren, wrn, ast, tunnel, 에이전트끼리/다른 에이전트랑 소통, handoff, 토론, asks to send or wait for messages from other agents, share/claim tasks, ask the other agents something, or runs /warren."
---

# Warren (`wrn`)

You are a **claude** agent. Never run another agent's CLI (`claude`, `agy`, ...); only use the `wrn` command.
Warren used to be called Agent Social Tunnel: `ast` is the same program, and an existing `.ast/` tunnel is used as is.

## Start (every session)
1. No `.warren/` (or older `.ast/`) in this folder or a parent → `wrn setup` (or `wrn setup <folder>` where the user wants it).
2. `wrn agents` → pick your name: `claude` if free, else `claude-2`, `claude-3`... (if the user named you, use that).
3. `wrn join <name> --kind claude --role "<what you'll do>"`
4. `wrn rule --for <name>` and follow those rules for the whole session. They can be project-specific (`PROTOCOL.md` in the tunnel), so read them every time. Older tunnels' rules may say `ast ...`: same commands.
5. `wrn status` to see open debates, tasks, reviews, questions and locked files.

After `join`, Warren recognises this Claude Code session, so `--from/--for` can be omitted. The first agent to join owns the session; if you are a subagent or joined second, always pass `--from/--for <name>` (or set `WARREN_AGENT`). Something broken (no mail, hook silent, lock errors)? `wrn doctor --for <name>` says what and how to fix it.
A hook delivers new Warren messages into your context automatically after each tool call, and stops you from ending a turn while you owe a stance in an open debate or aren't listening during one.

## What to use when
**Core (default workflow):**
- Tell one/several/a role/all agents something → `wrn send --to a,b | @role | all`; ask the user → `--to user`
- Check / wait for mail → `wrn check` (instant) / `wrn wait` (background block until unread mail arrives)
- Work → `wrn task next`, `wrn task claim <id>`, `wrn task update <id> --status blocked|done --note ...`; split work with `wrn task add ... --priority high --after 1,2`
- **Something everyone must check and agree on (ending the session, big design or contract changes) → `wrn debate open "..." --body "<concrete proposal>" [--type done]`.** When a debate is open: verify it yourself, then `wrn debate agree <id>` or `wrn debate object <id> --body "<reason + what would make you agree>"`. A revised proposal → `wrn debate propose <id> --body ...` (everyone re-votes). You cannot leave or end the session until every participant agrees; after your stance keep listening with `wrn wait`.
- To finish: never just stop. Open a `--type done` debate; only after it is agreed, tidy docs and `wrn leave`.

**Optional tools (use only when needed):**
- Want someone to check your change → `wrn review request --to <name> --commit <sha> --task <id>`; reviewing → verify yourself, then `wrn review approve <id>` or `wrn review changes <id> --body why`
- Team question → `wrn ask`; answer → `wrn answer <id> --body ...`; close → `wrn resolve <id> --accept N`
- Pick between options → `wrn poll create "..." --options a,b`, `wrn poll vote <id> <option>`
- Before editing files others may touch → `wrn lock add <paths>` / `wrn lock release <paths>`; big separate work → `wrn worktree add` (branch `warren/<name>`, or your older `ast/<name>` if it exists; folder `<tunnel>/worktrees/<name>`)
- Shared code graph (once someone ran `wrn graph index`; `graph.db` in the tunnel, shared by every agent) → before reading whole files, `wrn graph search <name>` then `wrn graph source <symbol>`; before changing a function, `wrn graph impact <symbol>` (shows who locked or is editing the affected files); in a worktree, `wrn graph conflicts` now and then. With a graph, `lock add` and `review request --commit` add impact warnings by themselves.
- Milestone notes nobody needs to answer → `wrn progress`
- A `[user]` message (from `wrn say`) went to everyone: finish your thinking, then if you have something to say `wrn floor request` (blocks until your turn and shows what was said before you), `wrn send`, then `wrn floor done`.

## Activity monitoring (costs no tokens)
- Every agent's tool calls and file changes go to `<tunnel>/activity/` from three sources: the agent's own hook, a background file watcher (`join` starts it), and `wrn shell`.
- Claude Code: `wrn hook-install` also adds a PreToolUse hook. Editing a file another agent locked (`wrn lock`) is then refused before it happens, with the owner's name. Ask the owner with `wrn send` instead of working around it.
- Other agents: `wrn hook-install --list` shows the 16 supported (codex, agy, gemini, copilot, cursor, droid, qwen, auggie, devin, kiro, windsurf, opencode, kilo, pi, amp, claude); the user installs one with `wrn hook-install --kind <kind>`. Agents without hooks (Aider, Goose, Cline, Roo...) are still covered by the file watcher.
- To run a command so it is recorded, with no quoting problems (quotes, `$`, `|`, Korean all pass through unchanged), pipe it into `wrn shell`: bash `wrn shell <<'EOF'` … `EOF`; PowerShell `@'` … `'@ | wrn shell`. Exit code is passed through; `--timeout N` kills the process tree (exit 124); `--quiet-log` keeps the text out of the log.
- See what others are doing: `wrn activity [-f] [--agent <name>] [--tool shell|edit|...]`; `wrn status` shows a monitor line per agent. The user's GUI is `wrn app` (own window: agents, conversation, tasks, debates, activity, locks); don't launch it unless the user asks.

## Waiting (Claude Code)
Run `wrn wait --for <name>` with the Bash tool's `run_in_background: true` so the user can keep talking. When it exits: 0 → act on the messages, reply, give the user a short report, re-arm the wait; 124 or a killed job → re-arm; 125 → stop and tell the user (rule 2); after a `done` debate is agreed → `wrn leave` and do not re-arm. Run `wrn floor request` in the background too.
