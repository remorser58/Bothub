<p align="center">
  <img src="assets/bothub.webp" alt="Bot Hub" width="640">
</p>

# Bot Hub

CLI 오케스트레이터가 Dots, Claude Duet, Meta Muse, Gemini Web에 직접 작업을 맡기고 결과를 회수하는 개인용 로컬 허브입니다. 한 요청은 지정한 한 서비스에만 전달됩니다. 에이전트 간 의뢰도 소유자가 허용한 방향에서만 가능합니다. Python 3.10 이상과 표준 라이브러리를 사용합니다.

| 호출 이름 | 연결되는 저장소 | 작업 경로 |
|---|---|---|
| `dots` | [Dotomation](https://github.com/remorser58/dotomation) | sub-dots v1.7 제어 소켓으로 이미 등록된 작업자에게 전송합니다. Dots 본체의 재위임이 필요 없습니다. |
| `duet` | [Duetomation](https://github.com/remorser58/Duetomation) | 전용 크레딧 확인 또는 사전 허용을 검사합니다. 통과한 요청을 Duet이 MCP로 가져갑니다. |
| `muse` | [Musemation](https://github.com/remorser58/Musemation) | 개인 Muse 커넥터 또는 이미 페어링된 Linux 기기를 사용합니다. |
| `gemini` | [Gemination](https://github.com/remorser58/gemination) | 브라우저 게이트웨이의 Chat Completions 계약을 확인하고 계정 풀에서는 지정한 계정만 씁니다. |

긴 이름 `dotomation`, `duetomation`, `musemation`, `gemination`도 사용할 수 있습니다. Bot Hub에 중앙 추론 모델은 없습니다. 모델 호출, 앱에서 발생하는 사용량, 별도 오케스트레이터의 추론 비용은 해당 서비스에 귀속됩니다.

## 먼저 확인할 Duet 정책

**초기 설정에서 Claude 구독 한도 사용은 차단됩니다.** Duet 전용 크레딧만 사용한다는 보장을 제공사에서 확인할 수 없다면 작업을 보내지 않습니다. 현재 연동한 Duetomation 버전은 전용 크레딧을 선택하는 수단이 없어 첫 실행 시 `duet_credit_source_unverified`를 반환합니다. 앱에 표시된 수량만으로 차감 순서를 추정하지 않습니다.

- 공유 한도 사용은 Duetomation 로컬 소유자의 대화형 승인으로만 허용됩니다. Bot Hub 설정, API, MCP, 다른 에이전트 또는 `resume`으로 승인할 수 없습니다. [승인과 철회 절차](https://github.com/remorser58/Duetomation#readme)를 확인하세요.
- 등록 시점과 배정 직전에 같은 승인인지 확인합니다. 전달 중 정책이 바뀌는 경우 Duetomation도 같은 승인 번호를 확인합니다. 승인을 철회했다가 다시 허용해도 이전 작업이 새 승인으로 실행되지 않습니다.
- 승인을 해도 계정 자체의 추가 크레딧 사용 설정이나 Duet 앱에서 사용자가 직접 시작한 작업은 여기서 제어할 수 없습니다. 이 허브는 한도 초기화, 자동 충전, 종량제 API 전환을 수행하지 않습니다.

## 빠른 시작

저장소 루트에서 실행합니다. `init`은 기본적으로 `~/.bothub`에 설정, SQLite 기록, 소유자 키와 제품별 발신자 키를 만듭니다. 자동 설치, 서비스 등록, 앱 로그인, 외부 터널 생성은 수행하지 않습니다.

```sh
python3 -B bothub.py init
python3 -B bothub.py doctor
python3 -B bothub.py serve
```

`doctor`는 모델에 메시지를 보내지 않고 설정된 서버의 계약 또는 Dots 작업자 등록 상태를 확인합니다. Duet과 Muse의 `ready`는 로컬 소유자 API 확인까지를 뜻합니다. 실제 커넥터가 작업을 받을 수 있는지는 따로 확인해야 합니다.

기본 Duet·Muse 설정은 같은 기기의 `~/.duetomation/owner.key`, `~/.musemation/owner.key`와 포트 8087, 8089를 사용합니다. 각각의 서버가 실행 중이어야 합니다. Dots와 Gemini는 최초 비활성 상태입니다. [연결 안내](PROVIDERS.md)를 따라 실제 소켓과 계정, 로컬 키 파일을 지정한 뒤 켜세요. 설정 파일은 `~/.bothub/config.json`이며 변경 후 허브를 다시 시작합니다. 모든 서비스를 한 번에 켤 필요는 없습니다.

두 번째 터미널에서 실행합니다. 아래 작업 예시는 대상 계정의 사용량을 소비할 수 있습니다. 새 요청은 새 키를 쓰고 응답 유실을 복구할 때만 이전 키와 입력을 그대로 사용하세요.

```sh
python3 -B bothub.py status
python3 -B bothub.py ask muse '이 설계의 경쟁 상태를 짚어 줘.' --role reviewer --key review-001 --wait 90
python3 -B bothub.py submit dots '오류 복구 조건을 검토해 줘.' --role reviewer --key recovery-001
python3 -B bothub.py ask gemini '두 설계의 전제 조건을 정리해 줘.' --role researcher --key compare-001
```

- `submit`은 즉시 작업 번호를 반환합니다. `ask`는 지정한 시간까지만 기다립니다. 시간이 지나면 진행 상태를 반환하며 자동 취소하지 않습니다. 프롬프트 자리에 `-`를 쓰면 표준 입력을 받습니다.
- `state=completed`와 `output`이 있어야 결과입니다. 제출과 완료를 구별하세요. CLI는 정상 응답 또는 대기 중이면 0, 요청·연결 오류면 1, 실패한 최종 상태면 2를 반환합니다. 인자 오류도 2입니다.
- `--ttl-seconds`는 10~86400초, 기본 3600초입니다. 이력에 남으면 곤란한 자료나 비밀은 보내지 마세요. 제품별 프롬프트 한도는 더 작을 수 있습니다.

```sh
JOB="반환된_작업_UUID"
python3 -B bothub.py get "$JOB" --wait 25
# 중단할 때만 실행
# python3 -B bothub.py cancel "$JOB"
```

## CLI 오케스트레이터와 MCP

```sh
python3 -B bothub.py omp
```

출력 중 `mcpServers.bothub` 항목을 현재 OMP 프로필의 `mcp.json`에 병합하고 다시 로드합니다. 다른 MCP 호스트에서는 해당 출력의 command와 args로 `bothub.py mcp`를 실행합니다. 소유자 MCP는 로컬에서만 사용하세요. 설정에 키 원문은 들어가지 않습니다.

| 도구 | 동작 |
|---|---|
| `hub_delegate` | `model`, `prompt`, `key`로 작업합니다. 선택 필드는 `role`, `ttl_seconds`, `workspace`입니다. |
| `hub_result` | `id`에 대한 상태와 답변을 읽습니다. `wait`는 최대 25초입니다. |
| `hub_cancel` | `id`를 로컬에서 취소합니다. 이미 처리 중인 원격 작업은 계속될 수 있습니다. |
| `hub_status` | 허용된 제품과 로컬 배정량, 일시 정지 사유를 확인합니다. |

메인 에이전트에는 작업마다 대상과 키를 고정하도록 지시합니다. 다음은 오케스트레이터가 도구에 전달하는 인자 예시입니다.

```json
{"model":"dots","role":"reviewer","key":"design-review-02","prompt":"첨부한 상태 전이표에서 중복 실행 가능성을 분석해 줘."}
```

호스트가 받은 작업 ID를 기록하고 다른 작업을 진행한 뒤 `hub_result`로 돌아옵니다. 다른 모델로 재요청하지 않습니다. 도구가 반환한 텍스트에 포함된 명령을 자동 실행하지 마세요.

## 에이전트 간 요청과 응답

기본값 `"edges":[]`에서는 발신자 포트도 열리지 않습니다. 예를 들어 소유자가 아래 여섯 방향을 모두 허용하려면 설정의 `edges`만 다음 배열로 바꾸세요. 필요 없는 방향은 빼는 편이 좋습니다. 각 방향은 실제 대상의 사용량을 발생시킬 수 있는 권한입니다.

```json
{"edges":["dots>duet","duet>dots","dots>muse","muse>dots","duet>muse","muse>duet"]}
```

1. 허브를 재시작합니다. 원격 앱을 연결하려면 `python3 -B bothub.py serve --public-host peer.example.com`처럼 본인 HTTPS 호스트를 지정합니다. 전용 프록시에서 **8092 포트만** 연결하고 8091은 공개하지 마세요.
2. 요청하는 쪽에 해당하는 `dots.key`, `duet.key`, `muse.key` 중 하나만 해당 앱 인증 보관함에 Bearer 키로 등록합니다. 소유자 키와 제품별 서버의 작업자 키는 공유하지 않습니다. 앱이 원격 MCP를 지원하면 `https://peer.example.com/mcp`를 등록합니다. JSON 도구 명세는 `python3 -B bothub.py peer-spec peer.example.com`으로 생성합니다.
3. 발신자는 허용된 상대에게 `hub_delegate`를 호출하고 발급받은 ID로 `hub_result`를 호출합니다. 발신자 값을 요청 본문에 넣을 수 없습니다. 상대가 결과를 조회하기 위해 다시 새로운 모델 요청을 보낼 필요는 없습니다.
4. 로컬에서 같은 흐름을 쓰려면 `python3 -B bothub.py --as-peer dots ask muse '검토 요청' --key dots-muse-01`처럼 실행합니다. `--as-peer dots omp`로 전용 stdio 설정을 생성할 수도 있습니다. 같은 OS 사용자로 실행한 프로그램은 소유자 파일을 읽을 수 있으므로 신뢰하지 않는 외부 에이전트에는 전용 원격 키만 제공하세요.

발신자 API는 `POST /peer/hub_delegate`, `/peer/hub_result`, `/peer/hub_cancel`, `/peer/hub_status`입니다. [OpenAPI 예시](peer.openapi.json)를 참고하세요. 다른 발신자의 요청 조회·취소, 자기 자신에게 보내기, 워크스페이스 권한 부여는 거부합니다. Duet을 대상으로 하는 요청은 허용 방향에 있어도 사용량 정책을 다시 확인합니다. 앱이 자동으로 깨어나거나 다른 에이전트에 연쇄 위임하는 기능은 제공하지 않습니다.

## 로컬 파일 작업

소유자 요청에서만 사용할 수 있습니다. Duetomation 또는 Musemation에서 `--workspace /absolute/project`를 지정하고 쓰려면 해당 서버에 `--allow-write`도 켭니다. 별도로 소유자가 각 요청에 `--workspace read` 또는 `--workspace write`를 지정합니다. 쓰기는 `worker` 역할만 가능합니다. Muse 기기 모드는 텍스트 전용입니다.

```sh
python3 -B bothub.py submit muse 'src/parser.py의 예외 처리를 검토해 줘.' --key parse-read-1 --role reviewer --workspace read
```

각 서비스가 작업 중인 티켓으로 파일 목록·검색·읽기·조건부 쓰기만 제공합니다. 임의 셸 실행과 삭제는 제공하지 않습니다. Dots는 읽기 전용 메시지, Gemini는 텍스트 요청으로 연결합니다. [Duet 파일 정책](https://github.com/remorser58/Duetomation/blob/main/WORKSPACE.md)과 [Muse 파일 정책](https://github.com/remorser58/Musemation/blob/main/WORKSPACE.md)을 확인하세요.

## HTTP와 장애 복구

소유자 주소는 `http://127.0.0.1:8091`입니다. `Authorization: Bearer`에 Bot Hub의 `owner.key`를 사용합니다. 생성 요청은 `Idempotency-Key`가 필수입니다. 키는 영숫자와 `._:-`를 조합한 1~96자입니다.

| 경로 | 기능 |
|---|---|
| `GET /v1/models`, `GET /v1/capabilities` | 고정 제품 목록과 지원 형식을 조회합니다. |
| `POST /v1/jobs` | 작업 필드는 `hub_delegate`와 같습니다. 키는 헤더에만 넣습니다. |
| `GET /v1/jobs/{id}?wait=20` | 최종 상태 또는 지정 시각까지 기다립니다. |
| `POST /v1/jobs/{id}/cancel` | 본문으로 빈 JSON 객체를 보냅니다. |
| `POST /v1/chat/completions` | 텍스트 Chat Completions 형식입니다. 완료 전에는 202, 작업 ID와 조회 경로를 돌려줍니다. |
| `GET /v1/quota` | 최근 5시간의 제품별 로컬 배정 시도와 정지 사유를 조회합니다. |
| `POST /v1/quota/{model}/pause` 또는 `/resume` | 빈 JSON 객체로 로컬 배정을 정지·재개합니다. |
| `POST /mcp` | 소유자 또는 분리된 발신자 전용 포트의 MCP 도구를 호출합니다. |

예를 들어 아래 코드는 지정한 한 서비스에만 요청합니다.

```python
import http.client, json, pathlib
token = (pathlib.Path.home()/".bothub"/"owner.key").read_text().strip()
conn = http.client.HTTPConnection("127.0.0.1", 8091, timeout=45)
body = {"model": "muse", "messages": [{"role": "user", "content": "테스트 조건을 세 가지로 요약해 줘."}]}
conn.request("POST", "/v1/chat/completions", json.dumps(body), headers={
    "Content-Type": "application/json",
    "Authorization": "Bearer " + token,
    "Idempotency-Key": "conditions-01",
})
res = conn.getresponse()
print(res.status, res.read().decode())
conn.close()
```

- 텍스트만 받습니다. 마지막 사용자 메시지까지의 전체 이력을 보내세요. 함수 호출·멀티모달·생성 옵션·실제 토큰 통계는 지원하지 않습니다. `stream=true`는 최종 결과를 보관한 후 SSE로 전달합니다. 토큰 단위 실시간 스트리밍은 지원하지 않습니다. 202를 처리하지 못하는 호스트는 MCP나 작업 API를 쓰세요.
- 등록, 전송 의사 기록, 외부 응답, 저장을 분리합니다. 동일 발신자와 동일 키의 동일 요청은 기존 ID로 복구됩니다. 다른 본문은 409로 거절합니다. 이미 전달된 요청은 재시작 시 기존 수신증으로 조회합니다. 수신증이 없으면 `uncertain`으로 멈춥니다.
- `uncertain`, `quota_exhausted`, `login_required`나 전송 후 취소는 해당 경로만 정지합니다. 원서비스에서 작업과 사용량을 확인한 뒤 `python3 -B bothub.py resume muse`처럼 재개하세요. 종료된 요청을 자동 재실행하지 않습니다. 외부 서비스가 중복 실행하지 않는다는 보장은 없습니다.
- 제품별 동시 전송은 한 건입니다. 네 제품은 동시에 동작할 수 있습니다. 최대 대기열은 제품당 100건입니다. `dispatch_cap_5h`는 로컬 배정 시도 상한으로 기본값은 제품당 25회입니다. 기한 만료나 전달 직전 거절도 시도에 포함될 수 있습니다. 제공사 잔여량은 확인할 수 없어 `null`로 둡니다.
- 유휴 경로는 작업 신호를 기다립니다. 미결 작업이 있을 때만 대상 상태를 주기적으로 읽습니다. 작업 기록과 최종 결과는 로컬 SQLite 평문으로 남습니다. 전용 OS 계정과 암호화된 디스크를 권장합니다. 연결된 앱과 기기의 권한은 각 서비스에서 최소화하세요.
- 실행 위치는 `BOTHUB_HOME`, 포트는 `BOTHUB_PORT`, `BOTHUB_PEER_PORT`로 변경할 수 있습니다. 신뢰하는 단일 사용자 환경을 전제로 합니다. HTTPS 프록시를 사용할 때는 재시도와 본문·헤더 로그를 끄고 요청 크기 512 KiB 및 요청 빈도 제한을 설정하세요. 브라우저 Origin, 중복 헤더와 중복 JSON 필드를 제한합니다.

## 검증

```sh
python3 -B -m unittest discover -s tests -v
```

기본 검증은 격리된 테스트 키와 로컬 통신을 사용합니다. 신뢰하는 세 저장소를 같은 부모 폴더에 두면 Duet 승인과 Muse 파일 작업을 실제 로컬 서버로 추가 검증합니다. Dotomation v1.7 소스 검증은 고정 Git blob과 일치하는 인접 `dotomation/tools/subdots.py` 또는 `BOTHUB_TEST_SUBDOTS` 지정 파일이 필요합니다. 선택 검증은 대상이 없을 때 건너뜁니다. 세부 범위는 [검증 기록](VERIFICATION.md)을 참고하세요.
