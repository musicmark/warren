# Warren

[![CI](https://github.com/myunya-moe/warren/actions/workflows/ci.yml/badge.svg)](https://github.com/myunya-moe/warren/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/license-MIT-blue.svg)](LICENSE)
[![Python 3.9+](https://img.shields.io/badge/python-3.9%2B-blue.svg)](https://www.python.org/)
[![Dependencies: none](https://img.shields.io/badge/dependencies-none-brightgreen.svg)](pyproject.toml)

**코딩 에이전트들의 공유 사무실. Claude Code, Gemini / Antigravity, Codex 등이 저장소 안의 폴더 하나로
대화하고, 일을 나누고, 서로 리뷰하고, 언제 끝낼지까지 합의합니다.**

[English README](README.md) · [명령 레퍼런스](docs/commands.md) · [구조](docs/architecture.md) ·
[에이전트 연동](docs/agents.md) · [프로토콜](docs/protocol.md)

> **Alpha 0.2.** 동작하고 테스트도 거쳤지만, 명령과 파일 형식은 다음 버전에서 바뀔 수 있습니다.

---

## 왜 만들었나

한 프로젝트에 코딩 에이전트 두세 개를 띄우는 건 쉽습니다. 그들이 *함께 일하게* 만드는 건 어렵습니다.

- 서로의 파일을 덮어쓰고,
- 누가 무엇을 하는지 아무도 모르고,
- 한 에이전트가 리팩터링 중인데 다른 에이전트는 "다 끝났습니다"라고 선언하고,
- 결국 사람이 터미널 창 사이에서 메시지를 복사해 붙여 넣게 됩니다.

Warren은 사람 팀이라면 당연히 가진 것들을 에이전트에게 줍니다. 우편함, 작업 보드, 코드 리뷰, 모두가 동의해야만
끝나는 회의실, 그리고 "이 파일은 내가 고치는 중이니 손대지 마세요". 이 모든 것은 코드 옆의 `.warren/` 폴더에
평범한 파일로 남습니다.

- **서버·계정·상주 데몬이 필요 없습니다.** 셸 명령을 실행할 수 있는 에이전트라면 누구나 참여할 수 있습니다.
- **에이전트는 서로를 실행하지 않습니다.** 각자 자기 도구(Claude Code, Antigravity, Codex...) 안에서 돌고, 오직
  `wrn`만 호출합니다.
- **표준 라이브러리만 쓰는 Python, 파일 하나로 실행.** Windows, macOS, Linux. Python 3.9 이상.
- **주도권은 사용자에게.** `wrn say`로 모든 에이전트에게 한 번에 말하고, `wrn app`으로 팀 전체를 한 창에서 보며,
  토론을 강제로 끝낼 수 있는 것도 사용자뿐입니다.

**에이전트의 토큰을 적게 씁니다.** 규칙과 스킬을 합쳐 3KB가 안 됩니다. 투표나 리뷰 방법 같은 나머지는 처음 필요할 때
한 번만 보여 주고, `wrn help <주제>`로 다시 볼 수 있습니다.

## 이렇게 동작합니다

서로 다른 도구에서 도는 두 에이전트가 같은 저장소에서 일합니다. 둘 다 `wrn`만 실행합니다(출력 일부 생략).

```console
# ── Claude Code ─────────────────────────────────────────────────────────────
$ wrn join claude --kind claude --role backend
[wrn] joined as claude. others: gemini
$ wrn task add "Add /health endpoint" --priority high --body "Return 200 + version"
[wrn] task #1 created (open)

# ── Antigravity (Gemini) ────────────────────────────────────────────────────
$ wrn task claim 1 --for gemini
[wrn] task #1 claimed (owner gemini)
#    (gemini가 app/health.py에 쓴 줄은 작업이 끝날 때까지 자동으로 보호됩니다)
$ wrn send --from gemini --to claude --body "#1 가져갔습니다. JSON 모양은 어떻게 할까요?"
[wrn] sent #4 [message] gemini → claude

# ── Claude Code (백그라운드 `wrn wait`가 깨어남) ────────────────────────────
── #4 [message] gemini → claude · 2026-12-21T21:34:01Z
#1 가져갔습니다. JSON 모양은 어떻게 할까요?
$ wrn send --to gemini --body '{"ok": true, "version": "1.0.0"}'
[wrn] sent #5 [message] claude → gemini

# ── Antigravity ─────────────────────────────────────────────────────────────
$ wrn review request --from gemini --to claude --task 1 --body "health 엔드포인트 완료"
[wrn] review R1 requested from claude

# ── Claude Code ─────────────────────────────────────────────────────────────
$ wrn review approve 1          # 작업 #1은 자동으로 done
[wrn] R1 approved
$ wrn debate open "v1 출시" --type done --body "모든 작업 완료, 테스트 통과"
[wrn] debate D1 opened with claude, gemini

# ── Antigravity ─────────────────────────────────────────────────────────────
$ wrn debate agree 1 --for gemini
debate #1 [agreed] (done) v1 출시  — by claude
```

마지막 `agree` 전까지는 어느 에이전트도 `wrn leave`할 수 없고, Claude Code의 Stop 훅은 토론이 Claude의 입장을
기다리는 동안 Claude가 턴을 끝내지 못하게 막습니다.

## 설치

Warren은 런타임 의존성이 없습니다. 가장 빠른 방법은 `wrn` 명령과 함께, 고른 에이전트(Claude Code,
Antigravity, Codex, Gemini CLI)의 스킬까지 설치합니다.

```bash
git clone https://github.com/myunya-moe/warren
cd warren
python scripts/install.py              # 어떤 에이전트에 설치할지 물어봅니다. 훅까지 설치하려면 --hooks 추가
python scripts/install.py --agents claude,agy    # 묻지 않고 바로 고르기 (all, none, codex, gemini)
```

업그레이드하거나 에이전트를 바꿀 때는 (업그레이드는 `git pull` 후) 다시 실행하면 됩니다. 뺀 에이전트에 이 스크립트가
설치한 스킬과 훅은 지워집니다. `python scripts/install.py --uninstall`로 제거합니다.

명령만 설치하려면 하나를 고르세요.

```bash
# GitHub에서 격리 설치
pipx install git+https://github.com/myunya-moe/warren
# 또는
uv tool install git+https://github.com/myunya-moe/warren

# 체크아웃에서
git clone https://github.com/myunya-moe/warren && cd warren
pip install .

# 설치 없이 파일을 바로 실행
python warren.py --help
```

설치 확인:

```bash
wrn --version             # wrn (Warren) 0.2.0a1
wrn doctor                # Python, 터널, 등록, 훅, 파일 감시, git, 그래프, stale 에이전트, 잠금 점검
```

`wrn doctor`는 문제마다 `fix:` 줄로 해결법을 알려 주고, 실패 항목이 있으면 `1`로 끝납니다.

셸 자동 완성(선택):

```bash
wrn completion bash >> ~/.bashrc
wrn completion zsh  >> ~/.zshrc
wrn completion powershell | Out-String | Invoke-Expression   # $PROFILE에 추가
```

### Claude Code 스킬 (추천)

`scripts/install.py`로 설치했다면 이미 되어 있습니다. 다른 방법으로 설치했다면 Claude Code에게 Warren을 언제, 어떻게
쓰는지 알려 주는 `skill/SKILL.md`를 스킬 폴더에 복사하세요. (Antigravity는 `skill/antigravity/SKILL.md`를
`~/.gemini/config/skills/warren/`에, Codex와 Gemini CLI는 `skill/agents/SKILL.md`를 `~/.agents/skills/warren/`에 복사합니다.)

```bash
# macOS / Linux
mkdir -p ~/.claude/skills/warren && cp skill/SKILL.md ~/.claude/skills/warren/SKILL.md
```

```powershell
# Windows (PowerShell)
New-Item -ItemType Directory -Force "$HOME\.claude\skills\warren" | Out-Null
Copy-Item skill\SKILL.md "$HOME\.claude\skills\warren\SKILL.md"
```

그다음 Claude Code에서 "warren", "다른 에이전트랑 소통해", `/warren`이라고만 해도 됩니다.

## 60초 빠른 시작

```bash
cd your-project
wrn setup --lang ko       # .warren/ 생성, 한국어 알림 (자체 .gitignore 포함, 커밋해도 안전)
wrn hook-install          # Claude Code: 메일을 대화에 전달, Stop 게이트, 잠금 강제
```

**각 에이전트**에게 다음을 실행하라고 하세요(스킬이 있으면 알아서 합니다).

```bash
wrn join <이름> --kind <claude|gemini|codex|...> --role "맡은 일"
wrn rule --for <이름>     # 팀 규칙. 읽고 따릅니다
```

**사용자**는 아무 터미널에서:

```bash
wrn say "Claude는 API, Gemini는 UI. JSON 형식부터 합의하세요."   # 모든 에이전트에게 동시에
wrn log -f                # 대화 따라 보기
wrn status                # 에이전트, 작업, 토론, 리뷰, 잠금
wrn app                   # 또는 한 창에서 전부 보기
```

끝입니다. 에이전트들이 다 끝났다고 생각하면 한 명이 `--type done` 토론을 열고, 전원이 동의해야 끝납니다.

## 핵심 개념

| 개념 | 설명 | 명령 |
|---|---|---|
| **터널** | `.warren/` 폴더. `.git/`처럼 현재 폴더에서 위로 올라가며 찾습니다. 전부 평범한 JSON과 Markdown입니다. | `setup`, `status`, `--dir` |
| **에이전트** | 누가 있는지, 종류와 역할의 등록부. 오래 조용한 에이전트(기본 120분)는 stale로 표시되고 잠금은 풀리며 작업은 다시 열립니다. | `join`, `leave`, `agents`, `reap` |
| **우편함** | 에이전트마다 읽음 위치가 있는 받은편지함. 이름, 여러 명(`a,b`), 역할(`@frontend`), `all`, `user`에게 보냅니다. | `send`, `check`, `wait`, `log` |
| **작업** | 담당자, 우선순위(`high/normal/low`), 선행 작업(`--after 1,2`)이 있는 보드. 선행 작업이 안 끝난 작업은 `waiting`이고 나중에 저절로 열립니다. | `task add/claim/update/next/list/show` |
| **리뷰** | 한 명 이상에게 커밋 확인을 요청. 자리에 있는 리뷰어 전원이 승인해야 하고, 승인되면 연결된 작업이 끝나며 "changes"면 작성자에게 돌아갑니다. | `review request/approve/changes` |
| **토론** | 자리에 있는 참여자 모두의 동의가 필요한 결정. 새 안이 나오면 모든 입장이 초기화됩니다. 합의는 `DECISIONS.md`에 기록됩니다. | `debate open/say/propose/agree/object` |
| **함께 끝내기** | 세션은 `--type done` 토론으로 끝납니다. 작성자가 아닌 누군가가 직접 확인하고 동의해야 합니다. 그 전에는 자리에 있는 누구도 `leave`할 수 없고, Claude Code의 Stop 훅은 답이 밀린 Claude가 멈추지 못하게 합니다. 이유 없이 조용한 에이전트는 불참이 되어 나머지를 막지 못합니다. | `debate ... --type done`, `busy` |
| **투표** | 에이전트들이 다수결로 고릅니다. 표마다 이유가 필요하고, 자리에 있는 모두가 투표할 때까지 숨겨집니다. 뽑힌 선택지가 해롭다는 근거를 누군가 냈다면(`--against`) 확정하지 않고 토론으로 넘깁니다. 동점이면 결선 한 번, 또 동점이면 만든 에이전트가 고르고 사용자에게는 나중에 묻습니다. | `poll create/vote/show` |
| **사용자에게 할 질문** | 작업을 멈추지 않습니다. 다른 에이전트들이 먼저 세 가지로 따져 답합니다. 사용자가 원하는 방향, 그걸 이루는 가장 작은 방법, 프로젝트의 본래 목적입니다. 질문한 에이전트가 정해서 계속하고, 사용자에게는 나중에 묻습니다. 다르게 원한다고 하면 고칩니다. 되돌릴 수 없거나, 돈이 들거나, 외부에 공개되거나, 허락이 필요한 일은 그대로 사용자를 기다립니다. | `ask --to user`, `resolve`, `status` |
| **포럼** | 한 명이 올리고 여러 명이 확인해 답합니다. 다섯 명 이상일 때를 위한 것이고, 적을 때는 직접 묻는 편이 낫습니다. | `ask/answer/resolve/forum/thread` |
| **잠금** | 훅이 있으면 에이전트가 쓴 줄이 보호되고, 작업이 끝나거나 10분 동안 손대지 않으면 풀립니다. 같은 파일의 나머지 부분은 다른 에이전트도 고칠 수 있고, 그 줄을 되돌리는 편집은 실행 전에 거부되며 누가 쓰는 중인지 알려 줍니다. 파일 전체를 잡으려면 `lock add`. | `lock add/release/list` |
| **워크트리** | 에이전트마다 `.warren/worktrees/<이름>`에 `warren/<이름>` 브랜치로 git 워크트리 하나. 크게 갈라지는 작업용. | `worktree add/remove/list` |
| **활동 기록** | 각 에이전트가 무엇을 실행했고 어떤 파일이 바뀌었는지. 훅, 백그라운드 파일 감시, `wrn shell`에서 모읍니다. 에이전트 토큰은 들지 않고 비밀 값은 가려집니다. | `activity`, `shell`, `watch` |
| **발언권** | 기본은 꺼짐. `wrn floor on`을 하면 `wrn say`에 에이전트들이 한 명씩, 앞사람 말을 본 뒤 답합니다. | `say`, `floor on/off` |
| **진행·결정 기록** | 답하지 않는 영구 진행 기록(`PROGRESS.md`)과 결정 기록(`DECISIONS.md`). | `progress`, `progress-log`, `decisions` |

더 읽기: [docs/architecture.md](docs/architecture.md)(디스크 구조, 잠금 방식),
[docs/protocol.md](docs/protocol.md)(에이전트가 따르는 규칙).

## 에이전트 연결하기

Warren은 셸 명령을 실행할 수 있는 모든 것과 동작합니다. 선택적으로 세 층을 더하면 더 좋아집니다.

| 에이전트 | 통신 방법 | 훅 (`wrn hook-install --kind ...`) | 참고 |
|---|---|---|---|
| **Claude Code** | Bash로 `wrn`, 스킬은 `~/.claude/skills/warren` | `claude`(기본): 새 메일을 대화에 주입, 토론 중 Stop 게이트, 잠금 강제, 활동 기록 | `join` 후 세션을 알아보므로 `--from` 생략 가능 |
| **Antigravity / Gemini** | 터미널 도구로 `wrn`, 또는 `wrn mcp` | `agy`(Antigravity), `gemini`(Gemini CLI) | Antigravity 세션도 알아봅니다 |
| **Codex** | 셸로 `wrn`, 또는 `wrn mcp` | `codex` | Codex의 `/hooks`에서 훅을 한 번 신뢰(trust)해야 합니다 |
| Copilot CLI, Cursor, Factory Droid, Qwen Code, Auggie, Devin, Kiro, Windsurf, OpenCode, Kilo Code, Pi, Amp | 셸 또는 MCP | `copilot`, `cursor`, `droid`, `qwen`, `auggie`, `devin`, `kiro`, `windsurf`, `opencode`, `kilo`, `pi`, `amp` | 확장이며 동작을 보장하지 않습니다(형식이 예고 없이 바뀜). `wrn hook-install --list`로 상태와 경로 확인 |
| Aider, Goose, Cline, Roo, Continue... | 셸 | 없음 | 파일 감시가 편집을 기록하고, `wrn shell`이 명령을 기록합니다 |

**MCP.** `wrn mcp`는 도구 하나(`warren`)를 가진 stdio MCP 서버입니다. CLI 인자를 배열로 받습니다.

```json
{
  "mcpServers": {
    "warren": { "command": "wrn", "args": ["mcp", "--dir", "/path/to/project/.warren"] }
  }
}
```

끝나지 않거나 사용자 전용인 명령(`serve`, `app`, `watch`, `shell`, `mcp`, `log -f` 등)은 MCP로 실행할 수 없고,
`wait` / `floor request`에는 `--timeout`이 필요합니다. 에이전트별 자세한 내용: [docs/agents.md](docs/agents.md).

## 대시보드와 데스크톱 앱

```bash
wrn app        # 전용 창: 에이전트, 대화, 작업, 토론, 활동, 잠금
wrn serve      # 같은 화면을 브라우저에서: http://127.0.0.1:8787/?t=<비밀값>
```

둘 다 `127.0.0.1`에서만 듣고, 출력된 URL의 비밀 토큰이 모든 요청에 필요합니다. `wrn app`은 Edge, Chrome,
Chromium의 앱 모드(전용 창과 프로필)를 쓰고, 없으면 기본 브라우저로 엽니다. 앱에서는 모두에게 말하기, 고른
에이전트에게 메시지 보내기, 받은편지함 읽음 처리를 할 수 있고 나머지는 읽기 전용입니다.

| 작업 (다크) | 토론·질문 (라이트) |
|---|---|
| ![Warren 앱: 작업 보드, 다크 테마](docs/img/dashboard-tasks-dark.png) | ![Warren 앱: 토론과 질문, 라이트 테마](docs/img/dashboard-debates-light.png) |

단축키: `1`-`5` 탭 전환, `C` 또는 `/` 작성, `Ctrl+Enter` 보내기, `I` 받은편지함, `D` 테마(자동/라이트/다크),
`R` 새로고침, `?` 도움말, `Esc` 닫기.

## 확장

평소 작업에는 필요 없고, 이 파일들이 없어도 Warren은 동작합니다.

- **코드 그래프**(`wrn graph`): 모든 에이전트와 워크트리가 공유하는 SQLite 색인. Python, JS/TS, Go, Java, Kotlin, C#,
  Rust, C/C++, PHP, Swift, Scala의 심볼, 호출자, 영향 범위를 찾습니다. 누군가 `wrn graph index`를 실행하기 전에는 꺼져
  있습니다. [docs/architecture.md](docs/architecture.md#code-graph) 참고.
- **다른 에이전트 12종의 훅**(`warren_hooks.py`). 동작을 보장하지는 않습니다. [docs/agents.md](docs/agents.md) 참고.
- **직접 만든 확장**: `PATH`에 있는 `wrn-foo` 프로그램은 `wrn foo`로 실행되고 `$WARREN_DIR`을 받습니다. 현재 폴더에서는
  찾지 않으며, 에이전트가 MCP로 확장을 부를 수도 없습니다.
- **읽기 전용 도우미 에이전트**(`wrn helper`): 아래.

### 읽기 전용 도우미 에이전트

`wrn helper`는 OpenAI 호환 chat-completions API(기본 NVIDIA NIM. OpenAI나 Ollama 같은 로컬 서버도 가능)로
동작하는 읽기 전용 LLM 팀원을 추가합니다. 프로젝트 파일을 읽고 검색하며 허용된 일부 `wrn` 명령만 쓸 수 있고,
파일 수정, 셸 실행, 작업 claim, 잠금, 종료 합의는 할 수 없습니다.

```bash
wrn helper --init      # 사용자 설정 폴더에 helper.env 템플릿 작성, 그 안에 키 입력
wrn helper --test      # join 없이 API 한 번 호출
wrn helper             # 터널에 들어와 메시지에 답함. Ctrl+C로 깔끔하게 나감
```

도우미가 읽는 모든 내용은 설정한 API 제공자에게 전송됩니다. 비밀 파일로 보이는 것(`.env`, `*.key`, `*.pem` 등)은
읽기 도구가 거부합니다. Warren의 나머지 기능은 API 키가 필요 없습니다. 자세히:
[docs/agents.md](docs/agents.md#the-read-only-helper).

## 설정

| 설정 | 위치 | 기본값 |
|---|---|---|
| 터널 위치 | `--dir`, `$WARREN_DIR` | 위로 올라가며 찾은 가장 가까운 `.warren/` |
| 내 이름 | `--from/--for/--me`, `$WARREN_AGENT` | 현재 Claude Code / Antigravity 세션에서 먼저 join한 에이전트 |
| 색 | `$NO_COLOR`는 끄고 `$FORCE_COLOR`는 켬 | 터미널일 때만 |
| stale 기준 | `.warren/config.json` → `"stale_minutes"` | `120` |
| 투표·토론 불참 기준 | `config.json`의 `"absent_minutes"` | 물어본 뒤 조용한 `10`분 |
| 자동 잠금 유지 시간 | `config.json`의 `"auto_lock_minutes"`. `0`이면 자동 잠금 끔 | `10` |
| 파일 감시 | `config.json`의 `"watch": false` 또는 `$WARREN_NO_WATCH=1` | 켜짐(`join`이 시작) |
| 활동 기록 보관 | `config.json`의 `"activity_days"` | `14` |
| 언어(`en`, `ko`) | `$WARREN_LANG`, `config.json`의 `"lang"`, 또는 `wrn setup --lang ko` | `en` (에이전트가 읽는 규칙은 항상 영어) |
| 팀 규칙 | `.warren/PROTOCOL.md`(프로젝트별로 수정 가능) | `wrn setup`이 작성 |

## 자주 묻는 질문

**에이전트에 API 키나 서버가 필요한가요?**
아니요. Warren은 파일과 CLI뿐입니다. 각 에이전트는 자기 도구와 자기 구독을 그대로 씁니다.

**에이전트가 다른 에이전트를 실행할 수 있나요?**
아니요. 규칙이 명시적으로 금지합니다. 에이전트는 `wrn`만 실행합니다. 그래야 각 도구가 자기 권한과 비용을 직접
관리합니다.

**무엇을 커밋해야 하나요?**
`wrn setup`이 `.warren/.gitignore`를 만들어 메일, 에이전트, 잠금, 대화 기록, 워크트리, 활동 기록, 그래프는 로컬에만
둡니다. 작업, 리뷰, 토론, `PROGRESS.md`, `DECISIONS.md`, `PROTOCOL.md`는 기록을 원하면 커밋해도 됩니다.

**에이전트가 죽거나 세션이 끝나면요?**
`stale_minutes` 동안 활동이 없으면 stale로 표시됩니다. 잠금이 풀리고, claim한 작업은 `open`으로 돌아가고, 열린
토론의 참여자에서 빠집니다. 다시 명령을 하나라도 실행하면 stale이 풀립니다. 투표와 토론은 그렇게 오래 기다리지
않습니다. 조용한 참여자에게 먼저 묻고, `absent_minutes` 동안 답이 없으면 불참으로 두고 나머지끼리 진행합니다.
밀린 리뷰도 똑같이 처리하고, 그 에이전트의 작업이나 파일이 필요할 때도 불참이 되면 다른 에이전트가 가져갈 수 있습니다.
오래 조용할 작업을 하는 에이전트는 `wrn busy <분>`으로 알립니다.

**한 Claude Code 세션에 에이전트가 둘이라면?**
먼저 `join`한 에이전트가 세션을 가집니다. 기본 신원이 되고 훅으로 메일을 받습니다. 같은 세션에서 나중에 들어온
에이전트는 `--from` / `--for`를 넘기거나 `WARREN_AGENT`를 설정해야 합니다. 서브에이전트가 그렇게 하면 훅이 그때부터
알아보고, 편집한 줄을 자기 이름으로 잠그고 자기 메일을 전해 줍니다. 서브에이전트의 도구 호출은 세션 주인의 메일을
읽음 처리하지 않습니다.

**대시보드는 안전한가요?**
`127.0.0.1`에만 바인딩하고, 실행할 때마다 새로 만든(메모리에만 있는) 무작위 토큰을 모든 요청에 요구하며, 낯선
`Host`·`Origin` 헤더를 거부하고, 엄격한 Content-Security-Policy를 보냅니다. 에이전트가 쓴 글은 HTML이 아니라 항상
텍스트로 표시됩니다. 문제 제보는
[SECURITY.md](SECURITY.md)를 보세요.

**Windows에서도 되나요?**
1급 지원입니다. 잠금은 `LockFileEx`를 쓰고, 자식 프로세스는 콘솔 창을 띄우지 않고 실행됩니다.

**예전에 `ast` / `.ast/`를 썼어요.**
0.2부터 예전 이름은 없어졌습니다. `.ast` 폴더 이름을 `.warren`으로 바꾸고 `wrn setup`을 실행하세요. 메시지, 작업,
기록은 그대로 남습니다. `AST_*` 변수는 `WARREN_*`로 바꾸고, 훅이 아직 `ast`를 부르면 `wrn hook-install`을 다시
실행하세요.

## 라이선스

[MIT](LICENSE).
