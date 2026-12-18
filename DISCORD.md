# Discord에서 Bot Hub 사용하기

### 기존 봇으로 QA 서버 분리하기

QA 전용 `BOTHUB_HOME`을 초기화하고 그 안의 `discord/config.json`에 QA 소유자와 서버·채널 ID, 허용 모델을 지정하세요. 기존 봇을 해당 서버에 초대하고 `python3 -B bothub.py discord --bot-home ~/.bothub doctor`로 확인합니다. `run`과 `status`도 같은 옵션으로 실행할 수 있습니다. 기존 홈에서 일치하는 봇만 사용하며 토큰을 복사하지 않습니다. QA 허브의 포트도 운영 허브와 다르게 지정하세요. 기본 설정으로 실행한 운영 서버의 채널과 처리 기록은 그대로 유지됩니다.

기존 봇을 다른 홈에서 사용할 때는 운영 서버와 다른 서버를 지정하세요. 같은 봇과 서버의 중복 실행은 차단합니다. 이 경우 아래 복구 명령에서도 `discord` 다음에 `--bot-home ~/.bothub`를 넣으세요. 예를 들어 `python3 -B bothub.py discord --bot-home ~/.bothub status`처럼 실행합니다. `recover`와 `reconcile`도 같은 순서입니다.

기존 봇과 QA 전용 봇을 함께 등록하려면 `--bot-home`을 지정하고 QA 전용 봇의 항목에만 `"local_token": true`를 추가하세요. 이 봇의 `<bot_id>.key`는 QA 홈의 `discord` 폴더에서 읽습니다. 기존 홈과 같은 ID를 로컬 키로 덮어쓸 수 없습니다.

개인 Discord 서버의 텍스트 채널에서 봇을 멘션하면 Bot Hub가 지정한 서비스 한 곳에 요청하고 원문에 답글을 올립니다. **처음에는 `@Bot status`로 모델 사용량 없이 송수신을 확인하세요.** 이후 모델명과 질문을 함께 보내면 해당 계정의 사용량이 발생할 수 있습니다.

| 봇 구성 | Discord에 보낼 메시지 | 동작 |
|---|---|---|
| 공용 봇 1개 | `@Bot muse 이 문장을 더 짧게 써 줘. 오늘 중에 회신 부탁드립니다.` | 멘션 뒤의 모델명으로 대상을 고릅니다. |
| `auto`를 추가한 봇 | `@Bot auto 오늘 할 일을 세 가지로 정리해 줘.` | 허브가 `worker` 정책의 순서대로 서비스를 고릅니다. |
| 전용 봇 6개 | `@Muse “오늘 중에 회신 부탁드립니다”를 더 짧게 써 줘.` | 해당 봇에 지정한 서비스만 사용합니다. |
| 두 구성 공통 | `@Bot help` 또는 `@Bot status` | 허용된 모델이나 현재 허브 설정을 확인합니다. |

표의 봇 이름은 예시입니다. Discord에서 `@`를 입력하고 목록에서 실제 봇을 선택해 메시지 맨 앞에 넣으세요. 슬래시 명령은 사용하지 않습니다.

## 1. Discord에서 봇 준비하기

