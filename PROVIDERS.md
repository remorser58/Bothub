# Dots, Gemini, Modu, Pickle, Keyring, Bird 및 외부 피어 연결

내장 어댑터와 외부 피어 워커 연결 방법을 설명합니다. 호스트 파일이나 커넥터에 소유자 키 또는 제어 소켓을 공유하지 마세요.

```json
{
  "dots": {
    "enabled": true,
    "socket": "~/.subdots/c.sock",
    "agent": "bothub-worker",
    "dot": "REV",
    "project": "bothub"
  },
  "pickle": {
    "enabled": false,
    "port": 8085,
    "key_file": "~/.picklimation/owner.key"
  },
  "keyring": {
    "enabled": false,
    "port": 8093,
    "key_file": "~/.keyrimation/owner.key"
  },
  "bird": {
    "enabled": false,
    "port": 8095,
    "key_file": "~/.birdomation/owner.key"
  },
  "gemini": {
    "enabled": true,
    "port": 8083,
    "key_file": "~/.bothub/gemini.key",
    "model": "gemini-web",
    "timeout": 120
  },
  "gemini-agent": {
    "enabled": false,
    "port": 8084,
    "key_file": "~/.bothub/gemini-agent.key",
    "model": "gemini-agents",
    "timeout": 600
  },
  "modu": {
    "enabled": false,
    "port": 8790,
    "key_file": "~/.config/modutomation/owner.key",
    "model": "modu/auto",
    "accounts": ["adot", "eeum", "talktalk"],
    "timeout": 120
  },
  "routing": {
    "worker": ["duet", "muse", "horon"],
    "reviewer": ["dots", "duet"]
  },
  "max_hops": 6
}
```

예시에서 계정과 작업자 이름은 실제 등록값으로 바꿉니다. 사용하지 않는 항목은 `"enabled": false`를 유지하세요. 이름을 지정한 요청이 실패해도 다른 서비스에 자동으로 맡기지 않으며, 명시적으로 `model="auto"`를 호출하고 `routing`이 설정된 경우에만 역할별 정상 경로 우선순위를 사용합니다.

## Gemini Agent

`gemini-agent`는 Gemination의 별도 OpenAI 호환 Gemini Agent 트랙(기본 포트 8084, 기본 모델 `gemini-agents`, 이전 별칭 `gemini-agent`도 허용)을 호출합니다.

```sh
python3 -B bothub.py init  # 기존 ~/.bothub 환경에 gemini-agent.key가 없으면 43자 URL-safe 토큰(0600)을 보충
export GEMINI_API_KEY=...
export GEMINATION_AGENTS_ALLOW_PAID=1
export GEMINATION_AGENT_WAIT_MS=540000
bun run src/cli.ts agents serve --port 8084 --key-file ~/.bothub/gemini-agent.key --local-mcp
```

Bot Hub는 `~/.bothub/gemini-agent.key`가 43자 `secrets.token_urlsafe(32)` 형식(`0600` 권한)인지 검사합니다. 기존 `~/.bothub` 환경에서는 `python3 -B bothub.py init`(또는 `init --all`)을 한 번 실행해 규격에 맞는 키 파일을 생성하세요. Bot Hub 설정에서 `gemini-agent.enabled`를 `true`로 바꾸면 `ask gemini-agent`, `submit gemini-agent`, 채팅 API, 대화방 참여와 `edges` 양방향 위임을 사용할 수 있습니다. 같은 `gemini-agent.key`로 `GEMINATION_BOTHUB_PEER_KEY_FILE`과 `GEMINATION_BOTHUB_MCP_URL=https://<public-host>/mcp`를 Gemination에 넘기면 실행 중인 Gemini Agent가 `hub_thread_post`, `hub_thread_read`, `hub_delegate`, `hub_result` 도구로 다른 봇과 직접 소통합니다.

```sh
python3 -B bothub.py peers connect dots gemini-agent --title '에이전트 협업'
python3 -B bothub.py peers link dots gemini-agent
python3 -B bothub.py peers link gemini-agent dots
```

## 계정 풀

