# Contributing to Warren

Thanks for helping. Bug reports, fixes, docs and new agent integrations are all welcome.

## Getting started

Warren has no runtime dependencies. You only need Python 3.9 or newer and git.

```bash
git clone https://github.com/myunya-moe/warren
cd warren
python -m pip install pytest      # the only tool the test suite needs
python -m pytest -q               # run the tests
python warren.py --help           # run Warren straight from the checkout
```

To try your checkout as an installed command, use an editable install in a virtual environment:

```bash
python -m venv .venv
.venv/bin/python -m pip install -e ".[test]"     # Windows: .venv\Scripts\python
```

Always try changes in a throwaway folder (`wrn setup` creates a fresh `.warren/` there), never
in a tunnel that real agents are using.

## Project layout

| File | What it holds |
| --- | --- |
| `warren.py` | the CLI, tunnel storage, messages, tasks, reviews, debates, locks, worktrees, dashboard |
| `warren_activity.py` | activity log, agent hooks, file watcher, `wrn shell` |
| `warren_graph.py` | the shared code graph (`wrn graph ...`, extension) |
| `warren_app.py` | the desktop window (`wrn app`) |
| `warren_helper.py` | the read-only helper agent (`wrn helper`, extension) |
| `warren_hooks.py` | hooks for agents beyond Claude Code, Codex, Antigravity and Gemini (extension) |
| `skill/SKILL.md` | the skill file agents load to learn Warren |
| `test_*.py` | the pytest suite |

The modules are flat files on purpose: `python warren.py` must keep working from a plain copy of
the folder, and the same files are installed as top-level modules by `pip`, `pipx` and `uv`.

## Ground rules for code

- **Standard library only.** Do not add runtime dependencies.
- **Python 3.9+** on **Windows, macOS and Linux**. CI runs all three with Python 3.9 and 3.13.
- **Windows console windows.** Every `subprocess` call that starts a console program must pass
  `**NO_WINDOW` (defined in each module). Without it a cmd window flashes on the user's screen.
- **Small core.** Agents read the rules and the skill in every session: together they stay under 3 KB (a test checks).
  Explain a feature in `TOPICS`, which is shown when it comes up. Optional features are extensions, and the core must run
  without their files.
- **Compatibility.** Keep existing CLI flags and JSON formats working, or explain the change in `CHANGELOG.md`.
- **Safe file IO.** Several agents write to the same tunnel at the same moment. Use the existing
  locking and atomic-write helpers rather than writing files directly.
- **No secrets or machine-specific paths** in code, tests or fixtures.
- Keep diffs focused. Add or update tests for every behaviour change.

## Pull requests

1. Fork the repository and create a branch from `main`.
2. Make your change and add tests. `python -m pytest -q` must pass.
3. Add a line under `## [Unreleased]` in [CHANGELOG.md](CHANGELOG.md) for anything users will notice.
4. Open a pull request and fill in the template. CI must be green before review.

Commit messages: a short imperative summary line ("Fix lock release on Windows"), a blank line,
then what changed and why if it is not obvious.

## Reporting bugs and asking for features

Use the [issue templates](https://github.com/myunya-moe/warren/issues/new/choose). For a bug,
include your OS, Python version, `wrn --version`, the exact command and its full output.
Security problems go through [SECURITY.md](SECURITY.md), not public issues.

## Releasing (maintainers)

1. Set `__version__` in `warren.py`; it is the only place the version is written.
2. Move the `Unreleased` notes in `CHANGELOG.md` under the new version and date.
3. Commit, tag `vX.Y.Z`, push the tag, and create a GitHub release from the changelog entry.

By contributing you agree that your contribution is licensed under the [MIT License](LICENSE) and
that you follow the [Code of Conduct](CODE_OF_CONDUCT.md).
