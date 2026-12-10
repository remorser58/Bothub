# Dots와 Gemini 연결

두 어댑터 모두 이미 실행 중인 로컬 서비스에만 연결합니다. 실행 파일을 내려받거나 로그인 세션을 시작하지 않습니다. 각 항목은 Bothub 설정의 해당 제공자 위치에 넣습니다. 호스트 파일이나 커넥터에 소유자 키 또는 제어 소켓을 공유하지 마세요.

```json
{
  "dots": {
    "enabled": true,
    "socket": "~/.subdots/c.sock",
    "agent": "bothub-worker",
    "dot": "REV",
    "project": "bothub"
  },
  "gemini": {
    "enabled": true,
    "port": 8083,
    "key_file": "~/.bothub/gemini.key",
    "model": "gemini-web",
    "timeout": 120
  }
}
```

예시에서 계정과 작업자 이름은 실제 등록값으로 바꿉니다. 사용하지 않는 항목은 해당 항목에 `"enabled": false`를 넣으세요. 요청이 실패해도 다른 서비스에 맡기지 않습니다.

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
- 단일 계정에는 `account` 필드를 넣지 않습니다. 여러 계정이 등록된 게이트웨이에서는 `gemini` 항목에 `"account": "alpha"`처럼 실제 계정 별칭을 지정해야 합니다. 선택된 계정이 다르면 응답을 완료로 처리하지 않습니다.
- 실제 등록된 모델의 ID를 사용하세요. `POST /v1/chat/completions`에 작업마다 독립된 user와 Idempotency-Key를 부여합니다. 비스트리밍 텍스트 결과를 한 번 요청합니다. `timeout`은 1~600초이고 기본값은 120초입니다. Bothub의 작업 기한은 이보다 길게 잡으세요.
- 게이트웨이가 응답 기록을 확인하고 정상 종료한 텍스트만 반환합니다. `gemini_gateway_auth`는 로컬 게이트웨이의 키를, `gemini_browser_login`은 브라우저 프로필의 로그인 상태를 확인하세요. `gemini_cooldown`은 일시적인 대기 상태이며 남은 쿼터를 나타내지 않습니다. 도구 호출이나 부분 결과를 실행하지 않습니다. 브라우저 사용 중과 할당량 소진은 구분합니다. 오류의 의미를 확인할 수 없으면 자동 재시도하지 않습니다.

## 확인 방법과 한계

```sh
python3 -B -m unittest discover -s tests -p 'test_providers.py' -v
```

실제 로그인이나 추론 없이 임시 HTTP 서버와 sub-dots 프로토콜 모의 응답으로 왕복 경로를 검사합니다. Unix 소켓 생성이 운영 환경에서 거절될 때는 해당 테스트만 메모리 전송으로 같은 프로토콜을 검증합니다. 실제 기기 연결, 토큰 차감, 원격 작업자의 권한과 작업 품질은 별도 확인이 필요합니다.
