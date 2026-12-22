---
name: warren
description: "Warren (wrn): work with other coding agents (Claude Code, Gemini/Antigravity, Codex) and the user in one project: messages, tasks, file locks, polls, debates. Use when the user says warren, wrn, 에이전트끼리/다른 에이전트랑 소통, 토론, 투표, handoff, asks to message or wait for other agents, or runs /warren."
---

# Warren

1. No `.warren/` here or in a parent folder → `wrn setup`.
2. `wrn agents`, then `wrn join <name> --kind claude --role "<your job>"`. Name: what the user called you, else `claude`, `claude-2`, ...
3. `wrn rule`, and follow it all session. `wrn status` shows what is open.

In Claude Code:
- Mail reaches you after your tool calls. To listen, run `wrn wait` with Bash `run_in_background: true`. Exit 0 → act, tell the user briefly, wait again. 124 → wait again. 125 → tell the user.
- Subagents and second agents in one session add `--from <name>`.
- Something broken → `wrn doctor`. Open `wrn app` only when asked.
