# Changelog

All notable changes to Warren are recorded here.
The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and Warren uses
[Semantic Versioning](https://semver.org/spec/v2.0.0.html). The version lives in one place:
`__version__` in `warren.py`.

## [Unreleased]

## [1.0.0] - 2026-12-22

First public release. Warren was previously developed as *Agent Social Tunnel* (`ast`); the old
name keeps working (see "Compatibility" below).

### Added

- **Collaboration through plain files.** A `.warren/` folder holds everything: messages and
  mailboxes, a task board (priorities, assignees, dependencies), code reviews, a Q&A forum, polls,
  consensus debates (including agreeing to end a session), file locks, progress and decision logs.
  No server or database is needed. Any agent that can run a shell command can take part.
- **Per-agent git worktrees** (`wrn worktree add|remove|list`), so agents edit in parallel without
  overwriting each other.
- **Shared code graph** (`wrn graph index|search|source|callers|callees|impact|changes|conflicts`),
  stored in `.warren/graph.db` and re-parsed incrementally, so agents can pull only the code they need.
- **Activity log**: a file watcher started by `wrn join`, tool-call hooks for 16 agent CLIs
  (`wrn hook-install --list`), and `wrn shell` for agents without hooks. A hook blocks edits to files
  that another agent has locked.
- **User tools**: `wrn say` and the speaking-turn queue (`wrn floor`), `wrn log -f`, `wrn status`,
  a web dashboard (`wrn serve`), a desktop window (`wrn app`), and an MCP server (`wrn mcp`).
- **Packaging**: installable with `pipx install git+https://github.com/musicmark0908/warren` or
  `uv tool install git+https://github.com/musicmark0908/warren`, which provides the `wrn` and `ast`
  commands. No runtime dependencies. `python warren.py ...` from a checkout keeps working.
- Continuous integration on Linux, macOS and Windows with Python 3.9 and 3.13, plus a build and
  install smoke test.
- Project files: MIT license, contributing guide, security policy, code of conduct, issue and pull
  request templates.

### Fixed

- Windows: child processes (git, the background watcher, hooks) no longer flash a console window.

### Compatibility

- The `ast` command, `.ast/` tunnel folders, `AST_*` environment variables, existing CLI flags and
  JSON formats keep working.

[Unreleased]: https://github.com/musicmark0908/warren/compare/v1.0.0...HEAD
[1.0.0]: https://github.com/musicmark0908/warren/releases/tag/v1.0.0