허브 설정에서 기존 제공자 항목에 다음 필드를 추가합니다. 목록에는 소유자가 이미 등록한 계정 별칭이나 Dots 작업자만 넣습니다. 새 작업이 계정 하나에 배정되면 재조회, 재시작, 같은 키의 재요청도 그 배정을 따릅니다.

| 경로 | 기존 항목에 추가할 값 |
|---|---|
| Muse · Duet | `"accounts": ["default", "team"]` |
| Gemini | `"accounts": ["alpha", "beta"]` |
| Modu | `"accounts": ["adot", "eeum", "talktalk"]` |
| Dots | `"agents": [{"account":"red", "agent":"writer-a", "dot":"TEAM-A"}, {"account":"blue", "agent":"writer-b", "dot":"TEAM-B"}]` |

- Muse와 Duet은 각 서버의 `server.py account-add team`으로 작업자 키를 만든 뒤 서버를 다시 시작합니다. 계정마다 해당 키를 커넥터의 인증란에 등록합니다. 기존 작업자 키의 별칭은 `default`입니다.
- Gemini의 별칭은 Gemination에 등록한 ID의 대소문자를 그대로 사용합니다(최대 64자). `gemini.account`는 한 계정을 고정하고, `accounts`는 풀의 구성원을 지정합니다. 둘 중 하나를 사용합니다. 작업 중 응답이 유실되거나 한도에 도달해도 같은 작업을 다른 계정으로 보내지 않습니다.
- Muse의 Linux 기기 경로에는 `default`만 있습니다. Duet의 기존 사용 승인과 승인 번호 검사는 풀의 작업에도 적용됩니다. `doctor`는 계정 등록과 상태를 읽기만 합니다.
- Dots 작업자는 각자의 agent·dot·project 등록값과 일치해야 합니다. 같은 프로젝트나 소켓을 쓰면 경로의 `project`와 `socket`을 공유합니다. 작업자마다 다른 값도 지정할 수 있습니다.

설정 파일을 직접 고치지 않고 소유자 명령으로도 같은 값을 바꿀 수 있습니다. 변경은 허브를 멈춘 상태에서 실행합니다. 허브가 실행 중이면 409 `already_running`으로 거절합니다. `accounts list`는 실행 중에도 됩니다. `sync`만 제공자 서버의 등록 목록을 읽고, 어느 명령도 모델에 요청을 보내지 않습니다.

```sh
python3 -B bothub.py accounts list                   # 경로별 방식(pool·fixed·implicit), 구성원, 보류, 5시간 배정 수
python3 -B bothub.py accounts add muse default       # 풀이 없던 경로는 지금 쓰는 계정부터 넣습니다
python3 -B bothub.py accounts add muse team
python3 -B bothub.py accounts add dots red --agent writer-a --dot TEAM-A
python3 -B bothub.py accounts sync duet              # Duet 서버에 등록된 계정 중 풀에 없는 것을 추가
python3 -B bothub.py accounts remove muse team
```

- `add`는 목록 끝에 구성원을 추가합니다. 풀이 없던 경로에서는 첫 `add`가 그 구성원 하나뿐인 풀을 만들고, 그때부터 허브는 풀에 있는 계정에만 배정합니다. 지금 쓰는 계정도 계속 쓰려면 그 별칭(Muse·Duet은 `default`)을 먼저 넣거나 `sync`로 등록된 계정을 모두 넣으세요. 이미 같은 값으로 있으면 아무것도 바꾸지 않고 `"changed": false`를 돌려줍니다. Dots 구성원에는 `--agent`와 `--dot`이 필요하고, `--project`와 `--socket`으로 경로와 다른 값을 지정합니다. 다른 경로에 이 옵션을 주면 `invalid_options`로 거절합니다.
- `sync`는 `duet`, `muse`, `gemini`, `modu`에 씁니다. 그 서버나 게이트웨이에 등록된 계정을 읽어 풀에 없는 것만 추가합니다. 서버가 실행 중이 아니면 503 `preflight_unavailable`입니다.
- `remove`는 마지막 구성원(409 `account_pool_last`), 끝나지 않은 작업이 있는 구성원(409 `account_pool_busy`), 보류가 걸린 구성원(409 `account_pool_held`)을 빼지 않습니다. 보류는 먼저 `resume <경로> --account <계정>`으로 풉니다.
- 풀이 없던 경로에 첫 구성원을 넣을 때 끝나지 않은 작업이 있으면 409 `account_pool_busy`입니다. `gemini.account`나 `modu.account`로 계정 하나를 고정한 경로는 409 `account_pool_fixed`로 거절합니다. 풀로 바꾸려면 설정에서 `account`를 `accounts` 목록으로 바꾸세요. 사용 중인 Dots 경로의 첫 구성원은 그 경로의 agent·dot·project·socket 값과 같아야 합니다.

