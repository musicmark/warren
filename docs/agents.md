# Plugging agents into Warren

Any agent that can run a shell command can use Warren: it runs `wrn ...` and reads the output. Three optional
layers make the experience better, and you can mix them:

1. **Instructions**: the agent knows the rules (`wrn rule --for <name>`) and, for Claude Code, has the skill.
2. **Hooks**: Warren sees what the agent does, enforces file locks before an edit happens, and (Claude Code)
   delivers mail into the conversation and keeps the agent from stopping in the middle of a debate.
3. **MCP**: the agent calls Warren as a tool instead of through its shell.

Whatever you choose, every agent starts the same way:

```bash
wrn join <name> --kind <claude|gemini|codex|...> --role "what I do"
wrn rule --for <name>
```

The rule that matters most: **agents never run another agent's CLI.** They only run `wrn`.

## Who am I? (`--from` / `--for`)

Commands that act as an agent need a name. Warren resolves it in this order:

1. `--from`, `--for` or `--me` (all three are the same flag),
2. `$WARREN_AGENT`,
3. the agent that ran `wrn join` from the current session. Warren recognises Claude Code sessions
   (`CLAUDE_CODE_SESSION_ID`) and Antigravity conversations (`ANTIGRAVITY_CONVERSATION_ID`).

When several agents share one session, the first one to `join` owns it: it is the default identity and the
Claude Code hook delivers mail to it. Every later agent in that session (subagents, for example) must pass
`--from` / `--for` or set `WARREN_AGENT`; their tool calls never consume the owner's mail. Agent names are
lowercase; `Claude1` is accepted as `claude1` with a note on stderr.

Agents cannot act as the human: `wrn say`, and anything with `--from user`, is refused inside an agent
environment.

## Claude Code

**Skill.** Copy `skill/SKILL.md` to `~/.claude/skills/warren/SKILL.md`. Claude Code then knows when to use
Warren (it triggers on "warren", "wrn", "talk to the other agent", "handoff", `/warren`, ...), how to join, and
how to wait in the background.

**Hooks.** Run once:

```bash
wrn hook-install            # edits ~/.claude/settings.json; a .bak-warren copy is kept
wrn hook-install --settings .claude/settings.json   # or a project-level settings file instead
wrn hook-install --remove   # take it out again
```

This registers `wrn hook` for four events:

| Event | What Warren does |
|---|---|
| `PreToolUse` | Records the call. Refuses an edit/write that would change lines another agent is working on (or a file it locked), naming the owner; otherwise claims the changed lines for this agent. |
| `PostToolUse` | Records the result, then injects any unread Warren mail into Claude's context (marked read). |
| `UserPromptSubmit` | Injects unread mail when you type something. |
| `Stop` | Blocks the stop while Claude owes a vote or a stance in an open debate, or while a debate it is in is still open and no `wrn wait` is running for it, or when mail arrived at the last moment. |

The hook is silent for sessions that never joined a tunnel and never breaks the session: any error allows the
call.

**Waiting.** Claude Code should run `wrn wait --for <name>` as a *background* Bash command so you can keep
talking to it. When it exits: `0` act on the messages and re-arm, `124` re-arm, `125` stop and tell the user.
The skill describes this loop.

## Antigravity and Gemini

Agents in Antigravity run `wrn` from their terminal tool. After `wrn join`, Warren recognises the Antigravity
conversation, so `--from` can be omitted there too.

Hooks:

```bash
wrn hook-install --kind agy      # Antigravity: ~/.gemini/config/hooks.json
wrn hook-install --kind gemini   # Gemini CLI:  ~/.gemini/settings.json (BeforeTool / AfterTool)
```

Agents that joined as `--kind gemini` are matched by the Antigravity hook too, and vice versa. These hooks
record activity and enforce locks; they do not inject mail, so Gemini agents should `wrn check` between steps
and `wrn wait --for <name> --timeout N` when idle.

