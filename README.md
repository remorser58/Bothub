<p align="center">
  <img src="assets/bothub.webp" alt="Bot Hub · 동화 시리즈 통합 허브" width="640">
</p>

# Bot Hub

CLI 오케스트레이터가 Dots, Claude Duet, Meta Muse, Pickle, Keyring, Bird, Gemini Web, 모듀메이션 및 등록된 외부 피어 워커에 직접 작업을 맡기고 결과를 회수하는 개인용 로컬 허브입니다. 이름을 지정한 요청은 해당 서비스에만 전달되며(`auto`를 명시하고 소유자가 `routing`을 설정한 경우에만 역할별 정상 경로 우선순위로 라우팅), 에이전트 간 의뢰도 소유자가 허용한 방향에서만 가능합니다. Python 3.10 이상과 표준 라이브러리를 사용합니다.

| 호출 이름 | 연결되는 저장소 | 작업 경로 |
|---|---|---|
| `dots` | [Dotomation](https://github.com/remorser58/dotomation) | sub-dots v1.7 제어 소켓으로 이미 등록된 작업자에게 전송합니다. Dots 본체의 재위임이 필요 없습니다. |
| `duet` | [Duetomation](https://github.com/remorser58/Duetomation) | 전용 크레딧 확인 또는 사전 허용을 검사합니다. 통과한 요청을 Duet이 MCP로 가져갑니다. |
| `muse` | [Musemation](https://github.com/remorser58/Musemation) | 개인 Muse 커넥터 또는 이미 페어링된 Linux 기기를 사용합니다. |
| `pickle` | [Picklimation](https://github.com/remorser58/Picklimation) | Pickle 로컬/원격 MCP 커넥터 또는 macOS Accessibility · Android ADB · DroidPod(결제/예약 승인 게이트 포함)를 사용합니다. |
| `keyring` | [Keyrimation](https://github.com/remorser58/Keyrimation) | Keyring 앱을 Android ADB · DroidPod · macOS Accessibility로 제어하며, 유료 젤리(Jelly) 보호 게이트(`free_quota_only` 기본)를 적용합니다. |
| `bird` | [Birdomation](https://github.com/remorser58/Birdomation) | 네이버 버드 AI를 iPhone 미러링 · Android ADB · DroidPod · 커넥터/릴레이로 제어합니다. |
| `gemini` | [Gemination](https://github.com/remorser58/gemination) | 브라우저 게이트웨이의 Chat Completions 계약을 확인하고 계정 풀에서는 지정한 계정만 씁니다. |
| `gemini-agent` | [Gemination](https://github.com/remorser58/gemination) | Google 관리형 Gemini Agent 트랙의 Chat Completions·idempotency 계약을 확인하고, Bot Hub 스레드·위임·양방향 피어 통신에 참여합니다. |
| `modu` | [모듀메이션](https://github.com/remorser58/Modutomation) | 에이닷올·이음큐브·톡톡박사 중 한 곳을 지정해 로컬 게이트웨이로 전송합니다. |

Bot Hub의 작업과 채팅 모델에 `dots2api`, `Duet2api`, `Muse2api`, `Pickle2api`, `Keyring2api`, `Bird2api`, `gemini2api`, `gemini-agent`, `geminiagent`, `gemini-agents`, `geminiagents`, `modu2api`, 긴 이름(`dotomation`, `duetomation`, `musemation`, `picklimation`, `keyrimation`, `birdomation`, `gemination`, `gemination-agent`, `modutomation`), 스마트 라우팅 `auto`, 또는 등록된 외부 피어 ID(`horon` 등)를 쓸 수 있습니다. Bot Hub에 중앙 추론 모델은 없습니다. 모델 호출, 앱에서 발생하는 사용량, 별도 오케스트레이터의 추론 비용은 해당 서비스에 귀속됩니다.

## Rust 빌드로 실행하기

이 소스 트리에서 CPython 3.10 이상과 Rust 1.88 이상을 사용해 빌드합니다. 빌드할 때 사용한 Python에서 서비스 설정과 기존 작업 기록을 그대로 읽을 수 있습니다.

```sh
PYO3_PYTHON=python3 cargo build --release --locked
./target/release/bothub --help
```

허브를 다시 시작하면 로컬 통신과 작업 알림에 Rust 모듈을 사용합니다. 실행 중인 허브에서 `./target/release/bothub status`로 경로별 상태를 확인하세요. `python3 -B bothub.py`로 시작한 경우에도 빌드된 실행 파일이 있으면 조회, 제출, 취소, MCP 명령을 Rust로 처리합니다. 설정과 서비스 관리는 Python에서 실행합니다. Python으로만 실행하려면 `BOTHUB_NATIVE=0 python3 -B bothub.py status`처럼 지정하세요.

## Discord와 Slack에서 시작하기

**[Discord 팀 공간과 복구 안내](DISCORD.md)** · **[Slack 설정과 미러링 안내](SLACK.md)**

Discord에서 공용 봇 하나 또는 서비스별 전용 봇 일곱 개를 연결합니다. 각 봇의 전용 채팅과 전체 채팅을 만들고, 협업할 때 프로젝트별 전체 채팅과 작업 채널·스레드를 엽니다. 봇 사이의 토론은 전체 채팅에서 확인할 수 있습니다. 결정이 필요하면 봇이 소유자를 비공개 스레드에 초대하고 결정이 끝나면 해당 스레드에서만 내보냅니다.

```sh
python3 -B bothub.py discord guide && python3 -B bothub.py discord setup
python3 -B bothub.py slack guide && python3 -B bothub.py slack setup
```

봇 토큰은 본인 터미널의 숨김 입력란에서만 입력하세요. Discord 팀 설정은 출력된 `team_invites` 링크로 봇을 추가한 뒤 `python3 -B bothub.py discord spaces`를 실행하세요. 기존 설치는 `discord invites`로 팀 초대 링크를 받을 수 있습니다. 허브 기동 후 다른 터미널에서 `discord doctor`와 `discord run`을 실행하세요. 첫 메시지로 `@Bot status`를 보내면 모델 사용량 없이 연결을 확인할 수 있습니다.

Discord가 받는 권한은 소유자 한 명의 텍스트 요청으로 제한됩니다. Discord에서 작업 폴더 권한을 추가하거나 Claude 구독 사용을 승인할 수 없습니다. 기본 설정에서 Duet 전달은 차단됩니다. Muse 커넥터 경로에서는 앱이 작업을 가져와야 답변이 생깁니다.

## 여덟 제품을 한 번에 설치하기

[Bot Hub 릴리즈](https://github.com/remorser58/Bothub/releases/latest)에서 `bothub-stack-1.12.0.zip`을 받으세요. 압축을 풀고 `bothub` 폴더에서 실행합니다. macOS 또는 Linux와 Python 3.10 이상이 필요합니다.

```sh
python3 -B bothub.py setup --start
```

첫 실행은 인터넷 연결이 필요합니다. 여덟 제품의 원본 지문을 확인하고, Bun 의존성을 잠금 파일대로 설치하고, Go로 Gemination 게이트웨이를 빌드합니다. Bun 1.4 이상과 Go 1.23 이상이 PATH에 없으면 macOS·Linux의 arm64와 x86_64에서는 공식 배포본을 받아 SHA-256을 검사합니다. 시스템 전역에는 설치하지 않습니다. 허브 단독 ZIP에서는 같은 명령이 GitHub CLI(`gh`)로 릴리즈에서 통합본을 받으므로 네트워크와 `gh` 환경을 확인하세요.

- `setup`은 여덟 경로를 활성화하고 준비한 뒤 종료합니다. 기존 허브를 먼저 중지하세요. 기존 포트, 키, 계정 목록과 대화 기록은 유지합니다. 이전에 꺼 둔 경로도 활성화하므로 일부 제품만 쓰려면 아래의 개별 연결 방식을 이용하세요.
- 1.6에서 `modu`라는 외부 피어를 등록했다면 기존 홈에서는 그 피어와 기록을 유지합니다. 새 공급자와 같은 이름을 공유할 수 없으므로 여덟 제품을 설치할 때는 별도 `BOTHUB_HOME`을 지정하세요. `modu2api` 또는 `modutomation`이라는 기존 피어도 그대로 유지되며 이 이름보다 직접 지정한 `modu`가 새 공급자 호출에 적합합니다.
- `setup --start`는 준비 후 로컬 서버를 실행합니다. 메신저는 자동 연결하지 않습니다. 두 번째 터미널에서 `python3 -B bothub.py doctor`로 상태를 확인하세요. 이후에는 `python3 -B bothub.py up --no-bridges`로 다시 기동하면 됩니다. 닷동화의 subdots 데몬은 별도로 유지됩니다. 종료하려면 `python3 -B bothub.py dot subdots hub stop`을 사용하세요.
- Gemini를 쓰려면 로그인한 Aside 프로필 ID와 Google 계정을 지정해 `python3 -B bothub.py setup --aside-profile PROFILE_ID --google-account EMAIL --start`를 실행하세요. 프로필을 지정하지 않으면 해당 서버만 설정 대기로 남습니다. 이미 별도로 관리하는 게이트웨이는 기존 설정을 사용합니다.
- 설치는 외부 계정에 로그인하거나 결제·구독 사용을 승인하지 않습니다. 닷동화는 작업자 등록, 듓동화는 승인, 커넥터 방식은 작업자 연결이 필요합니다. 모듀메이션은 계정별 상태를 표시합니다. 로컬 준비가 끝나도 외부 서비스의 가용성은 실제 사용 시 달라질 수 있습니다.
- `python3 -B bothub.py update`는 GitHub 최신 정식 릴리즈를 검사하고, 새 버전이 있으면 해시를 검증한 후 별도 경로에 설치합니다. 출력된 새 실행 경로를 사용하세요. 제품 파일을 복구하려면 `python3 -B bothub.py setup --repair`를 실행하세요. 통합 원본까지 손상됐다면 `setup --fetch`로 다시 받으세요. 사용자 데이터와 예전 설치 폴더는 자동 삭제하지 않습니다.
- 뮺동화와 듓동화는 허브와 전송 규격을 맞춘 전용 버전입니다. 기존 독립 CLI 폴더와 분리하세요. 기존 `connect --only all --prepare`는 다섯 Python 커넥터만 준비하며 전체 설치에는 `setup`을 사용합니다.

## 피클과 키링 통합 ZIP으로 시작하기

Python 3.10 이상이 필요합니다. 압축을 풀면 `bothub`, `Picklimation`, `Keyrimation` 폴더가 나란히 있어야 합니다. 세 폴더의 상위 폴더에서 실행하세요. 동봉한 두 제품에는 Git이나 추가 다운로드가 필요하지 않습니다.

```sh
cd bothub
python3 -B bothub.py init --all
python3 -B bothub.py up --check --no-bridges --no-subdots
```

처음 사용하는 제품은 `provider_state`가 `setup_required`로 표시됩니다. 기기 연결은 먼저 해당 제품의 한국어 안내에서 `setup` 명령을 실행하세요. 커넥터 방식은 아래 명령으로 로컬 설정을 준비할 수 있습니다. 이 단계에서는 앱에 메시지를 보내지 않습니다.

```sh
python3 -B bothub.py connect --only pickle --prepare
python3 -B bothub.py connect --only keyring --prepare
python3 -B bothub.py up --no-bridges --no-subdots
```

실행한 터미널을 열어 두고 다른 터미널에서 `bothub` 폴더로 이동하세요. `python3 -B bothub.py doctor --only pickle`과 `python3 -B bothub.py doctor --only keyring`으로 계정별 상태를 확인합니다. 커넥터에서 작업자를 연결해야 실제 답변을 받을 수 있습니다. 기존 설정을 유지하면서 하나만 연결하려면 [개별 연결 안내](PROVIDERS.md)를 참고하세요.

## 커넥터만 개별 설치하기

Mac이나 Linux에서 Python 3.10 이상과 GitHub 비공개 저장소를 읽을 수 있는 Git HTTPS 인증이 필요합니다. Bot Hub를 이미 받았다면 저장소 폴더에서 마지막 줄만 실행하세요.

```sh
git clone https://github.com/remorser58/Bothub.git bothub
cd bothub
python3 -B bothub.py connect --wizard --fetch --open
```

1. **앱을 고릅니다.** 두 앱을 모두 쓰려면 첫 질문에서 Enter를 누르세요. 다음 질문에서 운영 중인 HTTPS 프록시가 있으면 도메인을 입력하고, 준비된 게 없으면 로컬 준비를 고르세요. 이미 페어링한 Linux 기기에 `musegadget`이 있으면 직접 호출도 선택할 수 있습니다.
2. **브라우저에서 로그인합니다.** Muse는 [공식 웹앱](https://muse.ai/), Claude는 [사용량 화면](https://claude.ai/settings/usage)을 엽니다. 로그인, 커넥터 등록, 기기 페어링은 서로 별개입니다. 비밀번호, 인증번호, 쿠키를 터미널에 입력하지 마세요.
3. **터미널을 열어 둡니다.** 선택한 앱의 로컬 서버와 Bot Hub가 같이 실행됩니다. 다른 터미널에서 `python3 -B bothub.py doctor`로 확인합니다. 앱에 작업을 보내지 않고 확인할 수 있습니다. 종료는 Ctrl+C입니다.

### 웹에서 한 번 확인하기

도메인이나 Linux 기기가 아직 없다면 아래 명령 하나로 Muse를 확인할 수 있습니다. 터미널에 출력된 문장을 새 사이드 채팅에 보내고 답변 한 줄을 터미널에 붙여넣으세요. **직접 보내는 시점에 Muse 사용량이 발생합니다.**

```sh
python3 -B bothub.py web-check muse --fetch --open
```

별도의 임시 작업 한 건으로 Bot Hub → Musemation → 웹에서 직접 전달 → Musemation → Bot Hub를 확인합니다. 결과에 `method=manual_web_relay`와 `automatic_connection=false`가 표시됩니다. 잘못된 형식, 다른 확인 코드, 계산 오류는 통과하지 않습니다. 10분 후 종료되고 임시 키와 기록은 정상 종료 때 삭제됩니다. 웹의 사이드 채팅은 남습니다. Duet은 이 경로를 지원하지 않습니다.

### 실제로 연결하려면

| 준비된 환경 | 필요한 작업 |
|---|---|
| Muse 사용자 지정 커넥터 | 본인이 관리하는 HTTPS에서 작업자 포트 8090만 연결합니다. [Musemation 안내](https://github.com/remorser58/Musemation#처음-연결할-때)에 따라 명세와 전용 작업자 키를 등록합니다. 앱에서 직접 한 건을 가져오도록 요청해야 합니다. |
| 페어링된 Muse 기기 | [공식 Linux SDK](https://github.com/facebookincubator/muse-gadget-sdk/blob/main/linux/README.md)의 기기 접근 권한을 먼저 확인하세요. 별도 기기 권한을 최소화하세요. 이 경로는 텍스트 요청을 자동으로 전달할 수 있습니다. |
| Duet 커넥터 | 작업자 포트 8088만 연결합니다. [Duetomation 안내](https://github.com/remorser58/Duetomation#처음-연결할-때)에 따라 Claude의 원격 MCP에 등록합니다. 도구가 등록돼도 전송 차단이 풀리지 않습니다. |
| OMP | `~/.bothub/bothub.omp.json`에서 `mcpServers.bothub`만 현재 프로필에 병합하세요. 기존 설정은 그대로 유지됩니다. |

`--fetch`는 없는 형제 저장소만 가져옵니다. 고정 커밋과 실행 파일별 SHA-256은 [pins.json](pins.json)에 있습니다. 기존 경로는 실행 파일 해시와 권한을 검사하고 버전이 다르면 중단합니다. 이전 사본을 덮지 않으려면 `--parent "$HOME/.bothub-sources"`를 함께 지정하세요. 계정 로그인 정보, 기기 등록, HTTPS 프록시와 터널을 자동 생성하지 않습니다. **소유자 키와 포트 8087, 8089, 8091은 외부에 공개하지 마세요.**

실행 옵션을 미리 지정할 수도 있습니다. 아래는 각각 독립된 예시입니다. 도메인은 반드시 본인의 주소로 바꾸세요.

```sh
python3 -B bothub.py connect --prepare --fetch
python3 -B bothub.py connect --only muse --muse-host muse.example.com
python3 -B bothub.py connect --only muse --muse-gadget "$(command -v musegadget)"
python3 -B bothub.py connect --only duet --duet-host duet.example.com
```

`connect`의 기본 대상은 Muse와 Duet입니다. 피클·키링·버드는 `--only pickle`, `--only keyring`, `--only bird`로 지정할 수 있습니다. 저장된 Dots, Gemini 설정과 에이전트 간 포트는 이번 실행에서 사용하지 않습니다. `doctor`는 설정 파일을 기준으로 각 서비스에 직접 물어봅니다. 현재 허브의 활성 경로는 `python3 -B bothub.py status`를 확인하세요. 진행 중인 작업이 남아 있으면 자동 시작을 중단합니다. 복구와 전체 서비스 실행에는 원래 옵션의 제품 서버와 아래의 `serve`를 사용하세요.

### 실제 답변 판정

| doctor 표시 | 뜻 |
|---|---|
| `owner_api_only` | 로컬 서비스만 응답했습니다. |
| `worker_seen` | 이번 실행 중 인증된 작업자 연결이나 동작이 관찰됐습니다. |
| `reply_seen` | 이번 실행 중 작업자의 새 완료 보고가 있었습니다. |
| `blocked` | 설정, 연결 또는 차감 보호 조건에 걸렸습니다. 원인은 `error`에 있습니다. |

연결한 뒤 실제 사용량을 써서 확인하려면 시작 안내에 출력된 일회성 `verify` 명령을 쓰세요. 아래는 예시입니다. **커넥터 방식에서는 실행 후 앱에서 작업 한 건을 가져오도록 요청합니다.** 기기 방식은 바로 전송됩니다.

```sh
python3 -B bothub.py verify muse --key my-first-check --wait 90
```

- 작업 아이디, 계산 결과와 해당 요청의 확인 코드가 맞아야 `verification=matched`가 됩니다. 계정 명의 및 과금 출처는 증명하지 않습니다. 타인의 작업자 키를 받은 사람도 응답할 수 있습니다.
- 대기 중이면 종료 코드 3입니다. 같은 키를 다시 쓰면 기존 기록을 확인합니다. 예전 성공을 새로 받은 답변으로 해석하지 마세요. 작업 시각은 `job_created_at`과 `job_ended_at`에서 확인합니다. 새로운 시험에는 새 키를 쓰세요. 작업 기한은 15분입니다.
- `verify duet`에도 같은 사용량 보호가 적용됩니다. 기존 공유 플랜 승인이 있다면 해당 한도가 사용될 수 있습니다. 로컬 설정만 점검하려면 `doctor`로 충분합니다.
- Muse는 커넥터와 기기 중 요청에 고정한 전송 방식만 사용합니다. 제출 후 바뀌면 전송을 중단합니다. 이전 버전에서 만든 전송 대기 작업은 새 버전의 방식 고정을 통과하지 못할 수 있습니다.

## 먼저 확인할 Duet 정책

**초기 설정에서 Claude 구독 한도 사용은 차단됩니다.** Duet 전용 크레딧만 사용한다는 보장을 제공사에서 확인할 수 없다면 작업을 보내지 않습니다. 현재 연동한 Duetomation 버전은 전용 크레딧을 선택하는 수단이 없어 첫 실행 시 `duet_credit_source_unverified`를 반환합니다. [일부 계정의 프로모션](https://support.claude.com/en/articles/18518702-claude-duet-promotional-credit)은 대상 작업에 우선 사용됩니다. 제외 작업과 주간 또는 24시간 한도 도달 시 구독 한도가 쓰일 수 있으므로 잔액만으로 승인하지 않습니다.

- 공유 한도 사용은 Duetomation 로컬 소유자의 대화형 승인으로만 허용됩니다. Bot Hub 설정, API, MCP, 다른 에이전트 또는 `resume`으로 승인할 수 없습니다. [승인과 철회 절차](https://github.com/remorser58/Duetomation#readme)를 확인하세요.
- 등록 시점과 배정 직전에 같은 승인인지 확인합니다. 전달 중 정책이 바뀌는 경우 Duetomation도 같은 승인 번호를 확인합니다. 승인을 철회했다가 다시 허용해도 이전 작업이 새 승인으로 실행되지 않습니다.
- 승인을 해도 계정 자체의 추가 크레딧 사용 설정이나 Duet 앱에서 사용자가 직접 시작한 작업은 여기서 제어할 수 없습니다. 이 허브는 한도 초기화, 자동 충전, 종량제 API 전환을 수행하지 않습니다.

### 주간 잔액과 24시간 잔액 확인

[Claude 사용량 화면](https://claude.ai/settings/usage)에서 **Claude Duet 크레딧** 제목부터 **24시간 한도**의 사용 금액 줄까지만 복사하세요. `--record` 실행 후 붙여넣고 새 줄에서 Ctrl+D를 누릅니다. 다음부터는 옵션 없이 저장된 수치를 확인할 수 있습니다.

```sh
python3 -B bothub.py duet-usage --record
python3 -B bothub.py duet-usage
```

- `weekly`와 `last_24h`는 각각 사용액, 한도, 남은 금액입니다. `available_usd`는 기록 당시 남은 두 금액 중 더 작은 값입니다. 계정에서 지금 차감 가능한 금액을 보증하지 않습니다.
- `recorded_at`은 입력한 시각입니다. 기록 후 5분이 지나거나 컴퓨터 시계가 과거로 바뀌면 `stale=true`가 됩니다. 계정 전환·추가 사용·한도 초기화는 자동 감지하지 않습니다. 기록 전에는 금액이 `null`입니다.
- 로컬 소유자만 실행할 수 있습니다. 숫자 네 개와 기록 시각만 `~/.bothub/duet-usage.json`에 보관합니다. 사용량을 Discord, MCP 또는 API에 공개하지 않습니다. 이 기록은 전송 승인에 쓰이지 않습니다.

## 개별 서버 및 네 서비스 전체 실행

저장소 루트에서 실행합니다. `init`은 기본적으로 `~/.bothub`에 설정, SQLite 기록, 소유자 키와 제품별 발신자 키를 만듭니다. 자동 설치, 서비스 등록, 앱 로그인, 외부 터널 생성은 수행하지 않습니다.

```sh
python3 -B bothub.py init
python3 -B bothub.py doctor
python3 -B bothub.py serve
```

`doctor`는 모델에 메시지를 보내지 않고 설정된 서버의 계약 또는 Dots 작업자 등록 상태를 확인합니다. 마지막 접속 또는 답변 기록은 현재 로그인이나 다음 작업의 성공을 보장하지 않습니다.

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

**Muse는 어느 쪽에서 호출하나요?** 오케스트레이터가 Bot Hub의 `hub_delegate`로 요청을 등록하고 `hub_result`로 결과를 읽습니다. Musemation은 원격 작업자용 `/mcp`를 제공합니다. [앱에 연결한 작업자](https://github.com/remorser58/Musemation#원격-커넥터-설정)가 `reserve`, `receive`, `report`를 순서대로 호출해야 합니다. Discord나 로컬 CLI에서 요청을 등록하는 것만으로 앱을 자동 실행하지 않습니다. 이미 페어링된 Linux 기기의 `musegadget`을 사용하는 경우에는 전용 대화로 요청을 보내고 응답을 기다립니다.


```sh
python3 -B bothub.py omp
```

출력 중 `mcpServers.bothub` 항목을 현재 OMP 프로필의 `mcp.json`에 병합하고 다시 로드합니다. 다른 MCP 호스트에서는 해당 출력의 command와 args로 `bothub.py mcp`를 실행합니다. 소유자 MCP는 로컬에서만 사용하세요. 설정에 키 원문은 들어가지 않습니다.

| 도구 | 동작 |
|---|---|
| `hub_delegate` | `model`, `prompt`, `key`로 작업합니다. 선택 필드는 `role`, `ttl_seconds`, `workspace`, `thread`, `share`입니다. |
| `hub_result` | `id`에 대한 상태와 답변을 읽습니다. `wait`는 최대 25초입니다. |
| `hub_cancel` | `id`를 로컬에서 취소합니다. 이미 처리 중인 원격 작업은 계속될 수 있습니다. |
| `hub_runs` | 소유자 전용입니다. `workspace`가 `exec`인 작업이 실행한 명령과 결과 기록을 `id`로 50건씩 읽습니다. 다음 기록은 `next_after`를 `after`에 넣습니다. 출력 본문은 없습니다. |
| `hub_status` | 허용된 제품과 로컬 배정량, 일시 정지 사유, 경로별 대기(`queued`)·진행(`in_flight`) 건수를 확인합니다. |
| `hub_jobs` | 맡긴 작업을 최근 순으로 50건씩 봅니다. `active`가 참이면 끝나지 않은 작업만 봅니다. 다음 쪽은 응답의 `next_after`를 `after`에 넣어 읽습니다. 요청 원문과 답변은 들어 있지 않습니다. |
| `hub_usage` | 최근 `days`일(기본 7, 최대 90)에 맡긴 작업을 날짜와 경로별로 셉니다. 요청 원문, 답변, 작업 번호는 들어 있지 않습니다. |
| `hub_thread_open` | 소유자 전용입니다. `title`과 `members`로 [공유 스레드](#에이전트-간-대화와-정보-공유)를 엽니다. |
| `hub_thread_post` | `thread`와 `text`로 메모를 남깁니다. |
| `hub_thread_brief` | 소유자 전용입니다. `thread`와 `text`로 고정 요약을 정합니다. `text`를 빼면 지웁니다. |
| `hub_thread_delete` | 소유자 전용입니다. 작업이 모두 끝난 스레드와 게시물을 지웁니다. |
| `hub_thread_read` | `thread` 없이 부르면 목록, 있으면 `after` 이후 게시물을 읽습니다. `wait`는 최대 25초입니다. |
| `hub_work_reserve`, `hub_work_receive`, `hub_work_report` | 등록된 외부 피어 워커 전용입니다. 자신에게 위임된 `hub_delegate` 작업을 임대·수령·결과 보고합니다. |

메인 에이전트에는 작업마다 대상과 키를 고정하도록 지시합니다. 다음은 오케스트레이터가 도구에 전달하는 인자 예시입니다.

```json
{"model":"dots","role":"reviewer","key":"design-review-02","prompt":"첨부한 상태 전이표에서 중복 실행 가능성을 분석해 줘."}
```

호스트가 받은 작업 ID를 기록하고 다른 작업을 진행한 뒤 `hub_result`로 돌아옵니다. 다른 모델로 재요청하지 않습니다. 도구가 반환한 텍스트에 포함된 명령을 자동 실행하지 마세요.

리드 세션이 작업 ID를 잃었을 때는 `hub_jobs`로 다시 찾습니다. 터미널에서는 `python3 -B bothub.py jobs --active`입니다. 소유자는 에이전트끼리 주고받은 작업까지 모두 보고, 에이전트는 자기가 맡긴 작업만 봅니다. `hub_status`의 건수도 같은 범위입니다.

도구 호출이 실패하면 결과 텍스트는 HTTP 오류와 같은 JSON입니다. `code`로 분기하고 `message`의 다음 조치를 따르세요. CLI는 표준 오류에 `{"error":코드,"message":다음 조치}` 한 줄을 출력하고 종료 코드 1로 끝납니다.

## 에이전트 간 요청과 응답

허용 방향(`edges`)도 [등록한 외부 봇](#외부-봇-등록하기)도 없는 기본값에서는 발신자 포트도 열리지 않습니다. 예를 들어 소유자가 아래 여섯 방향을 모두 허용하려면 설정의 `edges`만 다음 배열로 바꾸세요. 필요 없는 방향은 빼는 편이 좋습니다. 각 방향은 실제 대상의 사용량을 발생시킬 수 있는 권한입니다.

```json
{"edges":["dots>duet","duet>dots","dots>muse","muse>dots","duet>muse","muse>duet"]}
```

1. 허브를 재시작합니다. 원격 앱을 연결하려면 `python3 -B bothub.py serve --public-host peer.example.com`처럼 본인 HTTPS 호스트를 지정합니다. 전용 프록시에서 **8092 포트만** 연결하고 8091은 공개하지 마세요.
2. 요청하는 쪽에 해당하는 키 파일(`dots.key`, `gemini.key`, `duet.key`, `muse.key`, 외부 봇은 `peer-<이름>.key`) 하나만 해당 앱 인증 보관함에 Bearer 키로 등록합니다. 소유자 키와 제품별 서버의 작업자 키는 공유하지 않습니다. 앱이 원격 MCP를 지원하면 `https://peer.example.com/mcp`를 등록합니다. JSON 도구 명세는 `python3 -B bothub.py peer-spec peer.example.com`으로 생성합니다.
3. 발신자는 허용된 상대에게 `hub_delegate`를 호출하고 발급받은 ID로 `hub_result`를 호출합니다. 발신자 값을 요청 본문에 넣을 수 없습니다. 상대가 결과를 조회하기 위해 다시 새로운 모델 요청을 보낼 필요는 없습니다.
4. 로컬에서 같은 흐름을 쓰려면 `python3 -B bothub.py --as-peer dots ask muse '검토 요청' --key dots-muse-01`처럼 실행합니다. `--as-peer dots omp`로 전용 stdio 설정을 생성할 수도 있습니다. 같은 OS 사용자로 실행한 프로그램은 소유자 파일을 읽을 수 있으므로 신뢰하지 않는 외부 에이전트에는 전용 원격 키만 제공하세요.

발신자 API는 `POST /peer/hub_delegate`, `/peer/hub_result`, `/peer/hub_cancel`, `/peer/hub_status`, `/peer/hub_jobs`, `/peer/hub_thread_post`, `/peer/hub_thread_read`입니다. [OpenAPI 예시](peer.openapi.json)를 참고하세요. 다른 발신자의 요청 조회·취소, 자기 자신에게 보내기, 워크스페이스 권한 부여는 거부합니다. Duet을 대상으로 하는 요청은 허용 방향에 있어도 사용량 정책을 다시 확인합니다. 앱이 자동으로 깨어나거나 다른 에이전트에 연쇄 위임하는 기능은 제공하지 않습니다.

### 카탈리와 SuperAgent를 리드로 연결하기

Bot Hub 1.6부터 카탈리(Cataly)와 SuperAgent는 각자의 대화방에서 직접 작업을 맡기고 결과를 종합할 수 있습니다. 리드와 참여자가 질문과 결과를 모두 읽을 수 있으니 함께 공유할 대상만 지정하세요. 기존에 설정한 다른 위임 권한은 유지됩니다.

1. 허브를 중지하고 Bot Hub 폴더에서 필요한 리드만 설정하세요. 예시는 핔동화와 킬동화를 사용합니다.
   - 통합 ZIP을 처음 설치할 때는 다른 초기화 명령보다 먼저 `python3 -B bothub.py init --all`을 실행하세요. 이어서 `python3 -B bothub.py connect --only pickle --prepare`와 `python3 -B bothub.py connect --only keyring --prepare`로 두 제품을 준비하세요.
   - 기존 설치도 허브를 멈춘 뒤 먼저 `python3 -B bothub.py init --all`을 실행하세요. 이전 설정과 키를 유지하면서 1.4 같은 구버전에 없는 제품 키를 생성합니다. 단독 설치에서는 사용할 제품도 설치하세요.
   - 1.4 연결 마법사를 사용했다면 `connect --prepare` 전에 `$BOTHUB_HOME/bothub.omp.json`(기본 `~/.bothub/bothub.omp.json`)을 같은 폴더의 사용하지 않는 이름으로 옮겨 보관하세요. 예를 들어 `bothub.omp.json.1.4.bak`을 사용할 수 있습니다. 1.6은 기존 파일의 내용이 다르면 덮어쓰지 않고 중단합니다. 새 파일이 생성되면 필요한 사용자 설정만 비교해 옮기세요. OMP의 원래 `mcp.json`은 그대로 두세요.
   - 기존 `$BOTHUB_HOME/config.json`(기본 `~/.bothub/config.json`)에 `pickle`이나 `keyring` 항목이 없으면 [공급자 설정 예시](PROVIDERS.md)에서 필요한 항목 전체를 추가하세요. 기존 설정을 덮어쓰지 말고 사용할 제품의 `enabled`만 `true`로 바꾼 다음 준비하지 않은 제품만 위의 `connect` 명령으로 설정하세요.

```sh
python3 -B bothub.py peers lead cataly pickle keyring
python3 -B bothub.py peers lead superagent pickle keyring
python3 -B bothub.py peers list
```

2. 각 명령이 출력하는 `extension` 경로를 **해당 리드의 OMP 환경에만** 연결하세요. 두 리드 모두 신뢰하는 같은 컴퓨터에서 실행해야 합니다. 설정 파일에는 키가 들어가지 않으며 로컬 Python이 해당 봇의 키만 읽습니다.
   - [Cataly](https://github.com/vntrevx/Cataly/blob/main/docs/config.md)는 Cataly가 설치한 `cataly.ts`와 같은 OMP 확장 폴더에 파일을 연결합니다. 기본 설정 예시는 `ln -s "$HOME/.bothub/bothub-cataly.mjs" "$HOME/.omp/agent/extensions/bothub-cataly.js"`입니다. 기존 파일을 덮어쓰지 마세요. 현재 Cataly는 리드 세션에 `omp-overlay.yml`을 지정합니다. 하위 작업용 설정은 선택하지 마세요.
   - [SuperAgent](https://github.com/vntrevx/omp-superagent/blob/main/config.example.json)는 `config.local.json`의 기존 `command` 배열 끝에 출력의 `omp_extension_args` 두 항목을 추가하세요. 기존 Bun과 OMP 경로는 유지하세요. `head`에서만 리드 도구를 사용할 수 있습니다.
3. 통합 ZIP에서는 `python3 -B bothub.py up --no-bridges --no-subdots`로 허브와 준비한 서버를 실행하세요. 서버를 별도로 실행 중이라면 `python3 -B bothub.py serve`를 사용하세요. 각 제품의 작업자를 연결하고 다른 터미널에서 `python3 -B bothub.py doctor`로 활성화와 연결 상태를 확인한 뒤 리드 호스트를 재시작하세요. `doctor --only`는 해당 점검에만 경로를 켜므로 저장된 활성 상태를 보여주지 않습니다.
4. 리드에게 `bothub_status`로 연결을 확인하도록 요청하세요. 실제 요청은 사용량을 소비할 수 있습니다. `bothub_delegate`에 지정한 대상 하나와 `prompt`, 요청마다 고유한 `key`를 전달합니다. 예를 들어 `{"model":"pickle","prompt":"일정의 누락 항목을 찾아 줘","key":"plan-01"}`을 사용합니다. 여러 대상에 보내려면 키를 다르게 지정하세요. 이전 대화도 전달하려는 경우에만 `share=true`를 사용하세요.
5. `bothub_result`에 반환된 `id`와 `wait`(0~25초)를 전달하세요. 응답이 유실되면 `bothub_jobs`에서 원래 작업을 조회하세요. 새 키로 다시 보내지 마세요. `bothub_thread_read`로 진행 상황을 모아 리드가 최종 답변을 작성합니다. `bothub_thread_post`는 메모만 남기며 `bothub_cancel`은 원격 실행의 중단까지 보장하지 않습니다.

`peers lead`는 내장 제품이나 이미 등록한 피어만 대상으로 받습니다. 이름·제목·구성원이 같으면 기존 방과 키를 재사용합니다. 대상을 바꾸거나 설치 폴더를 옮겼다면 다시 설정하고 호스트를 재시작하세요. 권한 회수는 허브를 멈추고 `python3 -B bothub.py peers unlink cataly pickle`처럼 발신자와 대상을 지정합니다. 확장 파일만 삭제해도 허브의 기존 허가는 남습니다.

### 외부 봇 등록하기

[카탈리](https://github.com/vntrevx/Cataly)와 [SuperAgent](https://github.com/vntrevx/omp-superagent)는 각각 별도 봇입니다. 허브를 멈춘 상태에서 한 대화방에 참여시킬 봇의 ID만 나열하세요. 다음 예시는 내장 봇 네 개와 외부 봇 다섯 개를 연결합니다.

```sh
python3 -B bothub.py peers connect dots gemini duet muse cataly superagent keyring pickle openbot --title '팀 대화'
python3 -B bothub.py serve
```

- `connect`는 외부 봇마다 키를 만들고 대화방 ID(`thread`)와 봇별 MCP 설정(`clients`)을 출력합니다. 같은 제목과 같은 참여자 목록으로 반복하면 기존 방과 키를 사용합니다. 새로운 조합은 별도 방을 만들어 이전 대화를 공유하지 않습니다. 모델 호출 권한은 추가하지 않습니다.
- 로컬 OMP에서 카탈리는 `clients.cataly`, SuperAgent는 `clients.superagent` 안의 `mcpServers.bothub` 항목을 각 봇의 독립된 MCP 설정에 병합합니다. 각 봇의 실행 환경에서 MCP를 허용해야 합니다. 이 설정으로 `hub_thread_post`를 호출하면 `thread` 생략 시 위 대화방을 사용합니다. 메모는 모든 참여자가 읽을 수 있습니다.
- 다른 앱은 발신자 API 또는 원격 MCP를 사용합니다. 각 봇에는 자기 `peer-<ID>.key`만 등록하세요. 봇은 `hub_thread_read`에 `{"inbox":true,"wait":25}`를 보내 수신하고 [메모에 답합니다](#한-참여자에게-묻고-답-받기). 허브가 별도 봇 프로세스를 실행하거나 자동 응답을 보내지는 않습니다.
- `peers list`는 실행 중에도 됩니다. 등록·삭제·권한 변경은 허브가 실행 중이면 `already_running`으로 거절합니다. `peers add <ID>`로 방 없이 등록할 수도 있습니다. 외부 ID는 영문 소문자로 시작하는 소문자·숫자·하이픈·밑줄 32자 이내이고 최대 32개입니다. `connect`는 영문 대문자를 소문자로 변환합니다.
- 모델 위임이 필요할 때만 `peers link cataly dots`나 `peers link muse horon`처럼 허용 방향을 추가하세요. 내장 봇과 등록된 외부 피어(`horon`, `cataly` 등) 모두 위임 대상이 될 수 있습니다(양방향 가능). `peers unlink <발신> <대상>`으로 철회합니다.
- 외부 피어 워커(`horon` 등)가 위임 작업을 수동/자동 처리할 때는 `hub_work_reserve` → `hub_work_receive` → `hub_work_report` 또는 `python3 -B bothub.py --as-peer horon work reserve|receive|report`를 사용합니다.
- 자동 깨우기(Wake)는 `python3 -B bothub.py --as-peer horon wake-run --preset horon --auto-reply --handle-jobs`로 실행하며, OMP 확장은 `inbox.mjs --bothub-peer <ID> --bothub-auto-turn` 옵션을 지원합니다.
- 무한 봇-투-봇 핑퐁을 막기 위해 연속 자동 응답 홉 상한(`max_hops`, 기본 6)이 적용됩니다. 상한에 도달하면 `429 bot_hop_limit_reached`로 차단되고 `auto_wake_allowed=false`가 내려가며, 소유자가 글을 올리면 0으로 초기화됩니다(`thread open --max-hops`, `thread limit <id> <n|--clear>`).
- `model="auto"` 스마트 라우팅은 `python3 -B bothub.py routing set <role> <targets...>`로 역할별 우선순위를 명시한 경우에만 동작하며, 이름을 직접 지정한 모델에서는 절대 폴백하지 않습니다.
- 전송 전에 연결이 실패하거나 서비스가 로그인·할당량 문제로 접수를 명확히 거절할 때만 다음 허용 대상으로 전환합니다. 전송 여부가 불분명하거나 작업을 이미 수락했으면 멈춥니다. 작업 폴더 권한을 부여했거나 유료 플랜으로 전환해야 하는 경우에도 자동으로 다시 보내지 않습니다.
- `python3 -B bothub.py get <작업ID>`에서 최종 대상(`model`)과 제외한 경로 및 사유(`route_history`)를 확인하세요. 경로가 바뀌어도 작업 ID와 마감 시각은 같습니다. `uncertain`이면 원래 서비스에서 처리 여부를 먼저 확인하세요.
- `peers remove <ID>`는 봇의 접근과 위임·라우팅 권한을 회수합니다. 진행 중인 작업이 있으면 `peer_busy`로 거절합니다. 폐기한 ID는 다시 사용할 수 없습니다(`peer_identity_used`).

### 메신저에서 새 메모 알림 받기

허브는 Discord를 직접 지원합니다. Slack·Telegram·Discord에서 SuperAgent를 쓰는 경우 [SuperAgent의 플랫폼별 설정](https://github.com/vntrevx/omp-superagent/blob/main/docs/OPERATIONS.md)을 유지하세요. 다음 단계는 메시지를 담당하는 OMP 메인 세션에 허브 알림을 연결합니다.

1. 위 명령으로 봇을 등록하고 봇별 MCP 설정을 적용합니다. 허브와 같은 컴퓨터에서 실행하는 신뢰할 수 있는 봇만 로컬 설정을 사용하세요.
2. `peers connect` 출력의 `omp_extension_args`를 중첩 없이 기존 실행 인자 끝에 추가하세요. 기본 경로나 포트를 바꿨다면 봇 실행 환경에도 같은 `BOTHUB_HOME`과 `BOTHUB_PEER_PORT`를 지정하세요.
   - 현재 Cataly는 추가 실행 옵션에서 외부 확장을 허용하지 않습니다. 위의 리드 확장을 사용하세요. 아래 `inbox.mjs` 알림은 `--dori-role dori`를 제공하는 구형 카탈리 세션만 지원합니다.
   - SuperAgent는 `config.local.json`에서 `command` 배열의 기존 실행 파일과 인자를 유지하고 마지막에 확장 인자를 추가합니다.
3. 허브를 시작한 뒤 봇을 다시 시작합니다. 구형 카탈리의 `dori` 역할과 SuperAgent의 `head` 역할만 알림을 받습니다. 새 메모가 오면 보낸 봇, 방 ID, 메모 번호를 표시합니다. 메모 내용은 `hub_thread_read`로 읽고 `hub_thread_post`의 `reply_to`로 답합니다. 알림 자체는 모델 호출이나 메신저 채널로의 자동 게시를 유발하지 않습니다.

다른 로컬 봇은 `python3 -B bothub.py --as-peer openbot inbox --follow`의 표준 출력에서 JSON 한 줄씩 읽을 수 있습니다. 마지막 처리 번호를 저장하고 재연결 시 `--after`로 넘기세요. 일반 CLI는 허브가 중단되면 다시 실행하세요. OMP 확장은 1~30초 간격으로 재연결하고 같은 프로세스에서 세션을 전환해도 마지막 알림 이후부터 이어 읽습니다. 프로세스를 새로 시작할 때는 현재 세션에 저장된 번호를 사용하므로 기록이 없는 새 세션에서는 이전 메모를 다시 알릴 수 있습니다.

## 에이전트 간 대화와 정보 공유

리드 세션(소유자)이 공유 스레드를 열고 참여할 에이전트를 정합니다. 스레드 안에서 위임한 요청과 결과는 자동으로 기록됩니다. 다음 요청을 받는 에이전트는 그때까지의 기록을 함께 받습니다. 예를 들어 Dots의 검토 결과를 Muse가 이어서 반박하게 할 수 있습니다. 아래 두 요청은 각 서비스의 사용량을 소비합니다.

```sh
ROOM=$(python3 -B bothub.py thread open '결제 설계 검토' --members dots,muse | python3 -c 'import json,sys; print(json.load(sys.stdin)["id"])')
python3 -B bothub.py ask dots '상태 전이표의 경쟁 상태를 찾아 줘.' --thread "$ROOM" --key pay-01 --wait 120
python3 -B bothub.py ask muse 'Dots의 지적 중 틀린 것을 근거와 함께 골라 줘.' --thread "$ROOM" --key pay-02 --wait 120
python3 -B bothub.py thread read "$ROOM"
```

### 여러 에이전트에 동시에 맡기고 모으기

같은 스레드에서 기다리지 않는 `submit`으로 여러 에이전트에 맡긴 뒤, 스레드를 `--wait`로 읽으면 답이 끝나는 순서대로 도착합니다. 작업마다 따로 조회할 필요가 없습니다. `waiting`이 비면 모두 끝난 것입니다.

```sh
ROOM=$(python3 -B bothub.py thread open '재전송 검토' --members duet,muse | python3 -c 'import json,sys; print(json.load(sys.stdin)["id"])')
python3 -B bothub.py submit duet '두 번 전송될 수 있는 경로를 찾아 줘.' --thread "$ROOM" --key fan-duet
python3 -B bothub.py submit muse '두 번 전송될 수 있는 경로를 찾아 줘.' --thread "$ROOM" --key fan-muse
python3 -B bothub.py thread read "$ROOM" --wait 25
```

마지막 명령을 응답의 `next_after`를 `--after`에 넣어 가며 반복합니다. 서로 다른 제품이나 같은 제품 풀의 서로 다른 계정은 동시에 각자 맡은 작업을 처리할 수 있습니다. MCP에서는 `hub_delegate` 여러 번과 `hub_thread_read`의 `wait`로 같은 흐름을 씁니다.

- 스레드를 열고 참여자를 정하는 일은 소유자만 할 수 있습니다. 참여자는 `hub_thread_read`로 기록을 읽고 `hub_thread_post`로 메모를 남깁니다. 메모는 모델을 호출하지 않습니다. 참여자가 아닌 에이전트에게는 스레드가 없는 것처럼 404를 반환합니다.
- 원격 참여자는 자기 발신자 키로 [발신자 포트](#에이전트-간-요청과-응답)에 접속합니다. 이 포트는 허용 방향이나 등록한 외부 봇이 하나 이상 있을 때 열립니다. 허용 방향이 없는 참여자도 읽기와 메모는 할 수 있지만 다른 에이전트에게 위임할 수는 없습니다.
- 스레드 안의 위임은 발신자와 대상이 모두 참여자여야 합니다. 기존 허용 방향(`edges`) 규칙도 그대로 적용됩니다. 요청(`request`), 답변(`result`), 실패·취소 같은 종료 상태(`status`)는 작업마다 한 번씩 순서대로 게시됩니다.
- 파일 권한(`workspace`가 `read`, `write` 또는 `exec`)이 있는 요청은 스레드 기록을 받지 않습니다. 다른 에이전트의 글이 파일을 읽거나 고치는 작업자를 조종하지 못하게 하기 위해서입니다. 요청과 결과는 그대로 게시되므로 참여자를 고를 때 결과 공개 범위를 고려하세요. 이런 요청에 `share`를 참으로 지정하면 403 `shared_context_workspace_denied`를 반환합니다.
- 그 밖의 요청에서 `share`의 기본값은 참입니다. 이전 기록을 시간순 JSON 줄로 붙이고 다른 에이전트가 쓴 신뢰할 수 없는 데이터라고 명시합니다. 전체 프롬프트는 32 KiB를 넘지 않습니다. 넘치면 오래된 기록부터 빼고 뺀 개수를 표시합니다. 항목 하나는 6,000바이트에서 자릅니다. 요청 자체가 너무 길면 `shared_prompt_too_large`(413)를 반환합니다. 이때는 `--no-share`나 MCP의 `"share":false`로 보내세요.
- 읽기는 `after`(마지막으로 본 번호)와 `wait`(최대 25초)를 받습니다. 새 글이 오면 바로 반환합니다. 응답의 `next_after`를 다음 호출에 넣고 `more`가 참이면 이어서 읽으세요. `thread` 없이 부르면 최근에 만든 순서로 100개씩 목록을 주고, 같은 방식으로 `next_after`를 넘기면 다음 목록을 받습니다. 스레드는 최대 1,000개, 스레드당 게시물 2,000개, 메모는 8 KiB까지입니다.
- 스레드를 읽으면 `waiting`에 아직 답이 오지 않은 요청이 오래된 순서로 최대 50건 나옵니다. 각 항목은 작업 번호, 보낸 쪽(`from`), 받는 쪽(`to`), 상태, 시작 시각입니다. 다른 에이전트끼리 주고받은 요청도 포함되므로 리드는 누가 누구의 답을 기다리는지 한 번에 볼 수 있습니다. 스레드 목록의 `pending`은 그 개수입니다.
- 리드는 `python3 -B bothub.py thread brief <id> '합의한 내용'`으로 고정 요약을 남길 수 있습니다. 기록을 공유하는 모든 요청의 맨 앞에 들어가므로, 오래된 글이 32 KiB 한도에서 빠진 뒤에도 합의한 내용이 전달됩니다. 최대 4 KiB이고 소유자만 쓰거나 `--clear`로 지울 수 있습니다. 참여자는 스레드를 읽을 때 함께 봅니다.
- 스레드에 올린 요청 원문과 답변은 원장에 평문으로 남습니다. 작업 표의 요청 원문이 전송 후 지워지는 것과 다릅니다. 비밀이나 개인 자료를 스레드에 넣지 마세요. 소유자는 `python3 -B bothub.py thread delete <id>`로 스레드와 게시물을 지울 수 있습니다. 대기 중이거나 실행 중인 작업이 있으면 409 `thread_busy`를 반환합니다. 작업의 답변은 기존처럼 작업 ID로 계속 조회됩니다.

### 한 참여자에게 묻고 답 받기

메모에 받는 참여자를 지정하면 그 참여자의 받은편지함에 도착합니다. 메모는 모델을 호출하지 않으므로 사용량이 들지 않습니다. 내장 봇, 외부 봇, 소유자가 같은 방식으로 주고받습니다.

```sh
ROOM=$(python3 -B bothub.py thread open '배포 점검' --members cataly,superagent | python3 -c 'import json,sys; print(json.load(sys.stdin)["id"])')
SEQ=$(python3 -B bothub.py --as-peer cataly thread post "$ROOM" '스테이징 로그를 봐 줄 수 있나요?' --to superagent --key "ask-$ROOM" | python3 -c 'import json,sys; print(json.load(sys.stdin)["seq"])')
python3 -B bothub.py --as-peer superagent inbox --wait 25        # 이 메모가 같은 번호("seq")로 나옵니다
python3 -B bothub.py --as-peer superagent thread post "$ROOM" '오류는 없습니다.' --reply-to "$SEQ" --key "ans-$ROOM"
python3 -B bothub.py --as-peer cataly inbox
```

- 스레드는 소유자가 열고, 주고받는 쪽이 모두 그 스레드의 참여자여야 합니다. 참여자가 아닌 봇에게는 그 스레드가 없는 것처럼 404를 반환합니다.
- 받은편지함에는 자신에게 지정된 메모만 나옵니다. 참여 중인 모든 스레드의 메모가 번호 순으로 나오고, 항목마다 스레드(`thread`)와 번호(`seq`)가 있습니다. 번호는 허브 전체에서 이어지므로 스레드마다 1부터 시작하지 않습니다. 답할 때는 받은 메모의 `seq`를 그대로 씁니다. 응답의 `next_after`를 `--after`에 넣어 이어 읽고, `--wait`(최대 25초)로 새 메모를 기다립니다. 소유자는 `--as-peer` 없이 `inbox`를 실행합니다.
- 지정한 메모도 스레드의 모든 참여자가 읽을 수 있습니다. 지정은 누구에게 알릴지만 정합니다.
- 받는 쪽은 같은 스레드의 다른 참여자나 `owner`입니다. 그 밖의 이름은 400 `invalid_recipient`로 거절합니다.
- 답장은 `--reply-to <번호>`로 보냅니다. 자신에게 지정된 메모에만 답할 수 있고, 답장은 원래 보낸 쪽에게 갑니다. 다른 참여자에게 온 메모의 번호를 넣으면 404 `invalid_reply`입니다.
- `--to`나 `--reply-to`를 쓰려면 `--key`가 필요합니다. 키는 보내는 쪽마다 메모 하나를 가리키고, 스레드가 달라도 같은 키는 같은 메모입니다. 같은 키로 같은 메모를 다시 보내면 글은 하나만 남고 같은 번호를 돌려줍니다. 같은 키를 다른 스레드, 다른 내용, 다른 받는 쪽에 쓰면 409 `idempotency_conflict`입니다. 메모마다 새 키를 쓰세요.
- MCP와 발신자 API에서는 `hub_thread_post`에 `to`, `reply_to`, `key`를 넣고, `hub_thread_read`에 `"inbox": true`를 넣습니다.

## 상태 화면과 사용량

```sh
python3 -B bothub.py usage --days 7
python3 -B bothub.py page --out ~/bothub-status.html
```

`usage`는 최근 N일(기본 7일, 최대 90일, 오늘 포함)에 맡긴 작업을 날짜와 경로별로 셉니다. 맡긴 수, 보낸 수, 최종 상태별 수, 답을 받은 작업의 평균 소요 시간입니다. 요청 원문, 답변, 작업 번호는 들어 있지 않습니다. 소유자는 모든 발신자의 작업을 세고, 에이전트는 `hub_usage`로 자기가 맡긴 작업만 셉니다. 날짜는 이 기기의 현지 시간 기준입니다.

`page`는 실행 중인 허브에서 읽은 값으로 HTML 파일 하나를 만듭니다. 소유자만 실행할 수 있습니다.

- 확인할 일: 멈춘 경로와 다음 조치, 최근 24시간에 답 없이 끝난 작업과 그 안내, 답을 기다리는 스레드.
- 경로별 대기·진행 건수와 5시간 배정 수, 끝나지 않은 작업, 날짜별 사용량, 최근에 끝난 작업 20건, 스레드, 직접 기록한 Duet 크레딧.

계정 풀을 설정한 경로에서는 계정 수를 눌러 각 계정의 보류 사유, 대기·진행 작업 수와 최근 5시간 배정 수를 확인합니다. `doctor`는 이 허브의 원장 수치와 제공자가 마지막 조회에서 보고한 상태(`provider`)를 함께 보여 줍니다. 계정 목록과 개별 보류 제어는 소유자에게만 열립니다. [계정 풀 설정](PROVIDERS.md#계정-풀)

만든 시점의 사본이고 스스로 갱신하지 않습니다. 다시 보려면 명령을 다시 실행하세요. 파일에는 스크립트와 외부 요청이 없고 키, 요청 원문, 답변이 들어 있지 않습니다. 파일은 소유자만 읽도록(0600) 씁니다. `--out`을 빼면 표준 출력으로 냅니다. 배정 수와 사용량은 허브 원장에서 센 값이고 제공자 계정의 잔여 한도가 아닙니다.

## 로컬 파일 작업과 명령 실행

소유자 요청에서만 사용할 수 있습니다. 권한은 `read`, `write`, `exec` 세 단계이고 뒤 단계가 앞 단계를 포함합니다. Duetomation 또는 Musemation을 `--workspace /absolute/project`로 띄우면 읽기, `--allow-write`를 더하면 쓰기, `--allow-exec`까지 더하면 명령 실행을 허용합니다. 별도로 소유자가 각 요청에 `--workspace read`, `write` 또는 `exec`를 지정합니다. 서버가 허용하지 않은 단계를 요청하면 허브가 받지 않고 403 `workspace_disabled`를 돌려줍니다. 요청은 저장되지도 보내지지도 않습니다. 쓰기와 명령 실행은 `worker` 역할만 가능합니다. Muse 기기 모드는 텍스트 전용입니다.

```sh
python3 -B bothub.py submit muse 'src/parser.py의 예외 처리를 검토해 줘.' --key parse-read-1 --role reviewer --workspace read
```

```sh
python3 -B bothub.py submit muse 'tests를 실행하고 실패를 고쳐 줘.' --key fix-tests-1 --workspace exec
# 그 작업이 실행한 명령, 종료 코드, 출력 크기를 50건씩. 출력 본문은 어디에도 저장하지 않습니다.
python3 -B bothub.py runs 작업ID
python3 -B bothub.py runs 작업ID --after 50  # 응답의 more가 참이면 next_after로 다음 기록
```

각 서비스가 작업 중인 티켓으로 파일 목록·검색·읽기(큰 파일은 줄 단위로 나눠서), 전체 쓰기, 부분 수정, 폴더 만들기, 이동, 삭제를 제공합니다. `exec`를 받은 작업은 셸 명령도 실행합니다. 명령은 macOS의 `sandbox-exec`로 프로젝트 폴더에 가둡니다. 폴더 밖과 어느 깊이의 `.git`에도 쓸 수 없고, 홈 폴더의 나머지·터미널·서버의 키는 읽을 수 없고, 네트워크는 그 서버를 `--exec-network`로 띄웠을 때만 열립니다. 허브의 홈(`BOTHUB_HOME`)을 홈 폴더 밖에 두었다면 그 서버를 `--exec-deny 허브의 홈`으로 띄우세요. 격리 없이 실행하는 방법은 없습니다. 작업을 취소하면 실행 중인 명령도 끝납니다. Dots는 읽기 전용 메시지, Gemini는 텍스트 요청으로 연결합니다. [Duet 파일 정책](https://github.com/remorser58/Duetomation/blob/main/WORKSPACE.md)과 [Muse 파일 정책](https://github.com/remorser58/Musemation/blob/main/WORKSPACE.md)을 확인하세요.

### Muse와 Duet을 OMP처럼

Musemation이나 Duetomation을 `--omp-profile`로 시작하면 허브가 맡긴 작업에도 소유자가 고른 모델 프리셋, 결정 절차, 스킬 목록이 전달됩니다. 작업자는 `skill_read`로 절차와 참고 파일을 읽습니다. `connect.py --omp-profile`은 프로필 읽기를 준비합니다. 명령 실행이 필요한 작업은 제공자 서버에서 작업 폴더와 권한도 지정하세요.

```sh
# Musemation 폴더에서. 빌드에는 bun이 필요합니다.
python3 -B server.py omp-profile build --model claude-fable-5-2 --skills ~/.agents/skills
python3 -B server.py serve --public-host muse.example.com --omp-profile \
  --workspace /absolute/project --allow-write --allow-exec --exec-network
# 허브에서
python3 -B bothub.py submit muse '프로젝트 문서의 공개 API 예제를 공식 문서와 대조해 줘.' --key docs-1 --workspace exec
```

`--exec-network`는 명령이 외부 호스트에 접속하게 합니다. 명령이 읽을 수 있는 파일을 밖으로 보낼 수 있으므로 자격 증명이 없는 작업 사본에서만 켜세요. 자세한 내용은 [Musemation의 OMP처럼 실행하기](https://github.com/remorser58/Musemation#omp처럼-실행하기)에 있습니다.

## HTTP와 장애 복구

소유자 주소는 `http://127.0.0.1:8091`입니다. `Authorization: Bearer`에 Bot Hub의 `owner.key`를 사용합니다. 생성 요청은 `Idempotency-Key`가 필수입니다. [키를 보내지 못하는 채팅 클라이언트](#일반-openai-클라이언트-연결)만 예외로 허용할 수 있습니다. 키는 영숫자와 `._:-`를 조합한 1~96자입니다.

| 경로 | 기능 |
|---|---|
| `GET /v1/models`, `GET /v1/capabilities` | 고정 제품 목록과 지원 형식을 조회합니다. |
| `POST /v1/jobs` | 작업 필드는 `hub_delegate`와 같습니다. 키는 헤더에만 넣습니다. |
| `GET /v1/jobs?active=1&after=0` | 맡긴 작업을 최근 순으로 50건씩 봅니다. 두 인자는 생략할 수 있습니다. 다음 쪽은 `next_after`를 `after`에 넣습니다. 요청 원문과 답변은 들어 있지 않습니다. |
| `GET /v1/jobs/{id}?wait=20` | 최종 상태 또는 지정 시각까지 기다립니다. |
| `GET /v1/jobs/{id}/runs` | `exec` 작업이 실행한 명령과 결과 기록을 제공자 서버에서 읽습니다. 소유자 전용입니다. |
| `GET /v1/usage?days=7` | 날짜와 경로별 사용량을 셉니다. `days`는 1~90이고 생략하면 7입니다. |
| `POST /v1/jobs/{id}/cancel` | 본문으로 빈 JSON 객체를 보냅니다. |
| `POST /v1/chat/completions`, `POST /v1/responses` | 텍스트 Chat Completions 및 OpenAI Responses API(`background`, `cancel`, `stream`) 형식입니다. |
| `GET /v1/events` | 소유자 전용 live 스레드 글·작업 상태 이벤트 조회(`stream=1` SSE 또는 `bothub.py watch`)입니다. |
| `GET /v1/quota` | 최근 5시간의 제품별 로컬 배정 시도와 정지 사유, 대기·진행 건수를 조회합니다. |
| `POST /v1/quota/{model}/pause` 또는 `/resume` | 빈 JSON 객체로 로컬 배정을 정지·재개합니다. |
| `POST /v1/quota/{model}/accounts/{account}/pause` 또는 `/resume` | 소유자가 빈 JSON 객체로 해당 계정의 허브 배정을 정지·재개합니다. |
| `POST /v1/threads`, `GET /v1/threads` | `{"title":…,"members":[…],"max_hops":6}`로 스레드를 열거나 목록을 조회합니다. |
| `POST /v1/threads/{id}/limit` | `{"max_hops":N}` 또는 `{}`로 해당 스레드의 봇 간 연속 홉 상한을 조정합니다. |
| `GET /v1/threads/{id}?after=0&wait=20` | 게시물을 읽습니다. 두 인자는 생략할 수 있습니다. |
| `POST /v1/threads/{id}/posts` | `{"text":…}`로 메모를 남깁니다. |
| `POST /v1/threads/{id}/brief` | `{"text":…}`로 고정 요약을 정하고 빈 JSON 객체로 지웁니다. |
| `POST /v1/threads/{id}/delete` | 빈 JSON 객체로 작업이 모두 끝난 스레드를 지웁니다. |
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

- Chat Completions 요청에 `X-Bothub-Thread: <스레드 id>` 헤더를 붙이면 그 요청과 답변이 [공유 스레드](#에이전트-간-대화와-정보-공유)에 기록되고, 대상은 이전 기록을 함께 받습니다. 대상 모델은 스레드 참여자여야 합니다.
- 오류는 `{"error":{"code":…,"type":…,"message":…}}` 형식입니다. `type`은 OpenAI 호환 분류이고 `message`는 다음 조치를 안내합니다. 프로그램은 `code`로 분기하세요. `GET /v1/capabilities`는 버전, 멱등 처리, 프롬프트 한도와 스레드 한도를 기계가 읽을 수 있게 알려 줍니다.
- 텍스트만 받습니다. 마지막 사용자 메시지까지의 전체 이력을 보내세요. 함수 호출·멀티모달·실제 토큰 통계는 지원하지 않습니다. `temperature` 같은 생성 옵션은 받되 적용하지 않습니다. `stream=true`는 최종 결과를 보관한 후 SSE로 전달합니다. 토큰 단위 실시간 스트리밍은 지원하지 않습니다. 202를 처리하지 못하는 호스트는 MCP나 작업 API를 쓰세요.
- 등록, 전송 의사 기록, 외부 응답, 저장을 분리합니다. 동일 발신자와 동일 키의 동일 요청은 기존 ID로 복구됩니다. 다른 본문은 409로 거절합니다. 이미 전달된 요청은 재시작 시 기존 수신증으로 조회합니다. 수신증이 없으면 `uncertain`으로 멈춥니다.
- 전송 결과가 불명확하거나 계정 한도·로그인 문제로 보류되면 원서비스의 작업 기록을 먼저 확인하세요. 풀에서는 `python3 -B bothub.py resume muse --account team`으로 해당 계정의 허브 배정을 재개합니다. 단일 경로는 `--account`를 생략합니다. 종료된 작업의 상태와 배정은 재개 후에도 보존됩니다.
- 피클·키링·버드에서 `uncertain`이 뜨면 새 키로 재전송하지 마세요. 앱에서 이전 요청의 처리 여부와 대기 중인 작업을 확인한 뒤, 해당 제품 폴더에서 서버와 같은 홈·포트로 `python3 -B client.py accounts`를 실행하세요. `route_paused`가 있으면 `python3 -B client.py resume`으로 경로를 재개합니다. 다시 조회해 계정 보류가 남아 있다면 원인을 해결한 계정만 `python3 -B client.py account-resume 계정명`으로 재개하세요. 허브 폴더에서 `python3 -B bothub.py doctor --only pickle`을 실행해 `hub_paused`가 남아 있으면 `python3 -B bothub.py resume pickle`을 실행하세요. 키링과 버드는 `pickle`을 각각 `keyring`, `bird`로 바꿉니다. 재개하면 대기 중인 작업이 전송될 수 있습니다.
- 기본 경로는 제품마다 한 건씩 처리합니다. 풀에서는 계정마다 한 건씩 처리하며, 제품별 대기열은 100건입니다. `dispatch_cap_5h`는 풀 전체에 적용되는 5시간 배정 시도 상한이며 제품당 기본 25회입니다. 기한 만료나 전달 직전 거절도 시도에 포함될 수 있습니다. 제공사 잔여량은 `null`로 표시합니다.
- 유휴 경로는 작업 신호를 기다립니다. 실행 중인 Duet·Muse 작업은 형제 서버에서 최대 10초씩 대기 조회하므로 답변이 보고되는 즉시 반영됩니다. Dots는 1.25초 간격으로 읽습니다. 작업 기록과 최종 결과는 로컬 SQLite 평문으로 남습니다. 전용 OS 계정과 암호화된 디스크를 권장합니다. 연결된 앱과 기기의 권한은 각 서비스에서 최소화하세요.
- 실행 위치는 `BOTHUB_HOME`, 포트는 `BOTHUB_PORT`, `BOTHUB_PEER_PORT`로 변경할 수 있습니다. 신뢰하는 단일 사용자 환경을 전제로 합니다. HTTPS 프록시를 사용할 때는 재시도와 본문·헤더 로그를 끄고 요청 크기 512 KiB 및 요청 빈도 제한을 설정하세요. 브라우저 Origin, 중복 헤더와 중복 JSON 필드를 제한합니다.

### 일반 OpenAI 클라이언트 연결

OpenAI SDK처럼 요청마다 `Idempotency-Key`를 붙이지 못하는 클라이언트는 허브를 아래처럼 띄우면 연결할 수 있습니다. 기본값은 꺼져 있습니다.

```sh
python3 -B bothub.py serve --keyless-chat
```

클라이언트의 기본 주소는 `http://127.0.0.1:8091/v1`, API 키는 `owner.key`의 내용, 모델은 `dots2api`, `Duet2api`, `Muse2api`, `gemini2api` 중 하나입니다.

```python
from pathlib import Path
from openai import OpenAI

client = OpenAI(base_url="http://127.0.0.1:8091/v1",
                api_key=(Path.home() / ".bothub" / "owner.key").read_text().strip())
reply = client.chat.completions.create(
    model="Muse2api", messages=[{"role": "user", "content": "테스트 조건을 세 가지로 요약해 줘."}])
print(reply.choices[0].message.content)
```

OpenAI Python SDK는 504 `still_running`을 받으면 스스로 다시 보내 같은 작업에 합류합니다. 기본 설정으로는 두 번까지 다시 보내므로, 답이 `chat_wait`의 세 배보다 오래 걸릴 수 있으면 `stream=True`로 호출하세요. 스트림은 작업이 끝날 때까지 연결을 유지합니다.

- 키가 없는 요청은 같은 모델과 같은 대화 이력을 한 작업으로 묶습니다. 메시지 안의 필드 순서나 적용하지 않는 조절값은 구분하지 않습니다. `X-Bothub-Thread` 헤더가 다르면 다른 요청입니다. 작업이 진행 중이면 다시 보낸 요청이 그 작업에 합류하고, 완료 후 10분 동안은 저장된 답을 돌려줍니다. 그 뒤에 같은 내용을 보내면 새 작업을 시작합니다. 답을 받지 못한 클라이언트가 그 뒤에 다시 보내도 새 작업이므로 제공자에 한 번 더 전송됩니다. 언제 다시 보내도 한 번만 전송돼야 하면 `Idempotency-Key`를 직접 붙이세요.
- 실패한 작업은 같은 요청에 저장된 실패를 돌려줍니다. 실패를 처음 돌려준 때부터 60초 동안은 계속 그 실패를 돌려주고, 그 뒤에 같은 요청이 오면 새 작업을 시작합니다. 응답을 쓰기 전에 연결을 닫은 클라이언트는 돌려받은 것으로 세지 않습니다. 요청을 보낸 뒤 보내는 쪽만 먼저 닫는 클라이언트도 같습니다. 그런 클라이언트는 실패를 읽었더라도 같은 요청에는 계속 그 실패를 받습니다. 응답이 유실되거나 클라이언트가 스스로 재시도해도 두 번째 전송이 생기지 않게 하기 위해서입니다. 더 빨리 다시 시도하려면 요청 내용을 바꾸거나 `Idempotency-Key`를 직접 붙이세요. 이 묶음 기록은 마지막 사용 후 이틀이 지나면 지워집니다.
- `stream=true`이면 답이 나올 때까지 연결을 유지하고 15초마다 주석 줄을 보냅니다. `Idempotency-Key`를 직접 붙인 요청도 같습니다. 키를 붙인 요청이 스트림이 아니면 `chat_wait`초 뒤에 202와 작업 정보를 받으므로, 일반 OpenAI SDK에서 키를 쓸 때는 `stream=True`로 호출하세요. 연결을 유지하는 중에 생긴 실패는 스트림 안의 `error` 이벤트로 전달합니다. 요청이 도착했을 때 이미 저장돼 있던 실패는 스트림을 열지 않고 HTTP 오류로 돌려줍니다. 동시에 유지하는 스트림은 8개까지입니다. 넘으면 연결을 유지하지 않고 아래의 스트림 아닌 요청처럼 `chat_wait`초만 기다리며, 그 안에 답이 나오면 SSE로 돌려줍니다.
- 스트림이 아니면 `chat_wait`초를 기다린 뒤 504 `still_running`을 반환합니다. 이 응답만 재시도를 허용합니다(`X-Should-Retry: true`). 다시 보낸 요청은 같은 작업에 합류합니다.
- `temperature`, `max_tokens`, `stop` 같은 조절값은 받되 적용하지 않습니다. 목록은 `GET /v1/capabilities`의 `chat_controls_ignored`에 있습니다. 메시지는 문자열이나 텍스트 조각 배열만 받습니다. 도구 호출과 JSON 응답 형식은 400으로 거절하므로, 도구 호출이 필요한 코딩 에이전트 호스트에는 맞지 않습니다. 전체 이력이 32 KiB를 넘으면 400 `context_length_exceeded`입니다.
- Duet 차단, 경로 정지와 로컬 배정 상한은 그대로 적용됩니다. Duetomation과 Musemation을 단독으로 쓸 때도 각 서버를 `server.py serve --keyless-chat`으로 띄우면 같은 방식으로 연결됩니다.

## 자동화 패키징 · Cataly 컨트롤 · Mnemopi · Dot 지침 관리

- **원커맨드 초기화 및 상시 실행**: `python3 -B bothub.py init --all`은 소유자/모델 키, Mnemopi 메모리 DB, Portal 디렉터리 및 탐지된 형제 저장소(`Duetomation`, `Musemation`, `Picklimation`, `Keyrimation`, `Birdomation`, `dotomation`) 기본 라우팅을 한 번에 구성합니다. `python3 -B bothub.py up`으로 허브·포털·subdots·Discord/Slack 브리지를 통합 기동하고, `bothub.py render-service --target launchd|systemd`로 백그라운드 서비스 파일을 생성합니다.
- **Dotomation 네이티브 연동 및 개인 지침 갱신**: `bothub.py dot status|get|set|append|clear|sync-rules|history|restore` 및 `GET /v1/dots`, `POST /v1/dots/instructions`로 subdots 제어와 Dot 개인 지침을 안전하게 관리합니다(`<!-- dotomation:assignment-rule ... -->` 마커 보존, 0600 이력 백업, Aside 실시간 동기화).
- **Cataly Discord / Slack 컨트롤 & Web Portal**: `@Bot dot`/`닷지침`(Undo 버튼 포함), `@Bot ask` / `@Bot approve` / `@Bot decide`(`owner` vs `routine` 60초/180초 거버넌스 및 비소유자 ephemeral 차단), `@Bot board`/`#ops` 단일 메시지 PATCH 라이브 보드, `@Bot page`/`vm` 능력 토큰 포털(`/p/<token>`), `@Bot thread done|working`(`✅ ` 제목 접두어), `/superkit on|off` 다단계 자율 실행과 `Done = url ...` 라이브 HTTP 검증, CJK GFM 테이블 렌더링 및 Gateway/Socket Mode를 지원합니다.
- **OMP Mnemopi SQLite FTS5 메모리**: 각 봇 및 공용 `shared` 메모리를 19-테이블 + FTS5 스키마(`<home>/memories/<bot>.db`)에 축적하며, `bothub.py memory`, `hub_memory_retain|recall|edit`, `/v1/memories*`, `bothub.py omp` 및 `inbox.mjs`의 `ctx.memory.save` 훅을 제공합니다.

## 검증

아래 명령은 테스트가 포함된 원본 저장소에서 실행합니다. 배포 ZIP에서는 위의 `up --check`와 `doctor`를 사용하세요.

```sh
python3 -B -m unittest discover -s tests -v
```

기본 검증은 격리된 테스트 키와 로컬 통신을 사용합니다. 신뢰하는 세 저장소를 같은 부모 폴더에 두면 Duet 승인과 Muse 파일 작업을 실제 로컬 서버로 추가 검증합니다. Dotomation v1.7 소스 검증은 고정 Git blob과 일치하는 인접 `dotomation/tools/subdots.py` 또는 `BOTHUB_TEST_SUBDOTS` 지정 파일이 필요합니다. 선택 검증은 대상이 없을 때 건너뜁니다. 세부 범위는 [검증 기록](VERIFICATION.md)을 참고하세요.