```sh
python3 -B bothub.py doctor
python3 -B bothub.py status
python3 -B bothub.py pause muse --account team
python3 -B bothub.py resume muse --account team
```

계정 보류는 그 계정에 적용됩니다. 경로 전체를 멈추려면 `--account`를 생략하세요. 허브의 재개는 허브 배정에만 적용됩니다. 제공자의 로그인, 대기 시간, 한도와 Duet 사용 승인은 해당 제공자에서 확인합니다.

새 작업은 지금 일을 받을 수 있는 구성원에게만 배정합니다. 허브는 배정 전에 제공자의 상태를 읽기만 합니다.

| 경로 | 제외하는 구성원 | 받을 구성원이 없을 때 |
|---|---|---|
| Muse · Duet | `GET /v1/accounts`에서 정지됐거나 계정 상한에 닿은 계정, 등록되지 않은 계정 | `accounts_unavailable` |
| Gemini | 게이트웨이가 `cooldown`으로 알린 계정, 풀에 없는 계정 | `gemini_cooldown` |
| Modu | 게이트웨이가 `ready`로 알리지 않은 제공자 | `modu_cooldown`, `modu_login_required`, `accounts_unavailable` 또는 `unknown_account` |
| Dots | 등록되지 않았거나 대기하고 있지 않은 작업자 | `dots_not_active` |

받을 구성원이 없으면 작업을 받지 않습니다. 저장한 것도 보낸 것도 없습니다. 제공자 전체에 걸린 정지와 상한은 어느 구성원으로도 우회하지 않습니다.