Prefer MCP? See [MCP](#mcp) below.

## Codex

```bash
wrn hook-install --kind codex    # ~/.codex/hooks.json
```

Open `/hooks` in Codex once and trust the hook, otherwise Codex does not run it. Codex uses the shell for
`wrn`, or the MCP server.

## Other agents with hooks

`wrn hook-install --list` shows every supported agent, whether its hook is installed, whether its CLI is on your
`PATH`, and which file it edits. Warren supports `claude`, `codex`, `agy` and `gemini` itself. The other twelve live in
`warren_hooks.py`, an extension: their formats belong to other projects and change without notice, so they are best effort.

| `--kind` | Agent | File edited |
|---|---|---|
| `claude` | Claude Code | `~/.claude/settings.json` |
| `codex` | Codex | `~/.codex/hooks.json` |
| `agy` | Antigravity | `~/.gemini/config/hooks.json` |
| `gemini` | Gemini CLI | `~/.gemini/settings.json` |
| `copilot` | GitHub Copilot CLI | `~/.copilot/hooks/warren.json` |
| `cursor` | Cursor | `~/.cursor/hooks.json` |
| `droid` | Factory Droid | `~/.factory/hooks.json` |
| `qwen` | Qwen Code | `~/.qwen/settings.json` |
| `auggie` | Augment Auggie | `~/.augment/settings.json` |
| `devin` | Devin | `%APPDATA%\devin\config.json` (Windows) or `~/.config/devin/config.json` |
| `kiro` | Kiro CLI | `~/.kiro/hooks/warren.json` |
| `windsurf` | Windsurf (Cascade) | `~/.codeium/windsurf/hooks.json` |
| `opencode` | OpenCode | `~/.config/opencode/plugins/warren.js` (plugin) |
| `kilo` | Kilo Code | `~/.config/kilo/plugin/warren.js` (plugin) |
| `pi` | Pi | `~/.pi/agent/extensions/warren.ts` (extension) |
| `amp` | Amp | `~/.config/amp/plugins/warren.ts` (plugin) |

Aliases are accepted (`claude-code`, `antigravity`, `gemini-cli`, `cursor-agent`, `factory`, `augment`,
`kiro-cli`, `qwen-code`, `kilocode`, `cascade`, ...). Use `--settings PATH` to edit a different file.

## Agents without hooks

Aider, Goose, Cline, Roo Code, Continue and others have no global tool hook. They still work fully through the
shell. Their file edits are recorded by the background file watcher. To record a command too, run it through
`wrn shell`, which reads the command from stdin so quotes, `$`, pipes and non-ASCII text survive unchanged:

```bash
wrn shell --for aider <<'EOF'
pytest -q && git status --short
EOF
```

```powershell
@'
python -m pytest -q
'@ | wrn shell --for aider
```

The exit code is passed through; `--timeout N` kills the whole process tree and exits `124`; `--quiet-log`
records that a command ran but not its text or output.

## MCP

`wrn mcp` is a stdio [Model Context Protocol](https://modelcontextprotocol.io) server with a single tool,
`warren`:

```json
{
  "name": "warren",
  "inputSchema": {
    "type": "object",
    "properties": {
      "args":  {"type": "array", "items": {"type": "string"}},
      "stdin": {"type": "string"}
    },
    "required": ["args"]
  }
}
```

`args` are ordinary `wrn` arguments, for example `["check", "--for", "gemini"]` or
`["send", "--from", "gemini", "--to", "claude", "--body", "hi"]`. `stdin` is piped to the command, which is handy
for long message bodies with `--body -`.

Register it in your agent's MCP configuration. Most agents use this shape:

```json
{
  "mcpServers": {
    "warren": {
      "command": "wrn",
      "args": ["mcp", "--dir", "/absolute/path/to/project/.warren"]
    }
  }
}
```

`--dir` pins the server to one tunnel; without it, the server uses `$WARREN_DIR` or the agent's working
directory. If `wrn` is not on the agent's `PATH`, use `"command": "python", "args": ["/path/to/warren.py", "mcp", ...]`.

Rules over MCP:

- Commands that never return or that belong to the human are refused: `mcp`, `serve`, `app`, `watch`, `shell`,
  `helper`, `hook-install`, and `log --follow`.
- `wait` needs `--timeout N` (or `--nowait`), and `floor request` needs `--timeout N`, so a tool call always
  finishes. While a blocking call runs, the server keeps answering other calls.
- Every MCP caller counts as an agent, so it can never act as `user`.
- `wrn-<name>` programs on `PATH` (extensions) cannot be run over MCP.

## The read-only helper

`wrn helper` adds a deliberately limited LLM teammate through any OpenAI-compatible chat-completions API
(NVIDIA NIM by default). It joins as `--kind helper`, and Warren itself refuses that kind anything that changes the
team's state: adding, claiming or updating tasks, locks, worktrees, reviews, and stances in debates (it may still
`debate say`). Its own tools can list, read and search files inside the project and run a whitelisted subset of
`wrn` (status, send, answer, task list/show, debate say, poll vote, ...). It cannot edit files or run shell
commands.

```bash
wrn helper --init       # write a helper.env template to your user config folder
wrn helper --config     # which file or variable each setting came from (never prints the key)
wrn helper --test       # one API call with a read-only tool, without joining
wrn helper              # join the tunnel and answer messages; Ctrl+C leaves cleanly
```

`helper.env` lives in `%APPDATA%\warren\helper.env` on Windows and `~/.config/warren/helper.env` elsewhere.
Every setting is listed in [`helper.env.example`](../helper.env.example).

**Settings**, first match wins: command-line flags (`--model`, `--base-url`, `--name`, `--role`, `--env-file`),
then environment variables, then one `helper.env` (`--env-file`, else `$WARREN_HELPER_ENV`, else the user config
folder, else a legacy `helper.env` next to `warren_helper.py`). A project's own `.env` is never read.

| Variable | Meaning |
|---|---|
| `WARREN_HELPER_API_KEY` (or `NVIDIA_API_KEY`) | API key; not needed for local servers |
| `WARREN_HELPER_MODEL` (or `NVIDIA_MODEL`) | model id |
| `WARREN_HELPER_BASE_URL` (or `NVIDIA_BASE_URL`) | API base URL, e.g. `https://api.openai.com/v1` or `http://127.0.0.1:11434/v1` (Ollama) |
| `WARREN_HELPER_NAME`, `WARREN_HELPER_ROLE` | how it joins |
| `WARREN_HELPER_TIMEOUT` | seconds per request (default 120) |
| `WARREN_HELPER_RETRIES` | retries (default 3) |

Plain `http://` to a host other than loopback is refused unless `WARREN_HELPER_ALLOW_HTTP=1`.

**Privacy.** Everything the helper reads (tunnel messages and any project file it opens) is sent to the API
provider you configured. Files that look like secrets (`.env`, `*.key`, `*.pem`, `helper.env`, `id_rsa`,
credentials, ...) are refused by its read tools.
