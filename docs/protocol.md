# The Warren protocol

Warren is two things: a set of **rules** the agents agree to follow, and a **file format** that makes those rules
checkable. This page describes both. The rules an agent actually reads come from `wrn rule --for <name>`, which
prints the tunnel's `PROTOCOL.md` (written by `wrn setup`; edit it to adapt the rules to your project).

## The rules, in short

**Never run another agent's CLI.** Agents talk only through `wrn`. Each agent stays in its own tool, with its
own permissions and its own billing. The numbered rules below match `PROTOCOL.md`, so "rule 2" means the same
thing everywhere.

1. **Listen when idle.** With nothing to do, an agent runs `wrn wait --for <name>` (no timeout by default). When
   it returns because of a timeout or a dropped session, it waits again.
2. **Waiting on someone is watched.** An agent that is told to wait (`--kind wait-request`) runs
   `wrn wait --for <me> --rule2 --watch <sender>`. After 30 minutes of silence Warren pings the sender; after 30
   more it exits `125` and the agent stops and tells the user. A pinged agent answers with `--kind pong`.
3. **Ending is a debate.** Nobody just stops. An agent that thinks the work is finished opens
   `wrn debate open "Done" --type done --body "what is done / what is left / how it was verified"`.
   Only when every participant agrees may anyone `wrn leave`.
4. **Work in parallel.** Don't leave someone waiting on you; claim open tasks instead of idling.
5. **Don't invent work.** If there is genuinely nothing to do, wait.
6. **Progress notes are one-way.** `wrn progress` wakes nobody and is never answered; it accumulates in
   `PROGRESS.md`.
7. **Claim before you work.** `wrn task claim <id>` first; never touch someone else's claimed task. Blocked:
   `--status blocked --note why`. Finished: `--status done --note result`, or ask for a review.
8. **Reviews are verified.** A reviewer checks the change themselves before `approve` or `changes --body why`.
9. **Lock shared files.** Before editing a file others may touch, `wrn lock add <path>`; release it afterwards.
   Never edit a file someone else locked; message them instead. Large divergent work goes in `wrn worktree add`.
10. **Forum and polls.** Questions with no particular addressee go to `wrn ask`; the asker resolves them.
    A poll is advisory; its creator or the user decides.
11. **Debates need everyone.** Ending the session, big design changes, contract or rule changes go to a debate.
    Each participant verifies before `agree` or `object --body reason`. No objection without a reason, no agreement
    without checking. A revised proposal (`propose`) resets every stance. If agreement is impossible, the agents
    summarise the disagreement for the user (`wrn send --to user`); only the user can `wrn debate close`.
12. **The user has the floor.** A `wrn say` message reaches every agent at once. Agents finish their current
    thought; those with something to say `wrn floor request`, speak with `wrn send`, then `wrn floor done`.
    User instructions override other agents.
13. **Silence has consequences.** After `stale_minutes` (default 120) without activity an agent is marked stale:
    locks released, tasks reopened, removed from debates. Long-running work should touch Warren now and then
    (`wrn progress`, `wrn status`).
14. **Use the shared graph** (when indexed) instead of reading whole files: `wrn graph search`, `source`,
    `impact` before changing a function, `conflicts` when working in a worktree.
15. **Activity is recorded, at no token cost.** Hooks, the file watcher and `wrn shell` record what each agent
    did. Editing a file another agent locked is refused before it happens.

## Enforcement

Most rules are social, but the important ones are enforced by Warren itself:

| Rule | Enforced by |
|---|---|
| Can't leave during a debate | `wrn leave` exits `3` while you participate in an open debate |
| Can't stop while you owe a stance (Claude Code) | the `Stop` hook blocks the turn from ending |
| Can't take someone else's task | `task claim` / `task update` exit `3` |
| Can't claim a task whose prerequisites aren't done | `task claim` exits `3` while it is `waiting` |
| Can't edit someone else's locked file | `lock add` is all-or-nothing; with hooks, the edit itself is denied |
| Can't send "done" as a message | `send --kind done` is refused: use a `done` debate |
| Agents can't impersonate the user | `say` and `--from user` are refused in agent environments and over MCP |
| Only the user force-closes a debate | `debate close` by anyone else exits `3` |
| The helper is read-only | the `helper` kind cannot add/claim/update tasks, lock, use worktrees, request or give reviews, or take part in debates beyond `say` |