1. 본인과 봇만 접근할 수 있는 **일반 텍스트 채널**을 만드세요. 지정한 사용자 ID의 요청만 처리하지만 채널에 접근할 수 있는 사람은 요청과 답변을 볼 수 있습니다.
2. [Discord Developer Portal](https://discord.com/developers/applications)에서 **New Application**으로 앱을 만드세요. 공용 봇 하나 또는 서비스별 전용 봇 일곱 개를 등록할 수 있습니다. 전용 봇끼리 채널을 공유할 수 있습니다.
3. 각 앱의 **Installation**에서 **Guild Install**을 사용하세요. **General Information**의 **Application ID**를 기록합니다. 전용 대화를 쓰려면 **Bot → Message Content Intent**를 켜고 저장합니다. 이 권한이 없으면 Discord가 멘션 없는 메시지 본문을 숨깁니다. 봇 토큰은 비밀번호 관리자에 보관하세요. **Reset Token**은 이전 토큰을 무효화합니다.
4. Discord 사용자 설정의 **고급 → 개발자 모드**를 켜고 본인 계정, 서버, 채널의 메뉴에서 각각 ID를 복사하세요. 이름 대신 숫자 ID가 필요합니다.

## 2. 이 컴퓨터에 연결 정보 저장하기

macOS 또는 Linux의 Bot Hub 저장소에서 Python 3.10 이상으로 실행합니다. 처음이면 `init`으로 허브를 준비하세요. 이미 허브가 실행 중이면 `init`은 건너뜁니다. `discord guide`는 네트워크 없이 안내와 수동 설정 형식을 보여 줍니다.

```sh
python3 -B bothub.py init
python3 -B bothub.py discord guide
python3 -B bothub.py discord setup
```

- 직접 조작하는 터미널에서 공용 봇 `1` 또는 팀 봇 `7`을 선택합니다. 팀 구성은 dots, duet, muse, pickle, keyring, modu, bird 순입니다. Gemini는 공용 봇에서 선택할 수 있는 모델입니다. 기존 `4`·`6` 설정은 이전 모델 순서를 유지합니다. 소유자와 서버 ID를 입력하고, 각 봇의 Application ID와 채널 ID를 지정합니다. 두 번째 봇부터 채널 입력란에서 Enter로 직전 채널을 재사용할 수 있습니다.
- 매핑을 확인하고 `SAVE`를 입력한 뒤 각 봇의 숨김 입력란에 **봇 토큰만** 붙여넣습니다. `Bot ` 접두어, 사용자 토큰, 계정 비밀번호는 사용하지 않습니다. 토큰을 채팅, 명령줄 인자, 저장소에 넣지 마세요.
- 설정 결과의 `authenticated=false`는 로컬 저장까지만 수행했다는 뜻입니다. `invites`의 봇별 URL을 열고 서버와 권한을 확인한 뒤 초대를 승인하세요. 단일 채널용 초대 범위는 `bot`이며 **채널 보기, 메시지 보내기, 메시지 기록 보기**만 요청합니다. 서버에서 다른 채널에 접근할 수 있는지도 확인해 제한하세요.

설정은 기본적으로 `~/.bothub/discord/config.json`에, 토큰은 봇마다 `~/.bothub/discord/<bot_id>.key`에 평문 한 줄로 저장됩니다. 허브 폴더와 그 아래 `discord` 폴더는 본인 소유 `0700`, 설정과 키는 본인 소유 일반 파일 `0600`이어야 합니다. `BOTHUB_HOME`을 바꿨다면 모든 터미널에 같은 값을 사용하세요.

기존 설정이나 초기화 중 남은 폴더는 자동으로 덮어쓰지 않습니다. 설정 마법사의 기본 대상은 `dots`, `duet`, `muse`, `gemini`입니다. `pickle`, `keyring`, `modu`, `bird`를 포함한 여덟 서비스와 `auto` 중 원하는 대상만 허용할 수 있습니다. 진행 중인 요청을 확인하고 `discord run`을 멈춘 뒤 `discord guide`의 형식대로 `bots` 배열과 각 봇의 `models`를 조정하세요.

## 팀 공간 만들기

처음 설정할 때는 `team_invites`의 각 링크에서 대상 서버와 권한을 확인하세요. 기존 설정이라면 브리지를 멈춘 뒤 `python3 -B bothub.py discord invites`로 링크를 다시 받을 수 있습니다. 봇마다 채널 및 권한 덮어쓰기 관리, 스레드 관리·생성·전송, 채널 보기, 기록 읽기, 메시지 보내기, 반응 추가가 필요합니다. Discord에서 권한 덮어쓰기 관리는 역할 관리 권한에 포함됩니다. 서버 관리자 권한은 필요 없습니다. 멤버 권한을 직접 지정하므로 본인이 관리하는 전용 서버를 쓰세요.

```sh
python3 -B bothub.py discord spaces
python3 -B bothub.py discord doctor
python3 -B bothub.py discord run
```

같은 서버의 봇은 같은 소유자를 지정하세요. `spaces`는 전체 카테고리와 봇별 카테고리를 만들고 생성한 ID를 로컬에 기록합니다. 재실행하면 같은 공간을 확인합니다. 전용 채팅과 해당 봇의 작업 채널·스레드에서는 소유자가 멘션 없이 질문하면 첫 번째 모델이 답합니다. `auto`가 허용된 경우 `auto 질문`으로 허브에 대상 선택을 맡길 수 있습니다. 전체·프로젝트 전체 채팅과 관리 명령에는 봇 멘션이 필요합니다. 기존 단일 채널은 팀 설정 후 수신 대상에서 빠집니다. Discord 서버 소유자와 관리자는 Discord의 권한 정책에 따라 비공개 채널을 볼 수 있습니다. 팀 설정 전에는 기존 단일 채널 동작을 유지합니다.

| 소유자 메시지 | 동작 |
|---|---|
| `@Bot project 출시 123456789012345678` | 호출한 봇과 지정한 봇이 사용할 프로젝트와 프로젝트 전체 채팅을 만듭니다. 추가 봇 ID는 쉼표로 구분하며 생략할 수 있습니다. |
| `@Bot task 출시 검수` | 프로젝트 안에 담당 봇의 작업 채널과 비공개 스레드를 만듭니다. |
| `@Bot discuss muse,modu 변경 사항 검토` | 전체 채팅에서 새 프로젝트를 만들거나 프로젝트 전체 채팅에서 해당 프로젝트를 사용합니다. 모델별로 담당 봇이 하나씩 지정돼 있어야 합니다. 각 작업 링크, 질문, 답변을 같은 전체 채팅에 게시하고 확인한 내용만 다음 모델에 넘깁니다. |
| `@Bot ask 배포 시간 선택 \| 오전 \| 오후` | 질문용 비공개 스레드에 소유자를 초대합니다. 버튼 또는 해당 스레드의 `@Bot decide 결정ID 선택값`으로 답하면 소유자를 스레드에서만 빼고 보관합니다. 여러 항목은 카드의 포털에서 답하세요. |
| `@Bot manage help` | 메시지 전송·답글·편집, 반응, 채널 용도, 포럼 태그와 스레드 생성·제목·진행 상태·보관 명령을 표시합니다. 대상은 현재 방(점 하나), ID 또는 고유 이름입니다. |

토론은 소유자가 요청한 한 라운드씩 진행합니다. 모델 답변에서 결정 요청 양식이 나오면 토론이 멈춥니다. 결정 후 다음 토론에 반영할 내용만 직접 전체 채팅에 남기세요. Discord의 Superkit은 비공개 연쇄 위임을 실행하지 않습니다. 수신에는 Gateway 알림을 사용하며 누락된 메시지는 45초마다 확인합니다. 권한이나 상위 카테고리가 달라진 경우 설정을 복구한 후 재시작하세요. 글이 실제로 게시됐는지 확인되지 않으면 먼저 Discord의 기록을 확인하세요.

### 자동 선택 켜기

예를 들어 `models`를 `["muse", "gemini", "auto"]`로 지정하면 두 서비스에 직접 요청하거나 자동 선택을 맡길 수 있습니다. **`auto`의 전송 대상은 허브의 `worker` 정책이 결정합니다.** 봇 목록에 없는 서비스에도 요청이 갈 수 있으므로 먼저 정책을 확인하세요. 팀에서 `auto`가 첫 번째이면 멘션 없는 질문에 자동 경로를 사용하며 답글에 팀 서비스 이름을 표시합니다. 예를 들어 `["auto", "keyring"]`에서 `keyring 질문`과 `@Keyring 질문`은 Keyring에 고정됩니다. 그 밖의 구성에서는 목록 밖의 이름을 ‘비공개 서비스’로 표시합니다.

```sh
python3 -B bothub.py routing list
```

정책을 변경하려면 허브를 멈춘 뒤 예를 들어 `python3 -B bothub.py routing set worker muse gemini`를 실행하고 허브를 시작하세요. 이 예에서는 첫 후보가 일시 정지되면 답글에 `auto → muse(일시 정지) → gemini 선택`이 표시됩니다. 전송 전 검사에서 제외되거나 서비스가 접수하지 않았음을 확인한 경우에만 다음 후보로 넘어갑니다. 서비스를 직접 지정하면 다른 서비스로 바꾸지 않습니다.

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
2. 공용 봇에는 `@Bot dots 이 문장의 오탈자를 찾아 줘. 오늘은 월요알이다.`처럼 모델명을 넣습니다. 모델 하나에 고정된 봇은 모델명을 생략할 수 있습니다. `@Bot help`로 허용 목록을 확인하세요. `@Bot status`와 `discord doctor`는 `auto`의 실행 가능 여부를 판정하지 않습니다.
3. 결과는 원문에 대한 답글로 게시합니다. 긴 답변은 `[muse 1/2]`처럼 순번을 붙여 나눕니다. 결과가 늦어도 같은 질문을 새 메시지로 다시 보내면 별도 작업으로 처리되어 사용량이 중복될 수 있습니다.

기본 조회 간격은 3초입니다. `python3 -B bothub.py discord run --interval 5`처럼 2~60초로 조정할 수 있습니다. 같은 설정으로 다시 시작하면 마지막 조회 위치부터 확인하며 작성 후 10분을 넘겨 발견한 메시지는 건너뜁니다. 컴퓨터 시계를 맞춰 두세요. 등록된 모델 요청의 작업 기한은 30분입니다.

DM, 허용되지 않은 스레드, 수정된 메시지, 다른 봇이나 웹훅에서 보낸 요청은 처리하지 않습니다. 첨부 파일과 스티커는 모델에 전달하지 않습니다. Discord 요청의 역할은 `worker`, 파일 권한은 `workspace=none`입니다. 외부 서비스에 이미 부여한 별도 권한은 각 서비스에서 확인하세요.

## 5. 중단과 복구

**종료할 때는 Discord 터미널부터 Ctrl+C를 누르고 종료를 기다리세요.** 이미 전달된 모델 작업은 계속될 수 있습니다. 허브와 제품 서버는 필요에 따라 따로 종료합니다.

| 표시 | 대응 |
|---|---|
| `discord_unauthorized`, `discord_invalid_token` | 해당 봇이 멈춥니다. 토큰을 발급한 앱과 설정한 봇 ID를 확인하세요. |
| `discord_forbidden`, `discord_wrong_channel` | 서버, 일반 텍스트 채널 ID, 채널별 권한을 확인한 뒤 다시 점검하세요. |
| `discord_listeners_stopped` | 모든 봇의 수신이 중단됐습니다. 앞선 봇별 오류를 확인하세요. 한 봇이 멈춰도 다른 봇들은 계속 실행될 수 있습니다. |
| `hub_offline`, `discord_rate_limited` | 허브 실행 여부를 확인하고 다음 조회를 기다리세요. 연결 장애나 호출 제한이 발생하면 조회 간격이 늘어납니다. |
| `auto`로 보낼 서비스 없음 | `python3 -B bothub.py routing list`로 정책을 확인하고 `python3 -B bothub.py status`로 후보의 설정과 보류 상태를 확인하세요. |
| `uncertain` | 서비스에 이미 전달됐을 수 있습니다. 답글에 나온 `python3 -B bothub.py get <작업 ID>`와 서비스의 처리 내역을 대조하세요. |
| `held` | 전달 여부가 불명확하거나 검증에 실패한 기록입니다. `@Bot status`에서 보류 건수를 보고 아래 절차로 확인하세요. |

이미 전달됐거나 전달 여부가 불확실한 요청은 다른 서비스로 넘기거나 자동 재전송하지 않습니다. Discord 게시 여부가 불분명한 답글도 자동으로 다시 올리지 않습니다.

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