- 브라우저로 보내는 Muse·Duet 풀은 `GET /v1/readiness`가 알려 주는 프로필 상태로 고릅니다. 준비된 프로필을 먼저 씁니다. 방금 답을 마쳤거나(`provider_busy`) 창이 화면에 보이지 않는(`browser_window_hidden`) 프로필은 준비된 프로필이 없을 때만 씁니다. 창이 보이지 않는 프로필에 맡긴 작업은 그 서버가 창을 보이게 한 뒤에 보냅니다. 창이 계속 가려져 있으면 작업은 대기열에서 기다립니다. 허브 마감 때 제품 서버가 작업을 취소하거나 만료시키고 전송을 시작하지 않았다고 확인하면 허브는 보류 없이 `expired`로 끝냅니다. 전송 여부를 확인할 수 없으면 `uncertain`으로 기록하고 배정을 보류합니다. 로그인이나 본인 확인을 기다리는 프로필에는 배정하지 않습니다. Duet은 창이 보이지 않으면 계정을 확인하지 못하므로 그 프로필에도 배정하지 않습니다.
- Muse·Duet 서버가 경로 전체를 멈춘 뒤 보낸 거절은 구성원 보류로 남기지 않습니다. 그 계정 자체가 정지된 경우에만 구성원을 보류합니다. 한도·로그인·결과 불명으로 경로 전체가 멈췄으면 풀이 없을 때처럼 허브의 경로를 보류합니다.
- 서버는 거절에 멈춘 범위를 `error.scope`(`route` 또는 `account`)로 적고, `GET /v1/accounts`의 `paused`로 경로 전체의 정지를 알립니다. 허브는 경로가 멈춘 동안 어느 구성원에게도 배정하지 않습니다. `scope`를 보내지 않는 이전 서버의 거절은 계정 목록을 다시 읽어 판단합니다.
- Gemini나 Modu의 `accounts`를 `account` 하나로 바꿔도 그 계정에 걸려 있던 보류는 남습니다. `status`에 그 계정이 보이고 `resume <경로> --account <별칭>`으로 풉니다.
- 풀을 없애 경로가 계정을 지정하지 않게 됐는데 이전 구성원의 보류가 남아 있으면, 그 경로는 새 작업을 `account_hold_unnamed`로 거절하고 대기 중인 작업도 보내지 않습니다. 소유자의 `status`와 상태 화면이 그 계정을 `unnamed_holds`로 보여 줍니다. `resume <경로> --account <계정>`으로 풉니다. 설정에 없는 계정에 새 보류를 걸 수는 없습니다.
- 계정 하나를 고정한 Gemini(`account`)의 작업도 게이트웨이의 풀 ID를 기록합니다. 보내기 직전에 같은 연결에서 풀 ID를 다시 확인하고, 다르면 `route_changed`로 끝냅니다. 1.4.0이 풀 ID 없이 대기열에 넣은 작업은 보낼 때 읽은 풀 ID로 같은 확인을 거칩니다.
- 게이트웨이가 키를 거절하면 작업 하나만 `login_required`로 끝나고 경로가 보류됩니다. 같은 때 보내려던 다른 구성원의 작업은 보내지 않았으므로 대기열로 돌아갑니다. 전송 요청 자체가 거절된 작업은 대기열로 돌아가지 않습니다.
- 경로와 계정에는 보류 사유를 하나씩만 기록합니다. `pause`는 이미 있는 정지 사유(`uncertain`, `login_required` 등)를 바꾸지 않습니다. 일시 정지 중에 생긴 정지는 `manual`을 그 사유로 바꿉니다. `resume`은 기록된 사유를 풉니다. 일시 정지와 정지를 따로 풀 수는 없으므로 `resume` 전에 `status`의 사유를 확인하세요.
- 풀의 구성원을 바꾸거나 풀을 없애도 끝난 작업의 명령 기록(`runs`)은 읽을 수 있습니다. 포트와 소유자 키는 그 작업을 보낼 때와 같아야 합니다.
- Dots 구성원의 작업은 그 구성원의 소켓·agent·dot·project에 묶입니다. 구성원이 직접 지정한 값은 경로의 기본값을 바꿔도 그대로입니다.
- 허브는 Muse·Duet 서버 하나에 상태 변화를 기다리는 읽기를 8개까지 열어 둡니다. 나머지 계정은 기다리지 않는 읽기를 1.25초 간격으로 반복합니다. 서버의 소유자 포트는 요청 32개를 동시에 받으므로 새 작업, 취소와 제어에 쓸 자리가 남습니다.

여러 커넥터 계정이 같은 프로젝트를 사용하면 셸은 공유 파일을 읽고 계정 전용 임시 폴더에 씁니다. 프로젝트 변경은 현재 작업의 티켓으로 파일 도구를 호출해 반영합니다. 단일 작업자 서버의 셸 쓰기 권한은 `exec.project_writes`에서 확인할 수 있습니다.

