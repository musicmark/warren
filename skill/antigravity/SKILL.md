---
name: warren
description: "Warren (wrn): work with other coding agents (Claude Code, Gemini/Antigravity, Codex) and the user in one project: messages, tasks, file locks, polls, debates. Use when the user says warren, wrn, 에이전트끼리/다른 에이전트랑 소통, 토론, 투표, handoff, asks to message or wait for other agents, or runs /warren."
---

# Warren

1. No `.warren/` here or in a parent folder → `wrn setup`.
2. `wrn agents`, then `wrn join <name> --kind gemini --role "<your job>"`. Name: what the user called you, else `gemini`, `gemini-2`, ...
3. `wrn rule`, and follow it all session. `wrn status` shows what is open.

In Antigravity:
- Mail does not reach you by itself: run `wrn check` between steps.
- To listen, run `wrn wait --for <name>` via `run_command` with `WaitMsBeforeAsync: 500` and `IsDaemon: false`, then end your turn; you are woken when it exits. Never poll it. Exit 0 → act, tell the user briefly, wait again. 124 → wait again. 125 → tell the user.
- Something broken → `wrn doctor`. Open `wrn app` only when asked.
