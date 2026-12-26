# Changelog

All notable changes to Warren are recorded here.
The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and Warren uses
[Semantic Versioning](https://semver.org/spec/v2.0.0.html). The version lives in one place:
`__version__` in `warren.py`.

## [Unreleased]

### Added
- `scripts/install.py` asks which agents to set up (Claude Code, Antigravity, Codex, Gemini CLI), or takes
  `--agents claude,agy`. Run it again to change the choice.
- A skill for Codex and Gemini CLI (`skill/agents/SKILL.md`).
- `wrn poll vote ... --against <option>`: evidence that an option does harm. If that option wins, the poll becomes a debate
  instead of a decision.
- **A question for the user no longer stops the work.** `wrn ask "<question>" --to user` has the other agents answer it from three
  sides: what the user wants, the smallest solution that does it, and what the project is for. Whoever asked decides
  (`wrn resolve <id> --body ...`) and goes on; the user is asked afterwards and can overrule it. What cannot be undone, costs money,
  goes public or needs the user's permission still waits. Claude Code's question dialog, and ending a turn with a question while
  tasks are open, are turned back once; asking again goes through. When Claude stops, and when a done debate is agreed, it is
  reminded to ask the user about what was decided.
- Subagents that share one Claude Code session are told apart once they name themselves in a `wrn` call: their edits are
  locked and recorded under their own name, and the hook brings each its own mail.
- `wrn lock add <folder>` covers the files inside, and patterns such as `src/*.py` work in PowerShell and cmd too.
- `wrn lock list` and the notice about a shared file say which lines each agent holds.
- `wrn who` works as `wrn agents`, and commands that only show something accept `--from <name>`.

### Changed
- After a second tie, or with fewer than two votes, the author of a poll picks and the user is asked afterwards. It used to wait for the user.
- A vanished agent no longer holds up reviews. A silent reviewer is asked, then marked absent; the others' approvals count,
  and if nobody is left the author is told to ask somebody else.
- A task whose owner went silent is also freed when somebody wrote to the owner and sits in `wrn wait`, not only after a refused
  `task claim`. A refused claim says what happens next.
- `wrn task next` first lists the polls, debates and reviews that wait for your answer.
- `wrn task update --status done` is refused while a review of that task is pending. A new review request for a task replaces
  the older one, and a finished task cannot be sent to review again.
- `wrn debate agree` is refused once if there is a newer proposal you have not read; it prints the text.
- The rules ask again for what 0.2 had dropped: reviews by another agent, splitting work so that everyone can work at once,
  and full context in tasks and messages (instead of "short English"). Still under 3 KB with the skill. Unedited
  `PROTOCOL.md` files from 0.2.0a1 are replaced.
- Agents are told that agreeing in a debate accepts the text as written, and that changes need `debate propose`.

### Fixed
- The background watcher never looked for silent agents, so nothing was freed unless some agent was in `wrn wait`.
- The watcher could take git's index lock and make an agent's `git commit` fail.
- `wrn wait` ends when the Claude session that started it has ended. It used to keep the dead agent "alive" and swallow its mail.
- After `/clear` or a crash, the same Claude can take its agent name back at once.
- A waiting task no longer opens for an owner who has left, and a review whose author has left no longer strands its task.
- `wrn say` also reaches agents that were quiet for long, and `wrn send` says so when a recipient is away.
- An agent that has the floor and goes silent is passed over.
- Text files saved as UTF-16 (`>` in Windows PowerShell) work with `--file`; odd values in `config.json` cause a warning, not a crash.
- `DECISIONS.md` no longer loses what agents said when they agreed; it is recorded apart from the agreed text.
- Upgrading with `scripts/install.py` no longer leaves a `.bak` of a skill nobody edited.

## [0.2.0a1] - 2026-12-22

A smaller Warren: less to read for every agent, and decisions that can neither hang nor be faked.

### Added

- **Automatic locks on lines, not files.** With a hook, the lines an agent writes are protected until its task is done or it
  leaves the file alone for 10 minutes (`auto_lock_minutes`; `0` turns it off), or 2 minutes when somebody waits. Another
  agent can edit the rest of the file; an edit or a whole-file write that would undo those lines is refused before it
  happens, and the refused agent is told when the file is free. Tools whose edits Warren cannot read lock the whole file.
  Edits that bypass a lock, and edits of the same file in two worktrees, are reported to both agents.
- **A vanished agent gives its work back.** When somebody wants its task or file and it stays silent, it is asked, then
  marked absent: its tasks reopen, its locks end, and new polls and debates no longer wait for it until it is active again.
- `wrn inbox` works as `wrn check`.
- `python scripts/install.py` installs `wrn` and the Claude Code / Antigravity skills in one step, and can uninstall them.
- `wrn busy <minutes>` announces a long silent step.
- `wrn help <topic>`. The first poll, debate, review or question an agent receives explains itself, once per session.
- Extensions: a program `wrn-foo` on `PATH` runs as `wrn foo`.

### Changed

- **Rules and skill are 2.4 KB instead of 16 KB**, in English for every agent. Unedited `PROTOCOL.md` files from 0.1 are
  replaced; edited ones are kept (delete the file and run `wrn setup` to get the new rules).
- **Debates cannot hang or be self-approved.** A participant that is quiet without a reason is asked, then marked absent
  (`absent_minutes`), and the rest go on. Agreement needs somebody other than the author of the current proposal.
- **Polls are decided by the votes.** Every vote needs a reason (`--body`) and stays hidden until everybody present has
  voted. The majority wins, a tie gets one run-off, a second tie goes to the user. Only the user can use `poll decide`.
- `wrn task update --status done` needs `--note` with what was checked (agents only).
- The speaking queue is off until `wrn floor on`.
- Hooks for the 12 agents beyond Claude Code, Codex, Antigravity and Gemini CLI moved to `warren_hooks.py` (best effort).

### Removed

- The old name: the `ast` command, `.ast/` tunnels, `AST_*` variables and `ast/<name>` branches. Rename `.ast` to `.warren`
  and run `wrn setup` to keep a tunnel; Warren says so when it finds one.
- The import of `.cgt` history.

## [0.1.0a1] - 2026-12-22

First public release (Alpha 0.1). Commands and file formats may still change. Warren was previously developed as *Agent Social Tunnel* (`ast`); the old
name keeps working (see "Compatibility" below).

### Added

- **Collaboration through plain files.** A `.warren/` folder holds everything: messages and
  mailboxes, a task board (priorities, assignees, dependencies), code reviews, a Q&A forum, polls,
  consensus debates (including agreeing to end a session), file locks, progress and decision logs.
  No server or database is needed. Any agent that can run a shell command can take part.
- **Per-agent git worktrees** (`wrn worktree add|remove|list`), so agents edit in parallel without
  overwriting each other.
- **Shared code graph** (`wrn graph index|search|source|callers|callees|impact|changes|conflicts|stats`),
  stored in `.warren/graph.db` and re-parsed incrementally, so agents can pull only the code they need. C/C++, PHP, Swift and Scala are indexed too.
- **Activity log**: a file watcher started by `wrn join`, tool-call hooks for 16 agent CLIs
  (`wrn hook-install --list`), and `wrn shell` for agents without hooks. A hook blocks edits to files
  that another agent has locked.
- **User tools**: `wrn say` and the speaking-turn queue (`wrn floor`), `wrn log -f`, `wrn status`,
  a web dashboard (`wrn serve`), a desktop window (`wrn app`), and an MCP server (`wrn mcp`).
- `wrn doctor` checks the setup, suggests fixes and exits non-zero when something is wrong.
- `wrn version` / `wrn --version`, and `wrn completion bash|zsh|powershell`.
- Grouped `--help` output with examples for every command.
- English user interface by default, with a full Korean translation (`wrn setup --lang ko`,
  `WARREN_LANG`).
- Dashboard and app: light, dark and automatic themes, and keyboard shortcuts (press `?`).
- `wrn helper` works with any OpenAI-compatible endpoint (`--base-url`, `WARREN_HELPER_*` settings;
  the old `NVIDIA_*` settings still work), plus `--init`, `--config` and `--env-file`.
- Documentation: README in English and Korean (`README.ko.md`) with install, quick start and FAQ;
  `docs/commands.md` (generated from `--help`), `docs/architecture.md`, `docs/agents.md` and
  `docs/protocol.md`.
- **Packaging**: installable with `pipx install git+https://github.com/myunya-moe/warren` or
  `uv tool install git+https://github.com/myunya-moe/warren`, which provides the `wrn` and `ast`
  commands. No runtime dependencies. `python warren.py ...` from a checkout keeps working.
- Continuous integration on Linux, macOS and Windows with Python 3.9 and 3.13, plus a build and
  install smoke test.
- Project files: MIT license, contributing guide, security policy, code of conduct, issue and pull
  request templates.

### Changed

- Errors are printed as `[wrn] error: ...` with a hint and "did you mean" suggestions, never as a
  traceback. `NO_COLOR` is respected.
- Agent names are case-insensitive. `wrn status` is more concise.
- The dashboard refreshes live without redrawing unchanged views, so scroll position and selection
  are kept. Timestamps are shown in local time with day separators, and offline or expired-link
  states show a clear banner.
- `helper.env` moved to the per-user config folder (`%APPDATA%\warren`, or `$XDG_CONFIG_HOME/warren`
  / `~/.config/warren`); the old location is still read. API calls retry with backoff and time out.
- Tests moved to `tests/`, run in-process by default (about three times faster) and are isolated
  from the user's environment, home folder and git config.

### Fixed

- Windows: child processes (git, the background watcher, hooks) no longer flash a console window.
- With several agents in one Claude Code session, the hook no longer delivers (and marks as read)
  another agent's mail; the first agent to join keeps the session.
- Windows: replacing a tunnel file while another process reads it no longer fails (WinError 5).
- A damaged JSON file is skipped with a warning instead of crashing the command, and a busy tunnel
  gives a clear error after `$WARREN_LOCK_TIMEOUT` seconds (default 60) instead of hanging.
- Code graph: wrong nesting in Kotlin, Swift and Scala, missed calls in TypeScript and JavaScript,
  and files that looked changed forever because of Windows line endings.
- Dashboard: an oversized message gets a clear "too large" reply instead of a dropped connection.
- `python warren.py` starts on Python 3.9 for Windows.
- Item ids work the way Warren prints them: `D1`, `R3`, `#5`.
- The `wrn app` browser profile lives in the per-user cache folder instead of the install folder.

### Security

- Dashboard: Host and Origin checks, a strict Content-Security-Policy with a script nonce,
  `nosniff`, `no-referrer`, `no-store` and frame-deny headers; the access token is compared safely
  for any input. See [SECURITY.md](SECURITY.md).
- `wrn mcp` refuses `shell`, `helper`, `hook-install` and other long-running commands, and MCP
  callers can never act as `user`. Option-like git references are rejected.
- `wrn hook-install` never overwrites a config file it cannot parse. Secrets are redacted before
  activity summaries are truncated.
- The helper never prints its API key, never reads a project's `.env`, and refuses to send the key
  over plain http to anything but a loopback host.

### Compatibility

- The `ast` command, `.ast/` tunnel folders, `AST_*` environment variables, existing CLI flags and
  JSON formats keep working.

[Unreleased]: https://github.com/myunya-moe/warren/compare/v0.2.0a1...HEAD
[0.2.0a1]: https://github.com/myunya-moe/warren/compare/v0.1.0a1...v0.2.0a1
[0.1.0a1]: https://github.com/myunya-moe/warren/releases/tag/v0.1.0a1