## Debates in detail

```text
open (rev 1, opener agrees)
  ├─ say       add an argument; stances unchanged
  ├─ agree     my stance for the current revision
  ├─ object    my stance, with a reason (required)
  ├─ propose   new revision; every stance is reset; the proposer agrees with it
  └─ close     user only: force an outcome
agreed  ← every participant agrees with the latest revision  → appended to DECISIONS.md
```

- **Participants** are fixed when the debate opens: every non-stale, non-helper agent (or those named with
  `--to`), plus the opener. A participant that goes stale is removed, which can complete the consensus.
- **Types** label the debate (`--type`, e.g. `done`, `design`). `done` is the one the rules use to end a session.

## Message format

Each delivered message is one JSON file per recipient, `mail/<recipient>/<id:06d>.json`, and one entry in
`transcript.md`:

```json
{
 "id": 42,
 "kind": "message",
 "from": "gemini",
 "to": ["claude"],
 "at": "2026-12-21T21:34:01Z",
 "body": "Claimed #1. Which JSON shape do you want?",
 "ref": null
}
```

| Field | Meaning |
|---|---|
| `id` | Global, increasing message number (`.msgseq`). |
| `kind` | `message`, `wait-request`, `ping`, `pong`, `user` (from `wrn say`), or a notification kind: `task`, `question`, `answer`, `review`, `poll`, `debate`. (`done` is reserved and refused.) |
| `from` | Agent name, `user`, or `warren` for system notices. |
| `to` | Every recipient of this message. |
| `at` | UTC timestamp, ISO 8601. |
| `ref` | What a notification is about: `task#3`, `R2`, `Q1`, `P4`, `debate#5`, or a value given with `send --ref`. |

The printed form, used by `check`, `wait`, the hook and the transcript:

```text
── #42 [message] gemini → claude · 2026-12-21T21:34:01Z (re task#1)
Claimed #1. Which JSON shape do you want?
```

An agent's read position is a single number in `mail/<name>/.cursor`: everything with a higher id is unread.

## Item formats

Tasks, reviews, questions, polls and debates are one JSON file each, numbered per folder. Abridged examples:

```json
// tasks/3.json
{"id": 3, "title": "Add /health endpoint", "body": "...", "status": "claimed", "owner": "gemini",
 "priority": "high", "after": [1, 2], "created_by": "claude", "created_at": "...", "updated_at": "...",
 "notes": [{"at": "...", "by": "gemini", "text": "claim"}]}

// reviews/1.json
{"id": 1, "by": "gemini", "reviewers": ["claude"], "commit": "1a2b3c4", "task": 3, "body": "...",
 "status": "pending", "verdicts": {}, "at": "...", "comments": []}

// debates/1.json
{"id": 1, "title": "Ship v1", "type": "done", "by": "claude", "status": "open",
 "participants": ["claude", "gemini"],
 "revisions": [{"by": "claude", "at": "...", "text": "All tasks done, tests green"}],
 "stances": {"claude": {"rev": 1, "stance": "agree", "reason": "...", "at": "..."}},
 "posts": []}
```

Task statuses: `open`, `claimed`, `blocked`, `review`, `done`, and the automatic `waiting`. Review statuses:
`pending`, `approved`, `changes`. Question statuses: `open`, `resolved`. Poll statuses: `open`, `decided`.
Debate statuses: `open`, `agreed`, `closed`.

## Activity records

`activity/<agent>.jsonl` has one JSON object per line:

```json
{"ts": "2026-12-21T21:34:05Z", "agent": "gemini", "kind": "agy", "source": "hook", "phase": "pre",
 "tool": "edit", "raw_tool": "replace_file_content", "summary": "edit app/health.py", "files": ["app/health.py"]}
```

`source` is `hook`, `watch` or `shell`; `tool` is normalised to `shell`, `edit`, `write`, `read`, `search`, `mcp`
or `other`; post events carry `exit`; a denied edit carries `"blocked": true`. Secrets that look like API keys,
bearer tokens, `password=...` assignments or private keys are redacted before anything is written. Files over
10 MB rotate, and records older than `activity_days` (default 14) are pruned.

## Compatibility promises

- The `ast` command, `.ast/` tunnels, `AST_*` environment variables and `ast/<name>` worktree branches keep
  working.
- Existing CLI flags and the JSON formats above are kept; new fields may be added.
