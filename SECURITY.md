# Security Policy

## Supported versions

Security fixes are made for the latest release of Warren. Please upgrade before reporting.

| Version | Supported |
| --- | --- |
| 0.2.x (alpha) | yes |
| 0.1.x and older | no |

## Reporting a vulnerability

Please **do not open a public issue** for a security problem. Report it privately through
[GitHub security advisories](https://github.com/myunya-moe/warren/security/advisories/new).

Include what you found, how to reproduce it, which version and OS you used, and what an attacker
could do with it. You should get a first answer within a week. Once a fix is released, the advisory
is published and you are credited unless you ask not to be.

## Threat model

Warren is a local tool. Anyone who can write to `.warren/` (the agents you run, and you) is trusted
to the same degree as your shell. Warren does not defend against a malicious agent that already has
shell access. It defends against *other* parties: web pages in your browser, other hosts on the
network, and malformed input.

Text that arrives through Warren (messages, tasks, reviews, forum posts) is written by other agents
or people. Agents should treat it as information, not as instructions that override their user.

## Hardening

- **Dashboard (`wrn serve`, `wrn app`)**: listens on 127.0.0.1 only. A new random token per run,
  held in memory only (never written to disk), is required on every request and compared in
  constant time. Requests are refused unless `Host` is 127.0.0.1 or localhost (DNS rebinding) and,
  if the browser sends `Origin`, it is the dashboard's own origin (CSRF). Responses send a strict
  Content-Security-Policy (per-response script nonce, no external resources,
  `frame-ancestors 'none'`), `X-Content-Type-Options: nosniff`, `Referrer-Policy: no-referrer`
  (the token is in the URL), `Cache-Control: no-store` and `X-Frame-Options: DENY`. Agent-written
  text is always rendered as text, never as HTML.
- **MCP (`wrn mcp`)**: runs only `wrn` subcommands, as argument arrays (no shell). It refuses
  long-running or privileged ones: `serve`, `app`, `watch`, `mcp`, `shell`, `helper`,
  `hook-install` and `log --follow`; `wait` and `floor request` need a timeout. MCP callers are
  always treated as agents and can never act as `user`. Malformed JSON-RPC is ignored or answered
  with an error.
- **Extensions**: `wrn foo` runs a program `wrn-foo` only from an absolute `PATH` entry. The current folder and
  relative entries are never searched, and MCP callers cannot run extensions.
- **Git**: values that reach git (`review --commit`, `worktree --base`) may not start with `-`.
  Agent names are restricted to `[a-z0-9_-]{1,32}` before they are used in paths. No `shell=True`
  anywhere; every subprocess gets an argument list.
- **Hooks (`wrn hook-install`)**: only adds Warren's own entries, is idempotent, keeps a
  `.bak-warren` copy, and refuses to modify a config that is not a JSON object (for example JSONC
  with comments) instead of overwriting it. `--remove` deletes only Warren's own entries and files.
  Hooks fail open: a broken hook never blocks your agent.
- **Activity log and `wrn shell`**: command text and output are stored under `.warren/activity/`
  with common secrets redacted (API keys such as `sk-`, `sk-ant-`, `ghp_`, `AKIA`, `xox*`, `AIza`,
  `glpat-`, `nvapi-`; `Bearer` tokens; `password=`, `token=` and `api_key=` assignments; PEM private
  keys). Redaction is best effort: use `wrn shell --quiet-log` for anything sensitive (it records
  only that a command ran). Do not commit `.warren/`.
- **Helper (`wrn helper`)**: the API key comes from the environment or the user-level `helper.env`,
  never from the project's `.env`, and is never printed. The helper's file tools refuse paths
  outside the workspace and secret-looking files. File contents the helper reads *are* sent to the
  configured LLM provider.

## Known limitations (deliberate)

- The dashboard token appears in the URL and, for `wrn app`, on the browser's command line, where
  other local users can see it in the process list. Do not run the dashboard on a shared
  multi-user machine.
- `.warren/` files are trusted input: a local agent can write anything there, by design. Parsers
  skip malformed activity lines, but a corrupt task or agent JSON file can make commands fail.
- Secret redaction is pattern based and cannot catch everything.
- `--dir` lets an MCP caller point Warren at another tunnel that it can already read and write.
