# Discord에서 Bot Hub 사용하기

개인 Discord 서버의 텍스트 채널에서 봇을 멘션하면 Bot Hub가 지정한 서비스 한 곳에 요청하고 원문에 답글을 올립니다. **처음에는 `@Bot status`로 모델 사용량 없이 송수신을 확인하세요.** 이후 모델명과 질문을 함께 보내면 해당 계정의 사용량이 발생할 수 있습니다.

| 봇 구성 | Discord에 보낼 메시지 | 동작 |
|---|---|---|
| 공용 봇 1개 | `@Bot muse 이 문장을 더 짧게 써 줘. 오늘 중에 회신 부탁드립니다.` | 멘션 뒤의 모델명으로 대상을 고릅니다. |
| 전용 봇 4개 | `@Muse “오늘 중에 회신 부탁드립니다”를 더 짧게 써 줘.` | 해당 봇에 지정한 서비스만 사용합니다. |
| 두 구성 공통 | `@Bot help` 또는 `@Bot status` | 허용된 모델이나 현재 허브 설정을 확인합니다. |

표의 봇 이름은 예시입니다. Discord에서 `@`를 입력하고 목록에서 실제 봇을 선택해 메시지 맨 앞에 넣으세요. 슬래시 명령은 사용하지 않습니다.

## 1. Discord에서 봇 준비하기

