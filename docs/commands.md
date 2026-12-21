# Command reference

<!-- Generated from Warren's own `--help` output. Do not edit by hand. -->

Every command accepts `--dir DIR` to point at a tunnel explicitly. Otherwise Warren uses `$WARREN_DIR`, or the nearest `.warren/` (or legacy `.ast/`) found by walking up from the current directory.

`--from`, `--for` and `--me` mean the same thing everywhere. When omitted, Warren uses `$WARREN_AGENT`, or the agent that joined from the current Claude Code / Antigravity session.

Message bodies: `--body TEXT`, `--body -` (read stdin), or `--body-file PATH` where offered. If a required body is not given, it is read from stdin.

## Contents

- [`wrn setup`](#wrn-setup)
- [`wrn rule`](#wrn-rule)
- [`wrn join`](#wrn-join)
- [`wrn leave`](#wrn-leave)
- [`wrn agents`](#wrn-agents)
- [`wrn status`](#wrn-status)
- [`wrn log`](#wrn-log)
- [`wrn reap`](#wrn-reap)
- [`wrn decisions`](#wrn-decisions)
- [`wrn send`](#wrn-send)
- [`wrn check`](#wrn-check)
- [`wrn wait`](#wrn-wait)
- [`wrn say`](#wrn-say)
- [`wrn floor`](#wrn-floor)
- [`wrn task`](#wrn-task)
- [`wrn review`](#wrn-review)
- [`wrn ask`](#wrn-ask)
- [`wrn answer`](#wrn-answer)
- [`wrn resolve`](#wrn-resolve)
- [`wrn forum`](#wrn-forum)
- [`wrn thread`](#wrn-thread)
- [`wrn poll`](#wrn-poll)
- [`wrn debate`](#wrn-debate)
- [`wrn lock`](#wrn-lock)
- [`wrn worktree`](#wrn-worktree)
- [`wrn graph`](#wrn-graph)
- [`wrn progress`](#wrn-progress)
- [`wrn progress-log`](#wrn-progress-log)
- [`wrn hook`](#wrn-hook)
- [`wrn hook-install`](#wrn-hook-install)
- [`wrn activity`](#wrn-activity)
- [`wrn watch`](#wrn-watch)
- [`wrn shell`](#wrn-shell)
- [`wrn serve`](#wrn-serve)
- [`wrn app`](#wrn-app)
- [`wrn mcp`](#wrn-mcp)
- [`wrn helper`](#wrn-helper)

## `wrn`

```text
usage: wrn [-h] [--dir DIR]
           {setup,rule,join,leave,agents,status,log,reap,decisions,send,check,wait,say,floor,task,review,ask,answer,resolve,forum,thread,poll,debate,lock,worktree,graph,progress,progress-log,hook,hook-install,activity,watch,shell,serve,app,mcp,helper} ...

Warren — multi-agent collaboration over local files.

positional arguments:
  {setup,rule,join,leave,agents,status,log,reap,decisions,send,check,wait,say,floor,task,review,ask,answer,resolve,forum,thread,poll,debate,lock,worktree,graph,progress,progress-log,hook,hook-install,activity,watch,shell,serve,app,mcp,helper}
    setup               create .warren/ in DIR (default cwd)
    rule                print the rules for an agent
    join                register an agent
    leave               unregister; releases locks, reopens claimed tasks (blocked while in an
                        open debate)
    agents              list registered agents
    status              dashboard: agents, debates, tasks, reviews, questions, polls, floor, locks
    log                 show the conversation transcript
    reap                mark silent agents stale and free what they hold
    decisions           show DECISIONS.md
    send                message one, several (a,b), @role, all, or user
    check               instantly print & ack unread mail without blocking (exit 0 even if empty)
    wait                block until unread mail arrives, print it, mark read
    say                 (user) message ALL agents at once and reset the floor
    floor               speaking queue after a user message
    task                shared task board
    review              ask other agents to review a change
    ask                 post a question to the forum
    answer              answer a forum question
    resolve             mark a question resolved
    forum               list questions
    thread              show a question with answers
    poll                quick votes; creator or user decides
    debate              decisions that need EVERY participant to agree (e.g. ending the session)
    lock                claim files before editing
    worktree            per-agent git worktree in .warren/worktrees/<name> on branch warren/<name>
    graph               shared code graph: symbols, callers, impact, cross-agent conflicts
                        (.warren/graph.db)
    progress            append a permanent progress report (never answered)
    progress-log        read progress reports
    hook                (agent hook) record tool calls, block edits of files others locked;
                        Claude: also mail / Stop gate
    hook-install        add the wrn hook to an agent (default Claude Code); --list shows all 16
    activity            what each agent ran and changed (hooks, file watcher, wrn shell)
    watch               background file watcher that records which files change (started by
                        `join`)
    shell               run a command read from stdin (no quoting problems) and record it
    serve               local web dashboard (127.0.0.1, secret URL)
    app                 open the Warren desktop app (agents, conversation, tasks, debates,
                        activity) in its own window
    mcp                 MCP stdio server exposing the `wrn` tool
    helper              run read-only NVIDIA NIM helper agent in any tunnel

options:
  -h, --help            show this help message and exit
  --dir DIR             tunnel dir (.warren); default $WARREN_DIR or nearest .warren/ (or legacy
                        .ast/) upward
```

## `wrn setup`

```text
usage: wrn setup [-h] [--dir DIR] [target]

positional arguments:
  target

options:
  -h, --help  show this help message and exit
  --dir DIR   tunnel dir (.warren); default $WARREN_DIR or nearest .warren/ (or legacy .ast/)
              upward
```

## `wrn rule`

```text
usage: wrn rule [-h] [--dir DIR] [--from ME]

options:
  -h, --help            show this help message and exit
  --dir DIR             tunnel dir (.warren); default $WARREN_DIR or nearest .warren/ (or legacy
                        .ast/) upward
  --from, --for, --me ME
                        your agent name (default $WARREN_AGENT or the agent that joined from this
                        Claude Code / Antigravity session)
```

## `wrn join`

```text
usage: wrn join [-h] [--dir DIR] [--kind KIND] [--role ROLE] name

positional arguments:
  name

options:
  -h, --help   show this help message and exit
  --dir DIR    tunnel dir (.warren); default $WARREN_DIR or nearest .warren/ (or legacy .ast/)
               upward
  --kind KIND  claude, gemini, codex, ...
  --role ROLE  what this agent is responsible for
```

## `wrn leave`

```text
usage: wrn leave [-h] [--dir DIR] [--from ME]

options:
  -h, --help            show this help message and exit
  --dir DIR             tunnel dir (.warren); default $WARREN_DIR or nearest .warren/ (or legacy
                        .ast/) upward
  --from, --for, --me ME
                        your agent name (default $WARREN_AGENT or the agent that joined from this
                        Claude Code / Antigravity session)
```

## `wrn agents`

```text
usage: wrn agents [-h] [--dir DIR]

options:
  -h, --help  show this help message and exit
  --dir DIR   tunnel dir (.warren); default $WARREN_DIR or nearest .warren/ (or legacy .ast/)
              upward
```

## `wrn status`

```text
usage: wrn status [-h] [--dir DIR] [--reap]

options:
  -h, --help  show this help message and exit
  --dir DIR   tunnel dir (.warren); default $WARREN_DIR or nearest .warren/ (or legacy .ast/)
              upward
  --reap      also reap stale agents before displaying status
```

## `wrn log`

```text
usage: wrn log [-h] [--dir DIR] [-n N] [-f]

options:
  -h, --help    show this help message and exit
  --dir DIR     tunnel dir (.warren); default $WARREN_DIR or nearest .warren/ (or legacy .ast/)
                upward
  -n N
  -f, --follow
```

## `wrn reap`

```text
usage: wrn reap [-h] [--dir DIR] [--minutes MINUTES]

options:
  -h, --help         show this help message and exit
  --dir DIR          tunnel dir (.warren); default $WARREN_DIR or nearest .warren/ (or legacy
                     .ast/) upward
  --minutes MINUTES  default: config stale_minutes or 120
```

## `wrn decisions`

```text
usage: wrn decisions [-h] [--dir DIR] [--tail TAIL]

options:
  -h, --help   show this help message and exit
  --dir DIR    tunnel dir (.warren); default $WARREN_DIR or nearest .warren/ (or legacy .ast/)
               upward
  --tail TAIL
```

## `wrn send`

```text
usage: wrn send [-h] [--dir DIR] [--from ME] --to TO
                [--kind {message,wait-request,ping,pong,done,user,task,question,answer,review,poll,debate}]
                [--ref REF] [--body BODY] [--file BODY_FILE]

options:
  -h, --help            show this help message and exit
  --dir DIR             tunnel dir (.warren); default $WARREN_DIR or nearest .warren/ (or legacy
                        .ast/) upward
  --from, --for, --me ME
                        your agent name (default $WARREN_AGENT or the agent that joined from this
                        Claude Code / Antigravity session)
  --to TO
  --kind {message,wait-request,ping,pong,done,user,task,question,answer,review,poll,debate}
  --ref REF             e.g. task#3, Q2, D1, #15
  --body BODY           text (reads stdin if omitted)
  --file BODY_FILE
```

## `wrn check`

```text
usage: wrn check [-h] [--dir DIR] [--from ME]

options:
  -h, --help            show this help message and exit
  --dir DIR             tunnel dir (.warren); default $WARREN_DIR or nearest .warren/ (or legacy
                        .ast/) upward
  --from, --for, --me ME
                        your agent name (default $WARREN_AGENT or the agent that joined from this
                        Claude Code / Antigravity session)
```

## `wrn wait`

```text
usage: wrn wait [-h] [--dir DIR] [--from ME] [--timeout TIMEOUT] [--nowait] [--poll POLL]
                [--watch WATCH] [--heartbeat-sec HEARTBEAT_SEC] [--rule2]

options:
  -h, --help            show this help message and exit
  --dir DIR             tunnel dir (.warren); default $WARREN_DIR or nearest .warren/ (or legacy
                        .ast/) upward
  --from, --for, --me ME
                        your agent name (default $WARREN_AGENT or the agent that joined from this
                        Claude Code / Antigravity session)
  --timeout TIMEOUT     seconds before exit 124 (0 = forever)
  --nowait              check once without blocking (exit 0 on mail, 124 if none)
  --poll POLL
  --watch WATCH         rule 2: the agent you are waiting on
  --heartbeat-sec HEARTBEAT_SEC
  --rule2               = --heartbeat-sec 1800
```

## `wrn say`

```text
usage: wrn say [-h] [--dir DIR] [body]

positional arguments:
  body

options:
  -h, --help  show this help message and exit
  --dir DIR   tunnel dir (.warren); default $WARREN_DIR or nearest .warren/ (or legacy .ast/)
              upward
```

## `wrn floor`

```text
usage: wrn floor [-h] [--dir DIR] [--from ME] [--timeout TIMEOUT] {request,done,show,reset}

positional arguments:
  {request,done,show,reset}

options:
  -h, --help            show this help message and exit
  --dir DIR             tunnel dir (.warren); default $WARREN_DIR or nearest .warren/ (or legacy
                        .ast/) upward
  --from, --for, --me ME
                        your agent name (default $WARREN_AGENT or the agent that joined from this
                        Claude Code / Antigravity session)
  --timeout TIMEOUT
```

## `wrn task`

```text
usage: wrn task [-h] [--dir DIR] {add,list,show,next,claim,update} ...

positional arguments:
  {add,list,show,next,claim,update}
    next                your current task, else the best open one

options:
  -h, --help            show this help message and exit
  --dir DIR             tunnel dir (.warren); default $WARREN_DIR or nearest .warren/ (or legacy
                        .ast/) upward
```

### `wrn task add`

```text
usage: wrn task add [-h] [--dir DIR] [--from ME] [--body BODY] [--file BODY_FILE]
                    [--assign ASSIGN] [--priority {high,normal,low}] [--after AFTER]
                    title

positional arguments:
  title

options:
  -h, --help            show this help message and exit
  --dir DIR             tunnel dir (.warren); default $WARREN_DIR or nearest .warren/ (or legacy
                        .ast/) upward
  --from, --for, --me ME
                        your agent name (default $WARREN_AGENT or the agent that joined from this
                        Claude Code / Antigravity session)
  --body BODY           text (use '-' for stdin)
  --file BODY_FILE
  --assign ASSIGN
  --priority {high,normal,low}
  --after AFTER         prerequisite task ids, e.g. 1,2
```

### `wrn task list`

```text
usage: wrn task list [-h] [--dir DIR] [--status {open,claimed,blocked,review,done,waiting}]
                     [--owner OWNER]

options:
  -h, --help            show this help message and exit
  --dir DIR             tunnel dir (.warren); default $WARREN_DIR or nearest .warren/ (or legacy
                        .ast/) upward
  --status {open,claimed,blocked,review,done,waiting}
  --owner OWNER
```

### `wrn task show`

```text
usage: wrn task show [-h] [--dir DIR] id

positional arguments:
  id

options:
  -h, --help  show this help message and exit
  --dir DIR   tunnel dir (.warren); default $WARREN_DIR or nearest .warren/ (or legacy .ast/)
              upward
```

### `wrn task next`

```text
usage: wrn task next [-h] [--dir DIR] [--from ME]

options:
  -h, --help            show this help message and exit
  --dir DIR             tunnel dir (.warren); default $WARREN_DIR or nearest .warren/ (or legacy
                        .ast/) upward
  --from, --for, --me ME
                        your agent name (default $WARREN_AGENT or the agent that joined from this
                        Claude Code / Antigravity session)
```

### `wrn task claim`

```text
usage: wrn task claim [-h] [--dir DIR] [--from ME] id

positional arguments:
  id

options:
  -h, --help            show this help message and exit
  --dir DIR             tunnel dir (.warren); default $WARREN_DIR or nearest .warren/ (or legacy
                        .ast/) upward
  --from, --for, --me ME
                        your agent name (default $WARREN_AGENT or the agent that joined from this
                        Claude Code / Antigravity session)
```

### `wrn task update`

```text
usage: wrn task update [-h] [--dir DIR] [--from ME] [--status {open,claimed,blocked,review,done}]
                       [--note NOTE]
                       id

positional arguments:
  id

options:
  -h, --help            show this help message and exit
  --dir DIR             tunnel dir (.warren); default $WARREN_DIR or nearest .warren/ (or legacy
                        .ast/) upward
  --from, --for, --me ME
                        your agent name (default $WARREN_AGENT or the agent that joined from this
                        Claude Code / Antigravity session)
  --status {open,claimed,blocked,review,done}
  --note NOTE
```

## `wrn review`

```text
usage: wrn review [-h] [--dir DIR] {request,approve,changes,list,show} ...

positional arguments:
  {request,approve,changes,list,show}

options:
  -h, --help            show this help message and exit
  --dir DIR             tunnel dir (.warren); default $WARREN_DIR or nearest .warren/ (or legacy
                        .ast/) upward
```

### `wrn review request`

```text
usage: wrn review request [-h] [--dir DIR] [--from ME] --to TO [--commit COMMIT] [--task TASK]
                          [--body BODY] [--file BODY_FILE]

options:
  -h, --help            show this help message and exit
  --dir DIR             tunnel dir (.warren); default $WARREN_DIR or nearest .warren/ (or legacy
                        .ast/) upward
  --from, --for, --me ME
                        your agent name (default $WARREN_AGENT or the agent that joined from this
                        Claude Code / Antigravity session)
  --to TO
  --commit COMMIT
  --task TASK
  --body BODY           text (use '-' for stdin)
  --file BODY_FILE
```

### `wrn review approve`

```text
usage: wrn review approve [-h] [--dir DIR] [--from ME] [--body BODY] [--file BODY_FILE] id

positional arguments:
  id

options:
  -h, --help            show this help message and exit
  --dir DIR             tunnel dir (.warren); default $WARREN_DIR or nearest .warren/ (or legacy
                        .ast/) upward
  --from, --for, --me ME
                        your agent name (default $WARREN_AGENT or the agent that joined from this
                        Claude Code / Antigravity session)
  --body BODY           text (use '-' for stdin)
  --file BODY_FILE
```

### `wrn review changes`

```text
usage: wrn review changes [-h] [--dir DIR] [--from ME] [--body BODY] [--file BODY_FILE] id

positional arguments:
  id

options:
  -h, --help            show this help message and exit
  --dir DIR             tunnel dir (.warren); default $WARREN_DIR or nearest .warren/ (or legacy
                        .ast/) upward
  --from, --for, --me ME
                        your agent name (default $WARREN_AGENT or the agent that joined from this
                        Claude Code / Antigravity session)
  --body BODY           text (use '-' for stdin)
  --file BODY_FILE
```

### `wrn review list`

```text
usage: wrn review list [-h] [--dir DIR] [--pending]

options:
  -h, --help  show this help message and exit
  --dir DIR   tunnel dir (.warren); default $WARREN_DIR or nearest .warren/ (or legacy .ast/)
              upward
  --pending
```

### `wrn review show`

```text
usage: wrn review show [-h] [--dir DIR] id

positional arguments:
  id

options:
  -h, --help  show this help message and exit
  --dir DIR   tunnel dir (.warren); default $WARREN_DIR or nearest .warren/ (or legacy .ast/)
              upward
```

## `wrn ask`

```text
usage: wrn ask [-h] [--dir DIR] [--from ME] [--body BODY] [--file BODY_FILE] [--to TO] title

positional arguments:
  title

options:
  -h, --help            show this help message and exit
  --dir DIR             tunnel dir (.warren); default $WARREN_DIR or nearest .warren/ (or legacy
                        .ast/) upward
  --from, --for, --me ME
                        your agent name (default $WARREN_AGENT or the agent that joined from this
                        Claude Code / Antigravity session)
  --body BODY           text (use '-' for stdin)
  --file BODY_FILE
  --to TO
```

## `wrn answer`

```text
usage: wrn answer [-h] [--dir DIR] [--from ME] [--body BODY] [--file BODY_FILE] id

positional arguments:
  id

options:
  -h, --help            show this help message and exit
  --dir DIR             tunnel dir (.warren); default $WARREN_DIR or nearest .warren/ (or legacy
                        .ast/) upward
  --from, --for, --me ME
                        your agent name (default $WARREN_AGENT or the agent that joined from this
                        Claude Code / Antigravity session)
  --body BODY           text (reads stdin if omitted)
  --file BODY_FILE
```

## `wrn resolve`

```text
usage: wrn resolve [-h] [--dir DIR] [--from ME] [--accept ACCEPT] id

positional arguments:
  id

options:
  -h, --help            show this help message and exit
  --dir DIR             tunnel dir (.warren); default $WARREN_DIR or nearest .warren/ (or legacy
                        .ast/) upward
  --from, --for, --me ME
                        your agent name (default $WARREN_AGENT or the agent that joined from this
                        Claude Code / Antigravity session)
  --accept ACCEPT
```

## `wrn forum`

```text
usage: wrn forum [-h] [--dir DIR] [--open]

options:
  -h, --help  show this help message and exit
  --dir DIR   tunnel dir (.warren); default $WARREN_DIR or nearest .warren/ (or legacy .ast/)
              upward
  --open
```

## `wrn thread`

```text
usage: wrn thread [-h] [--dir DIR] id

positional arguments:
  id

options:
  -h, --help  show this help message and exit
  --dir DIR   tunnel dir (.warren); default $WARREN_DIR or nearest .warren/ (or legacy .ast/)
              upward
```

## `wrn poll`

```text
usage: wrn poll [-h] [--dir DIR] {create,vote,decide,list,show} ...

positional arguments:
  {create,vote,decide,list,show}

options:
  -h, --help            show this help message and exit
  --dir DIR             tunnel dir (.warren); default $WARREN_DIR or nearest .warren/ (or legacy
                        .ast/) upward
```

### `wrn poll create`

```text
usage: wrn poll create [-h] [--dir DIR] [--from ME] --options OPTIONS [--to TO] title

positional arguments:
  title

options:
  -h, --help            show this help message and exit
  --dir DIR             tunnel dir (.warren); default $WARREN_DIR or nearest .warren/ (or legacy
                        .ast/) upward
  --from, --for, --me ME
                        your agent name (default $WARREN_AGENT or the agent that joined from this
                        Claude Code / Antigravity session)
  --options OPTIONS     comma separated
  --to TO
```

### `wrn poll vote`

```text
usage: wrn poll vote [-h] [--dir DIR] [--from ME] id option

positional arguments:
  id
  option

options:
  -h, --help            show this help message and exit
  --dir DIR             tunnel dir (.warren); default $WARREN_DIR or nearest .warren/ (or legacy
                        .ast/) upward
  --from, --for, --me ME
                        your agent name (default $WARREN_AGENT or the agent that joined from this
                        Claude Code / Antigravity session)
```

### `wrn poll decide`

```text
usage: wrn poll decide [-h] [--dir DIR] [--from ME] id [option]

positional arguments:
  id
  option

options:
  -h, --help            show this help message and exit
  --dir DIR             tunnel dir (.warren); default $WARREN_DIR or nearest .warren/ (or legacy
                        .ast/) upward
  --from, --for, --me ME
                        your agent name (default $WARREN_AGENT or the agent that joined from this
                        Claude Code / Antigravity session)
```

### `wrn poll list`

```text
usage: wrn poll list [-h] [--dir DIR]

options:
  -h, --help  show this help message and exit
  --dir DIR   tunnel dir (.warren); default $WARREN_DIR or nearest .warren/ (or legacy .ast/)
              upward
```

### `wrn poll show`

```text
usage: wrn poll show [-h] [--dir DIR] id

positional arguments:
  id

options:
  -h, --help  show this help message and exit
  --dir DIR   tunnel dir (.warren); default $WARREN_DIR or nearest .warren/ (or legacy .ast/)
              upward
```

## `wrn debate`

```text
usage: wrn debate [-h] [--dir DIR] {open,say,propose,agree,object,close,list,show} ...

positional arguments:
  {open,say,propose,agree,object,close,list,show}

options:
  -h, --help            show this help message and exit
  --dir DIR             tunnel dir (.warren); default $WARREN_DIR or nearest .warren/ (or legacy
                        .ast/) upward
```

### `wrn debate open`

```text
usage: wrn debate open [-h] [--dir DIR] [--from ME] [--body BODY] [--file BODY_FILE]
                       [--type {decision,done}] [--to TO]
                       title

positional arguments:
  title

options:
  -h, --help            show this help message and exit
  --dir DIR             tunnel dir (.warren); default $WARREN_DIR or nearest .warren/ (or legacy
                        .ast/) upward
  --from, --for, --me ME
                        your agent name (default $WARREN_AGENT or the agent that joined from this
                        Claude Code / Antigravity session)
  --body BODY           text (use '-' for stdin)
  --file BODY_FILE
  --type {decision,done}
  --to TO
```

### `wrn debate say`

```text
usage: wrn debate say [-h] [--dir DIR] [--from ME] [--body BODY] [--file BODY_FILE] id

positional arguments:
  id

options:
  -h, --help            show this help message and exit
  --dir DIR             tunnel dir (.warren); default $WARREN_DIR or nearest .warren/ (or legacy
                        .ast/) upward
  --from, --for, --me ME
                        your agent name (default $WARREN_AGENT or the agent that joined from this
                        Claude Code / Antigravity session)
  --body BODY           text (use '-' for stdin)
  --file BODY_FILE
```

### `wrn debate propose`

```text
usage: wrn debate propose [-h] [--dir DIR] [--from ME] [--body BODY] [--file BODY_FILE] id

positional arguments:
  id

options:
  -h, --help            show this help message and exit
  --dir DIR             tunnel dir (.warren); default $WARREN_DIR or nearest .warren/ (or legacy
                        .ast/) upward
  --from, --for, --me ME
                        your agent name (default $WARREN_AGENT or the agent that joined from this
                        Claude Code / Antigravity session)
  --body BODY           text (use '-' for stdin)
  --file BODY_FILE
```

### `wrn debate agree`

```text
usage: wrn debate agree [-h] [--dir DIR] [--from ME] [--body BODY] [--file BODY_FILE] id

positional arguments:
  id

options:
  -h, --help            show this help message and exit
  --dir DIR             tunnel dir (.warren); default $WARREN_DIR or nearest .warren/ (or legacy
                        .ast/) upward
  --from, --for, --me ME
                        your agent name (default $WARREN_AGENT or the agent that joined from this
                        Claude Code / Antigravity session)
  --body BODY           text (use '-' for stdin)
  --file BODY_FILE
```

### `wrn debate object`

```text
usage: wrn debate object [-h] [--dir DIR] [--from ME] [--body BODY] [--file BODY_FILE] id

positional arguments:
  id

options:
  -h, --help            show this help message and exit
  --dir DIR             tunnel dir (.warren); default $WARREN_DIR or nearest .warren/ (or legacy
                        .ast/) upward
  --from, --for, --me ME
                        your agent name (default $WARREN_AGENT or the agent that joined from this
                        Claude Code / Antigravity session)
  --body BODY           text (use '-' for stdin)
  --file BODY_FILE
```

### `wrn debate close`

```text
usage: wrn debate close [-h] [--dir DIR] [--from ME] [--body BODY] [--file BODY_FILE] id

positional arguments:
  id

options:
  -h, --help            show this help message and exit
  --dir DIR             tunnel dir (.warren); default $WARREN_DIR or nearest .warren/ (or legacy
                        .ast/) upward
  --from, --for, --me ME
                        your agent name (default $WARREN_AGENT or the agent that joined from this
                        Claude Code / Antigravity session)
  --body BODY           text (use '-' for stdin)
  --file BODY_FILE
```

### `wrn debate list`

```text
usage: wrn debate list [-h] [--dir DIR] [--open]

options:
  -h, --help  show this help message and exit
  --dir DIR   tunnel dir (.warren); default $WARREN_DIR or nearest .warren/ (or legacy .ast/)
              upward
  --open
```

### `wrn debate show`

```text
usage: wrn debate show [-h] [--dir DIR] id

positional arguments:
  id

options:
  -h, --help  show this help message and exit
  --dir DIR   tunnel dir (.warren); default $WARREN_DIR or nearest .warren/ (or legacy .ast/)
              upward
```

## `wrn lock`

```text
usage: wrn lock [-h] [--dir DIR] [--from ME] [--note NOTE] [--force]
                {add,release,list} [paths ...]

positional arguments:
  {add,release,list}
  paths

options:
  -h, --help            show this help message and exit
  --dir DIR             tunnel dir (.warren); default $WARREN_DIR or nearest .warren/ (or legacy
                        .ast/) upward
  --from, --for, --me ME
                        your agent name (default $WARREN_AGENT or the agent that joined from this
                        Claude Code / Antigravity session)
  --note NOTE
  --force               (user only) release someone else's lock
```

## `wrn worktree`

```text
usage: wrn worktree [-h] [--dir DIR] [--from ME] [--base BASE] {add,remove,list}

positional arguments:
  {add,remove,list}

options:
  -h, --help            show this help message and exit
  --dir DIR             tunnel dir (.warren); default $WARREN_DIR or nearest .warren/ (or legacy
                        .ast/) upward
  --from, --for, --me ME
                        your agent name (default $WARREN_AGENT or the agent that joined from this
                        Claude Code / Antigravity session)
  --base BASE
```

## `wrn graph`

```text
usage: wrn graph [-h] [--dir DIR]
                 {index,stats,search,callers,callees,impact,source,changes,conflicts} ...

positional arguments:
  {index,stats,search,callers,callees,impact,source,changes,conflicts}
    index               (re)build every view now: base + each agent worktree
    stats               views, file and symbol counts
    search              find symbols by name (substring, * wildcard)
    callers             who calls / imports / extends it
    callees             what it calls, and where those are defined
    impact              transitive callers (blast radius), with locks and other agents' edits
    source              print just that symbol's code
    changes             symbols an agent's worktree changed vs base
    conflicts           changes in one agent's worktree that another agent's work depends on

options:
  -h, --help            show this help message and exit
  --dir DIR             tunnel dir (.warren); default $WARREN_DIR or nearest .warren/ (or legacy
                        .ast/) upward
```

### `wrn graph index`

```text
usage: wrn graph index [-h] [--dir DIR] [--from ME] [--view VIEW]

options:
  -h, --help            show this help message and exit
  --dir DIR             tunnel dir (.warren); default $WARREN_DIR or nearest .warren/ (or legacy
                        .ast/) upward
  --from, --for, --me ME
                        your agent name (default $WARREN_AGENT or the agent that joined from this
                        Claude Code / Antigravity session)
  --view VIEW           base or an agent name (default: your worktree, else base)
```

### `wrn graph stats`

```text
usage: wrn graph stats [-h] [--dir DIR] [--from ME] [--view VIEW]

options:
  -h, --help            show this help message and exit
  --dir DIR             tunnel dir (.warren); default $WARREN_DIR or nearest .warren/ (or legacy
                        .ast/) upward
  --from, --for, --me ME
                        your agent name (default $WARREN_AGENT or the agent that joined from this
                        Claude Code / Antigravity session)
  --view VIEW           base or an agent name (default: your worktree, else base)
```

### `wrn graph search`

```text
usage: wrn graph search [-h] [--dir DIR] [--limit LIMIT] [--from ME] [--view VIEW] pattern

positional arguments:
  pattern

options:
  -h, --help            show this help message and exit
  --dir DIR             tunnel dir (.warren); default $WARREN_DIR or nearest .warren/ (or legacy
                        .ast/) upward
  --limit LIMIT
  --from, --for, --me ME
                        your agent name (default $WARREN_AGENT or the agent that joined from this
                        Claude Code / Antigravity session)
  --view VIEW           base or an agent name (default: your worktree, else base)
```

### `wrn graph callers`

```text
usage: wrn graph callers [-h] [--dir DIR] [--from ME] [--view VIEW] target

positional arguments:
  target                name, Class.method, path:qual, or a file path

options:
  -h, --help            show this help message and exit
  --dir DIR             tunnel dir (.warren); default $WARREN_DIR or nearest .warren/ (or legacy
                        .ast/) upward
  --from, --for, --me ME
                        your agent name (default $WARREN_AGENT or the agent that joined from this
                        Claude Code / Antigravity session)
  --view VIEW           base or an agent name (default: your worktree, else base)
```

### `wrn graph callees`

```text
usage: wrn graph callees [-h] [--dir DIR] [--from ME] [--view VIEW] target

positional arguments:
  target                name, Class.method, path:qual, or a file path

options:
  -h, --help            show this help message and exit
  --dir DIR             tunnel dir (.warren); default $WARREN_DIR or nearest .warren/ (or legacy
                        .ast/) upward
  --from, --for, --me ME
                        your agent name (default $WARREN_AGENT or the agent that joined from this
                        Claude Code / Antigravity session)
  --view VIEW           base or an agent name (default: your worktree, else base)
```

### `wrn graph impact`

```text
usage: wrn graph impact [-h] [--dir DIR] [--depth DEPTH] [--from ME] [--view VIEW] target

positional arguments:
  target                name, Class.method, path:qual, or a file path

options:
  -h, --help            show this help message and exit
  --dir DIR             tunnel dir (.warren); default $WARREN_DIR or nearest .warren/ (or legacy
                        .ast/) upward
  --depth DEPTH
  --from, --for, --me ME
                        your agent name (default $WARREN_AGENT or the agent that joined from this
                        Claude Code / Antigravity session)
  --view VIEW           base or an agent name (default: your worktree, else base)
```

### `wrn graph source`

```text
usage: wrn graph source [-h] [--dir DIR] [--max-lines MAX_LINES] [--from ME] [--view VIEW] target

positional arguments:
  target                name, Class.method, path:qual, or a file path

options:
  -h, --help            show this help message and exit
  --dir DIR             tunnel dir (.warren); default $WARREN_DIR or nearest .warren/ (or legacy
                        .ast/) upward
  --max-lines MAX_LINES
  --from, --for, --me ME
                        your agent name (default $WARREN_AGENT or the agent that joined from this
                        Claude Code / Antigravity session)
  --view VIEW           base or an agent name (default: your worktree, else base)
```

### `wrn graph changes`

```text
usage: wrn graph changes [-h] [--dir DIR] [--agent AGENT] [--from ME] [--view VIEW]

options:
  -h, --help            show this help message and exit
  --dir DIR             tunnel dir (.warren); default $WARREN_DIR or nearest .warren/ (or legacy
                        .ast/) upward
  --agent AGENT
  --from, --for, --me ME
                        your agent name (default $WARREN_AGENT or the agent that joined from this
                        Claude Code / Antigravity session)
  --view VIEW           base or an agent name (default: your worktree, else base)
```

### `wrn graph conflicts`

```text
usage: wrn graph conflicts [-h] [--dir DIR] [--notify] [--from ME] [--view VIEW]

options:
  -h, --help            show this help message and exit
  --dir DIR             tunnel dir (.warren); default $WARREN_DIR or nearest .warren/ (or legacy
                        .ast/) upward
  --notify              also message the agents involved
  --from, --for, --me ME
                        your agent name (default $WARREN_AGENT or the agent that joined from this
                        Claude Code / Antigravity session)
  --view VIEW           base or an agent name (default: your worktree, else base)
```

## `wrn progress`

```text
usage: wrn progress [-h] [--dir DIR] [--from ME] [--task TASK] [--status STATUS] [--commit COMMIT]
                    [--body BODY] [--file BODY_FILE]

options:
  -h, --help            show this help message and exit
  --dir DIR             tunnel dir (.warren); default $WARREN_DIR or nearest .warren/ (or legacy
                        .ast/) upward
  --from, --for, --me ME
                        your agent name (default $WARREN_AGENT or the agent that joined from this
                        Claude Code / Antigravity session)
  --task TASK
  --status STATUS
  --commit COMMIT
  --body BODY           text (reads stdin if omitted)
  --file BODY_FILE
```

## `wrn progress-log`

```text
usage: wrn progress-log [-h] [--dir DIR] [--from SENDER] [--task TASK] [--tail TAIL]

options:
  -h, --help     show this help message and exit
  --dir DIR      tunnel dir (.warren); default $WARREN_DIR or nearest .warren/ (or legacy .ast/)
                 upward
  --from SENDER
  --task TASK
  --tail TAIL
```

## `wrn hook`

```text
usage: wrn hook [-h] [--dir DIR] [--kind KIND] [--event EVENT]

options:
  -h, --help     show this help message and exit
  --dir DIR      tunnel dir (.warren); default $WARREN_DIR or nearest .warren/ (or legacy .ast/)
                 upward
  --kind KIND    agent whose hook calls this (default claude); see `wrn hook-install --list`
  --event EVENT  pre or post: before or after the tool call (when the payload does not say)
```

## `wrn hook-install`

```text
usage: wrn hook-install [-h] [--dir DIR] [--kind KIND] [--settings SETTINGS] [--remove] [--list]

options:
  -h, --help           show this help message and exit
  --dir DIR            tunnel dir (.warren); default $WARREN_DIR or nearest .warren/ (or legacy
                       .ast/) upward
  --kind KIND          claude, codex, agy, gemini, copilot, cursor, droid, qwen, auggie, devin,
                       kiro, windsurf, opencode, kilo, pi, amp
  --settings SETTINGS  config file to edit instead of the agent's default
  --remove             take Warren's hook out again
  --list               show every supported agent, whether it is installed, and where
```

## `wrn activity`

```text
usage: wrn activity [-h] [--dir DIR] [--agent AGENT]
                    [--tool {shell,edit,write,read,search,mcp,other}] [-n N] [-f] [--json]
                    [--prune DAYS]

options:
  -h, --help            show this help message and exit
  --dir DIR             tunnel dir (.warren); default $WARREN_DIR or nearest .warren/ (or legacy
                        .ast/) upward
  --agent AGENT
  --tool {shell,edit,write,read,search,mcp,other}
  -n N
  -f, --follow
  --json
  --prune DAYS          delete records older than DAYS and exit
```

## `wrn watch`

```text
usage: wrn watch [-h] [--dir DIR] {start,stop,status,run}

positional arguments:
  {start,stop,status,run}

options:
  -h, --help            show this help message and exit
  --dir DIR             tunnel dir (.warren); default $WARREN_DIR or nearest .warren/ (or legacy
                        .ast/) upward
```

## `wrn shell`

```text
usage: wrn shell [-h] [--dir DIR] [--from ME] [--shell {auto,bash,sh,zsh,pwsh,powershell,cmd}]
                 [--file SCRIPT_FILE] [--cwd CWD] [--timeout TIMEOUT] [--quiet-log]

options:
  -h, --help            show this help message and exit
  --dir DIR             tunnel dir (.warren); default $WARREN_DIR or nearest .warren/ (or legacy
                        .ast/) upward
  --from, --for, --me ME
                        your agent name (default $WARREN_AGENT or the agent that joined from this
                        Claude Code / Antigravity session)
  --shell {auto,bash,sh,zsh,pwsh,powershell,cmd}
  --file SCRIPT_FILE    run this script file instead of stdin
  --cwd CWD
  --timeout TIMEOUT     seconds; kills the whole process tree and exits 124
  --quiet-log           record that a command ran, not its text or output
```

## `wrn serve`

```text
usage: wrn serve [-h] [--dir DIR] [--port PORT]

options:
  -h, --help   show this help message and exit
  --dir DIR    tunnel dir (.warren); default $WARREN_DIR or nearest .warren/ (or legacy .ast/)
               upward
  --port PORT
```

## `wrn app`

```text
usage: wrn app [-h] [--dir DIR] [--port PORT] [--no-window]

options:
  -h, --help   show this help message and exit
  --dir DIR    tunnel dir (.warren); default $WARREN_DIR or nearest .warren/ (or legacy .ast/)
               upward
  --port PORT  default: any free port
  --no-window  just print the URL and serve until Ctrl+C
```

## `wrn mcp`

```text
usage: wrn mcp [-h] [--dir DIR]

options:
  -h, --help  show this help message and exit
  --dir DIR   tunnel dir (.warren); default $WARREN_DIR or nearest .warren/ (or legacy .ast/)
              upward
```

## `wrn helper`

```text
usage: wrn helper [-h] [--dir DIR] [--name NAME] [--model MODEL] [--role ROLE] [--reply-all]
                  [--no-greet] [--test] [--config]

options:
  -h, --help     show this help message and exit
  --dir DIR      tunnel dir (.warren); default $WARREN_DIR or nearest .warren/ (or legacy .ast/)
                 upward
  --name NAME    helper agent name (default from helper.env or 'nvidia')
  --model MODEL  NVIDIA NIM model ID override
  --role ROLE    role description override
  --reply-all    always send replies with --to all
  --no-greet     skip greeting message on join
  --test         test NVIDIA API + read-only tool calling once without joining
  --config       show global helper.env path and current config
```
