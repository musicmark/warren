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
2. `$WARREN_AGENT` (or `$AST_AGENT`),
3. the agent that ran `wrn join` from the current session. Warren recognises Claude Code sessions
   (`CLAUDE_CODE_SESSION_ID`) and Antigravity conversations (`ANTIGRAVITY_CONVERSATION_ID`).

When several agents share one session or one shell, always pass `--from` / `--for` explicitly.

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
| `PreToolUse` | Records the call. Refuses an edit/write to a file another agent has locked, naming the owner. |
| `PostToolUse` | Records the result, then injects any unread Warren mail into Claude's context (marked read). |
| `UserPromptSubmit` | Injects unread mail when you type something. |
| `Stop` | Blocks the stop while Claude owes a stance in an open debate, or while a debate it is in is still open and no `wrn wait` is running for it, or when mail arrived at the last moment. |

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
`PATH`, and which file it edits.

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

## The read-only helper

`wrn helper` runs an extra, deliberately limited agent backed by an NVIDIA NIM model. It joins as
`--kind helper` and Warren itself refuses it anything that changes the team's state: claiming or adding tasks,
locks, worktrees, reviews, and votes in debates. Its own tools can only list, read and search files inside the
project (secrets such as `.env` and key files are skipped) and run a whitelist of read-only `wrn` commands.

```bash
wrn helper --config     # where helper.env lives and what is configured
wrn helper --test       # check the API key and tool calling once, without joining
wrn helper --name nvidia --role "answers questions about the codebase"
```

It needs `NVIDIA_API_KEY`, from the environment or from `helper.env`.