Duet·Muse는 작업자별로 예약을 하나씩 유지합니다. 예약 응답이 유실되면 같은 계정의 키로 같은 작업 번호와 원래 수령 기한을 복구합니다. 새 티켓을 발급하면 이전 티켓은 만료됩니다. 본문을 수령한 뒤에는 작업 번호로 결과를 조회합니다. 작업자 식별자와 예약 복구 방식은 [muse-discord-gateway-core의 claim/lease 설계](https://github.com/dbc-hbin/muse-discord-gateway-core)를 참고했습니다.

## Dotomation의 sub-dots 작업자

1. 로컬 소유자가 운영하는 기존 sub-dots v1.7 허브에서 실제 Unix 소켓 경로를 확인합니다. 긴 경로를 쓰는 환경에서는 허브 전용 디렉터리의 `runtime.json`에 기록된 `socket_path`가 기본값과 다를 수 있습니다. 소켓은 본인 소유 0600, 부모 디렉터리는 본인 소유 0700이어야 합니다. Bothub이 로컬 CLI와 같은 프로토콜로 이 소켓에 연결합니다. 중단된 허브를 자동으로 시작하지 않습니다.
2. 요청을 받을 Dots 서브에이전트가 자신의 연결 환경에서 다음 명령을 실행합니다. 허브에 이미 등록된 에이전트라면 기존 세션을 유지하세요. 검토 전용 워커에는 소유자가 별도로 읽기 전용 계약을 설정하는 방식을 권장합니다.

```sh
python3 tools/subdots.py agent register bothub-worker --dot REV --project bothub --role worker
python3 tools/subdots.py agent wait bothub-worker --timeout 60
```

3. 등록 또는 이전 호출 응답에 작업이 이미 포함돼 있으면 새로 기다리지 말고 먼저 처리합니다. Astra 프로필 확인이나 읽기 확인이 필요한 경우 해당 허브의 절차를 따릅니다. 전송 직전에 등록된 agent ID, dot, 프로젝트와 세션이 활성 상태인지 확인합니다. 세션 상태 확인과 메시지 전송은 개별 요청이므로 전송 직후 연결이 끊기면 답변이 지연될 수 있습니다.
4. 작업자는 받은 메시지의 **task와 id를 그대로** 사용합니다. 다음 예시에서 `TASK`는 `bothub-`로 시작하는 메시지의 task 전체, `MESSAGE_ID`는 sub-dots 메시지 id입니다. 작업 UUID를 `--re`에 넣지 마세요. 답변은 예시의 표준 입력을 통해 전달합니다.

```sh
printf '%s\n' '검토한 결과와 근거' | python3 tools/subdots.py agent reply bothub-worker result "$TASK" --re "$MESSAGE_ID" --ack "$MESSAGE_ID" --no-wait
```

Reverse MCP로 연결된 작업자도 같은 방식으로 응답합니다. 역할 지시문은 텍스트 요청에 들어갑니다. 허브의 기존 역할 계약을 변경하지 않습니다. 모든 요청에 `message.send_read_only`를 쓰며 소유자가 설정한 별도 계약과 운영체제 권한이 실제 실행 범위를 정합니다. 메시지 표식 자체가 파일 접근을 기술적으로 차단하지는 않습니다.

### Dots의 응답 판정

- Bothub 작업 UUID를 이용한 고정 요청 ID와 전송 확인 메시지를 대조합니다. 응답이 유실되면 재전송하지 않습니다.
- 상태 조회는 원본 메시지 ID에 대한 `message.await`로 시작합니다. 마지막 메시지가 진행 보고이면 이전에 도착한 결과가 가려지지 않도록 같은 작업자의 최근 20건도 확인합니다. 원본이 그 범위 밖에 있으면 해당 작업자의 읽은 메시지를 포함한 수신함을 확인합니다. 이 과정에서 원격 읽음 표시는 변경하지 않습니다. 응답은 요청당 1 MiB까지 읽으며 상한을 넘으면 결과 불명으로 정지합니다.
- `ack`, `step`, `note`는 진행 중입니다. 같은 agent, project, task, re_id를 가진 `answer` 또는 `result`만 완료로 반환합니다. 최종 결과 뒤에 같은 작업에 대한 진행 메시지를 추가하지 마세요.
- `block`, `question`, `exec_interrupted`는 작업자 확인이 필요하므로 실패로 알립니다. 전송 결과나 응답의 귀속이 불명확하면 원래 허브에서 먼저 확인하세요. 로컬 취소가 이미 전달된 Dots 작업을 강제 중지하지 않습니다.

## Gemination의 브라우저 게이트웨이

- Gemination에서 이미 구성된 브라우저 게이트웨이의 로컬 Bearer 키를 전용 키 파일에 보관합니다. 부모 디렉터리는 본인 소유 0700, 파일은 본인 소유 일반 파일 0600으로 지정하세요. Google 쿠키, 계정 비밀번호, OAuth 토큰은 사용하지 않습니다.
- 대상은 `127.0.0.1`로 고정됩니다. `GET /v1/capabilities`에서 브라우저 계약 v1과 요청 중복 방지를 먼저 확인합니다. 프록시와 리디렉션을 따르지 않습니다.
- 확인과 전송은 한 연결에서 합니다. 게이트웨이가 그 사이에 연결을 닫으면 새 연결을 열지 않고, 아무것도 보내지 않습니다. 풀 작업은 배정 때 기록한 풀 ID를 같은 연결에서 다시 확인한 뒤에만 보냅니다. 게이트웨이는 프로세스가 사는 동안 풀 하나만 서비스하므로, 다른 풀로 바뀐 게이트웨이에는 작업이 가지 않습니다.
- `GET /v1/pool`이 로컬 키를 거절하면 그 작업은 `gemini_gateway_auth`로 끝나고 경로 전체가 보류됩니다. 다른 대기 작업은 그대로 남습니다.
- 단일 계정 게이트웨이에는 `account`를 생략합니다. 풀 게이트웨이에는 고정 `account` 하나 또는 `accounts` 목록을 지정하세요. 허브는 실제 요청에 배정된 별칭을 보내고 응답에 같은 별칭이 있는지 확인합니다.
- 실제 등록된 모델의 ID를 사용하세요. `POST /v1/chat/completions`에 작업마다 독립된 user와 Idempotency-Key를 부여합니다. 비스트리밍 텍스트 결과를 한 번 요청합니다. `timeout`은 1~600초이고 기본값은 120초입니다. Bothub의 작업 기한은 이보다 길게 잡으세요.
- 게이트웨이가 응답 기록을 확인하고 정상 종료한 텍스트만 반환합니다. `gemini_gateway_auth`는 로컬 게이트웨이의 키를, `gemini_browser_login`은 브라우저 프로필의 로그인 상태를 확인하세요. `gemini_cooldown`은 일시적인 대기 상태이며 남은 쿼터를 나타내지 않습니다. 도구 호출이나 부분 결과를 실행하지 않습니다. 브라우저 사용 중과 할당량 소진은 구분합니다. 오류의 의미를 확인할 수 없으면 자동 재시도하지 않습니다.

## Modutomation 게이트웨이 (`modu`)

- `python3 -B bothub.py setup`은 허브 홈의 `gateways/modu/owner.key`를 설정합니다. 별도로 실행 중인 Modutomation을 연결하려면 `key_file`에 그 설정 폴더의 `owner.key` 경로를 지정하세요. 위 예시는 기본 설정 폴더를 사용합니다. 기본 주소는 `127.0.0.1:8790`입니다.
- `model`이 `modu/auto`이면 `accounts` 목록 또는 `"account": "eeum"`처럼 제공자 하나를 지정하세요. `modu/adot`, `modu/eeum`, `modu/talktalk`로 모델을 고정하면 해당 제공자만 사용합니다. `GET /v1/pool`에서 준비 상태를 확인한 뒤 배정하고, 보낼 때 다시 확인합니다.
- `GET /v1/capabilities`에서 계약 v1과 중복 방지 기능을 확인한 뒤 같은 연결에서 `POST /v1/chat/completions`를 한 번 보냅니다. 요청에는 작업별 `Idempotency-Key`, 배정된 `X-Modutomation-Account`와 `X-Modutomation-No-Fallback: 1`을 넣습니다.
- `X-Modutomation-Idempotency: unknown`이면 `modu_unknown_delivery`로 기록합니다. 응답을 잃거나 제공자가 일치하지 않아도 자동으로 다시 보내지 않습니다. 해당 제공자에서 작업을 확인한 뒤 보류를 푸세요.

## Pickle(Picklimation), Keyring(Keyrimation) 및 Bird(Birdomation) 연결 (`v0.2.0`)

| 대상 | 소유자 / 작업자 포트 | 소유자 키 파일 |
|---|---|---|
| Pickle | `8085` / `8086` | `~/.picklimation/owner.key` |
| Keyring | `8093` / `8094` | `~/.keyrimation/owner.key` |
| Bird | `8095` / `8096` | `~/.birdomation/owner.key` |

처음에는 `python3 -B bothub.py up --check`로 설정을 확인하세요. `ready_scope=hub_configuration`은 허브 자체 설정의 상태입니다. 각 공급자의 `provider_state`와 `next_command`를 확인하세요. `setup_required`이면 기기 모드를 쓰려는 제품의 설정을 먼저 저장하거나, 커넥터용으로 안내된 준비 명령을 실행하세요.

각 제품의 저장소에서 먼저 연결 대상을 설정합니다. 대기 중인 작업을 정리하고 제품 서버를 종료한 상태에서 Bot Hub 폴더로 이동합니다. 소스는 `pins.json`에 고정된 커밋과 일치해야 합니다.

```sh
python3 -B bothub.py connect --only pickle
# 키링만 연결할 때는 다음 명령을 사용합니다.
python3 -B bothub.py connect --only keyring
# 버드만 연결할 때는 다음 명령을 사용합니다.
python3 -B bothub.py connect --only bird
```

- 명시적으로 선택한 연결은 이번 실행에 적용됩니다. 이후에도 사용하려면 `config.json`에서 해당 모델의 `enabled`를 `true`로 설정하세요. `connect`는 저장된 작업 폴더 권한을 사용하지 않습니다.
- 임시 실행 중에는 다른 터미널에서 `python3 -B bothub.py doctor --only pickle`, `--only keyring` 또는 `--only bird`를 실행하세요. `provider_accounts`는 선택한 계정별 준비 상태와 문제를 해결할 방법을 보여 줍니다. `doctor`만 실행하면 저장된 설정을 기준으로 조회합니다.
- 커넥터 모드에서 모델을 직접 지정하면 작업자가 접속하기 전에도 큐에 등록할 수 있습니다. 자동 선택은 최근 60초 안에 접속한 활성 계정을 확인합니다.
- 로컬 Android 전송은 대상 기기에 ADB Keyboard가 필요합니다. Birdomation은 iPhone 미러링(`bird2api setup --backend mirroring`), Android ADB/DroidPod, 커넥터/릴레이를 지원합니다. 웹 연결은 실험 기능입니다. 공식 홈페이지는 채팅 입력창이 없는 앱 소개 페이지입니다.
- 키링의 기본 정책은 `free_quota_only`입니다. 전송 전에 정책이 바뀌면 요청을 중단합니다. 실제 차감 내역은 키링 앱에서 확인하세요.
- `uncertain`은 전송 여부를 확정할 수 없다는 뜻입니다. 다시 제출하기 전에 원래 대화와 작업 기록을 확인하세요.

## Dotomation 도구

- **Dotomation (`dotomation` 툴킷)**: `subdots` 소켓(`~/.subdots/c.sock`)뿐만 아니라 `bothub.py dot ...`, `GET /v1/dots`, `POST /v1/dots/instructions`, Discord/Slack `@Bot dot`으로 `dotomation:assignment-rule` 블록을 보존한 채 Dot 개인 지침 조회·갱신·백업 복원을 수행합니다.

## 외부 피어 워커(Horon 등)와 스마트 라우팅(`auto`)

- `peers add horon` 또는 `peers connect horon ...`으로 등록한 외부 피어는 `peers link muse horon`처럼 위임 대상이 될 수 있습니다.
- 피어는 `hub_work_reserve` → `hub_work_receive` → `hub_work_report` (또는 `bothub.py --as-peer horon work ...`)로 작업을 처리하며, `bothub.py --as-peer horon wake-run --preset horon --auto-reply --handle-jobs`로 headless 자동 웨이크를 실행할 수 있습니다.
- `bothub.py routing set worker duet muse horon`으로 설정한 우선순위는 `model="auto"` 요청에만 적용됩니다.

## 확인 방법과 한계

```sh
python3 -B -m unittest discover -s tests -p 'test_providers.py' -v
```

실제 로그인이나 추론 없이 임시 HTTP 서버와 sub-dots 프로토콜 모의 응답으로 왕복 경로를 검사합니다. Unix 소켓 생성이 운영 환경에서 거절될 때는 해당 테스트만 메모리 전송으로 같은 프로토콜을 검증합니다. 실제 기기 연결, 토큰 차감, 원격 작업자의 권한과 작업 품질은 별도 확인이 필요합니다.