1. 본인과 봇만 접근할 수 있는 **일반 텍스트 채널**을 만드세요. 지정한 사용자 ID의 요청만 처리하지만 채널에 접근할 수 있는 사람은 요청과 답변을 볼 수 있습니다.
2. [Discord Developer Portal](https://discord.com/developers/applications)에서 **New Application**으로 앱을 만드세요. 공용이면 한 개, 전용이면 네 개가 필요합니다. 전용 봇끼리 채널을 공유할 수 있습니다.
3. 각 앱의 **Installation**에서 **Guild Install**을 사용하세요. **General Information**의 **Application ID**를 기록합니다. **Bot**에서 Privileged Gateway Intents는 모두 꺼 둡니다. 봇 토큰은 비밀번호 관리자에 보관하세요. **Reset Token**은 이전 토큰을 무효화합니다.
4. Discord 사용자 설정의 **고급 → 개발자 모드**를 켜고 본인 계정, 서버, 채널의 메뉴에서 각각 ID를 복사하세요. 이름 대신 숫자 ID가 필요합니다.

## 2. 이 컴퓨터에 연결 정보 저장하기

macOS 또는 Linux의 Bot Hub 저장소에서 Python 3.10 이상으로 실행합니다. 처음이면 `init`으로 허브를 준비하세요. 이미 허브가 실행 중이면 `init`은 건너뜁니다. `discord guide`는 네트워크 없이 안내와 수동 설정 형식을 보여 줍니다.

```sh
python3 -B bothub.py init
python3 -B bothub.py discord guide
python3 -B bothub.py discord setup
```

- 직접 조작하는 터미널에서 `1` 또는 `4`를 선택합니다. 소유자와 서버 ID를 입력하고, 각 봇의 Application ID와 채널 ID를 지정합니다. 두 번째 봇부터 채널 입력란에서 Enter로 직전 채널을 재사용할 수 있습니다.
- 매핑을 확인하고 `SAVE`를 입력한 뒤 각 봇의 숨김 입력란에 **봇 토큰만** 붙여넣습니다. `Bot ` 접두어, 사용자 토큰, 계정 비밀번호는 사용하지 않습니다. 토큰을 채팅, 명령줄 인자, 저장소에 넣지 마세요.
- 설정 결과의 `authenticated=false`는 로컬 저장까지만 수행했다는 뜻입니다. `invites`의 봇별 URL을 열고 서버와 권한을 확인한 뒤 초대를 승인하세요. 초대 범위는 `bot`이며 **채널 보기, 메시지 보내기, 메시지 기록 보기**만 요청합니다. 서버에서 다른 채널에 접근할 수 있는지도 확인해 제한하세요.

설정은 기본적으로 `~/.bothub/discord/config.json`에, 토큰은 봇마다 `~/.bothub/discord/<bot_id>.key`에 평문 한 줄로 저장됩니다. 허브 폴더와 그 아래 `discord` 폴더는 본인 소유 `0700`, 설정과 키는 본인 소유 일반 파일 `0600`이어야 합니다. `BOTHUB_HOME`을 바꿨다면 모든 터미널에 같은 값을 사용하세요.

기존 설정이나 초기화 중 남은 폴더는 자동으로 덮어쓰지 않습니다. 봇을 2~3개만 쓰거나 대상을 제한하려면 실행을 멈추고 `discord guide`의 형식대로 `bots` 배열과 각 항목의 `models`를 조정하세요. 모델명은 `dots`, `duet`, `muse`, `gemini` 중에서 고릅니다. 변경 전 진행 중인 요청부터 확인하세요.

## 3. 사용할 서비스와 허브 시작하기

**첫 번째 터미널에서 아래 두 방식 중 하나를 실행하세요.** Discord 연결은 이 컴퓨터에서 Discord로 HTTPS 요청을 보냅니다. Discord용 공개 포트나 수신 웹훅은 필요 없습니다.

### Muse와 Duet만 연결할 때

```sh
python3 -B bothub.py connect --wizard --fetch --open
```

선택한 제품 서버와 허브를 함께 실행합니다. 이 실행에서는 Dots와 Gemini가 비활성화됩니다. [첫 연결 안내](README.md#처음이라면)를 따라 제품별 연결을 마치세요.

- **Muse**의 커넥터 방식은 앱에서 작업을 가져오도록 요청해야 합니다. 직접 관리하는 HTTPS 프록시와 작업자용 커넥터 등록이 필요합니다. 이미 페어링된 Linux 기기에서 `musegadget`을 선택하면 텍스트를 자동 전달할 수 있습니다.
- **Duet**은 전용 크레딧만 차감된다고 확인할 수 없으면 기본적으로 `duet_credit_source_unverified`로 차단합니다. Duet 원격 MCP를 등록하거나 `duet-usage`에 잔액을 기록해도 차단은 유지됩니다. 공유 Claude 한도는 Duetomation 소유자가 로컬에서 명시적으로 허용한 경우에만 쓸 수 있습니다. Discord에서는 승인할 수 없습니다. 허용 후에도 앱에서 작업을 가져와야 합니다.

### 네 서비스 모두 사용할 때

[Dots와 Gemini 연결 안내](PROVIDERS.md)에 따라 등록된 Dots 작업자와 Gemini 브라우저 게이트웨이를 준비하고 `~/.bothub/config.json`에서 각각 활성화하세요. [Duetomation](https://github.com/remorser58/Duetomation)과 [Musemation](https://github.com/remorser58/Musemation)도 각각 별도 터미널에서 필요한 옵션으로 실행합니다. 그다음 Bot Hub 저장소에서 다음을 실행하세요.

```sh
python3 -B bothub.py doctor
python3 -B bothub.py serve
```

`serve`는 설정된 서비스에 연결하고 기존 허브 작업의 복구를 시도합니다. 작업을 맡길 서비스를 자동으로 시작하지 않습니다. `connect`와 `serve`를 동시에 실행하지 마세요. Duet 구독 보호는 두 방식에 똑같이 적용됩니다.

## 4. 봇 점검과 첫 답글 확인

허브를 켜 둔 채 **두 번째 터미널**에서 점검합니다.

```sh
python3 -B bothub.py status
python3 -B bothub.py discord doctor
```

`status`는 실행 중인 허브의 경로별 설정과 일시 정지 상태를 보여 줍니다. `discord doctor`는 Discord에서 봇 ID, 서버, 채널 종류와 최근 메시지 조회를 확인합니다. `history_observed=false`이면 채널이 비었거나 메시지 기록을 읽지 못했을 수 있습니다. `discord_checks_ok=true`여도 답글 쓰기, 모델 로그인, 실제 추론과 잔여 한도는 확인되지 않았습니다.

```sh
python3 -B bothub.py discord run
```

1. 각 봇의 `listening` 표시가 나온 뒤 채널에 새 메시지로 `@Bot status`를 보내세요. 처음 시작할 때 기존 대화는 건너뜁니다. Discord에 실제 답글이 돌아오면 해당 채널의 송수신을 확인한 것입니다.
2. 공용 봇에는 `@Bot dots 이 문장의 오탈자를 찾아 줘. 오늘은 월요알이다.`처럼 모델명을 넣습니다. 모델 하나에 고정된 봇은 모델명을 생략할 수 있습니다. 하나의 메시지는 한 서비스로만 보냅니다.
3. 결과는 원문에 대한 답글로 게시합니다. 긴 답변은 `[muse 1/2]`처럼 순번을 붙여 나눕니다. 결과가 늦어도 같은 질문을 새 메시지로 다시 보내면 별도 작업으로 처리되어 사용량이 중복될 수 있습니다.

기본 조회 간격은 3초입니다. `python3 -B bothub.py discord run --interval 5`처럼 2~60초로 조정할 수 있습니다. 같은 설정으로 다시 시작하면 마지막 조회 위치부터 확인하며 작성 후 10분을 넘겨 발견한 메시지는 건너뜁니다. 컴퓨터 시계를 맞춰 두세요. 등록된 모델 요청의 작업 기한은 30분입니다.

DM, 스레드, 수정된 메시지, 다른 봇이나 웹훅에서 보낸 요청은 처리하지 않습니다. 첨부 파일과 스티커는 모델에 전달하지 않습니다. Discord 요청의 역할은 `worker`, 파일 권한은 `workspace=none`입니다. 외부 서비스에 이미 부여한 별도 권한은 각 서비스에서 확인하세요.

## 5. 중단과 복구

**종료할 때는 Discord 터미널부터 Ctrl+C를 누르고 종료를 기다리세요.** 이미 전달된 모델 작업은 계속될 수 있습니다. 허브와 제품 서버는 필요에 따라 따로 종료합니다.

| 표시 | 대응 |
|---|---|
| `discord_unauthorized`, `discord_invalid_token` | 해당 봇이 멈춥니다. 토큰을 발급한 앱과 설정한 봇 ID를 확인하세요. |
| `discord_forbidden`, `discord_wrong_channel` | 서버, 일반 텍스트 채널 ID, 채널별 권한을 확인한 뒤 다시 점검하세요. |
| `discord_listeners_stopped` | 모든 봇의 수신이 중단됐습니다. 앞선 봇별 오류를 확인하세요. 한 봇이 멈춰도 다른 봇들은 계속 실행될 수 있습니다. |
| `hub_offline`, `discord_rate_limited` | 허브 실행 여부를 확인하고 다음 조회를 기다리세요. 연결 장애나 호출 제한이 발생하면 조회 간격이 늘어납니다. |
| `held` | 전달 여부가 불명확하거나 검증에 실패한 기록입니다. 원문을 다시 보내기 전에 아래 절차로 확인하세요. |

```sh
python3 -B bothub.py discord status
```

이 명령은 로컬의 봇별 처리 기록을 읽습니다. `states`에는 처리 단계별 건수, `held`에는 최근 보류 기록이 나옵니다. `previous_config_unfinished`가 양수이면 이전 소유자, 서버, 채널 또는 모델 설정에서 끝나지 않은 작업이 있습니다. 설정 변경으로 해당 작업이 새 채널에 자동 전달되지는 않습니다.

복구할 때는 **먼저 `discord run`을 중지**하세요. 아래 변수에는 Discord 개발자 모드로 복사한 봇 ID, 원문 메시지 ID, 해당 봇의 답글 ID를 넣습니다. 원문 ID는 `held`의 `mid`와 같습니다. 허브 작업 UUID는 다른 값입니다.

### 허브가 요청을 받았는지 불분명한 경우

`unconfirmed_submitting` 또는 `hub_submission_unconfirmed`일 때만 사용합니다.

```sh
python3 -B bothub.py discord recover "$BOT_ID" "$MESSAGE_ID"
```

로컬 허브 기록에서 원문과 작업 내용이 일치하는 요청을 찾아 결과 추적을 다시 연결합니다. 모델 요청을 새로 보내지 않습니다. `discord_no_matching_job`이면 보류 기록과 제공자 측 작업 이력을 대조하세요.

### Discord에 답글이 보이지만 게시 확인이 끊긴 경우

`unconfirmed_posting`이면 채널에 실제로 올라온 해당 순번의 답글 ID를 사용합니다.

```sh
python3 -B bothub.py discord reconcile "$BOT_ID" "$MESSAGE_ID" "$REPLY_ID"
```

Discord에서 기존 답글을 다시 읽어 채널, 작성 봇, 원문 연결과 내용을 대조합니다. 이 명령은 답글을 새로 올리지 않습니다. 일치하면 해당 조각을 완료 처리합니다. 여러 조각 중 남은 답글은 수신을 재개한 뒤 게시합니다. 답글이 없거나 일치하지 않으면 임의의 ID로 대체하지 마세요.

복구 후 `discord status`로 기록을 확인하고 허브가 실행 중일 때 `discord run`을 다시 시작하세요. 네트워크 장애나 강제 종료가 겹치면 전달 누락이나 중복 가능성이 남습니다. SQLite 기록에는 대기 중인 질문, 아직 게시하지 않은 답변과 작업 식별자가 남을 수 있습니다. 이 파일과 백업도 키 파일처럼 보호하세요.
