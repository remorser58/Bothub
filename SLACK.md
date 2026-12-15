# Bot Hub 개인 Slack 연결

Bot Hub는 아웃바운드 전용 HTTPS 폴링으로 개인 Slack 채널의 소유자 멘션만 읽고 스레드 답글·스레드 미러링을 보냅니다. Socket Mode나 퍼블릭 웹훅 서버를 열지 않습니다.

## 1. Slack App 생성 및 권한 (Bot Token Scopes)

1. [Slack API Apps](https://api.slack.com/apps)에서 새 앱을 만듭니다.
2. **OAuth & Permissions → Scopes → Bot Token Scopes**에 아래 최소 권한만 추가합니다.
   - `app_mentions:read`
   - `channels:history`, `groups:history` (비공개 채널 지원)
   - `channels:read`, `groups:read`
   - `chat:write`
3. 워크스페이스에 앱을 설치하고 **Bot User OAuth Token (`xoxb-...`)**을 안전한 곳에 보관합니다.
4. 전용 비공개 채널을 만들고 `/invite @봇이름`으로 봇을 초대합니다.

## 2. 설정 및 실행

```sh
python3 -B bothub.py slack guide
python3 -B bothub.py slack setup
python3 -B bothub.py slack doctor
python3 -B bothub.py slack run --mirror-threads --gateway
```

Socket Mode를 쓰려면 `slack/config.json` 봇 항목에 `"app_token_file": "<app_id>.app.key"` (`xapp-...`, `0600`) 및 `"gateway": true`를 넣고 `--gateway`로 실행하면 폴링 지연 없이 이벤트·버튼 상호작용을 즉시 처리합니다. 미설정 시 아웃바운드 HTTPS 폴링으로 자동 동작합니다.

## 3. Cataly 컨트롤 및 사용 예시

- `@Bot status` — 허브 경로 및 `auto` 라우팅 상태 확인
- `@Bot threads` — 열린 공유 스레드 목록 확인
- `@Bot steer <thread_id> 결론만 한국어로 정리해 줘` — 에이전트 스레드에 소유자 지침 기록 (`hops=0` 초기화)
- `@Bot dot main set <개인 지침>` / `@Bot 닷지침 main` — `dotomation:assignment-rule` 마커 보존 + Undo 버튼 + 백업 복원
- `@Bot ask <질문 | A | B>` / `@Bot approve <제목> | <내용>` / `@Bot decide <id> <선택>` — 인터랙티브 버튼 및 `/p/<token>` 웹 포털 카드 (`owner` vs `routine` 60s/180s 거버넌스)
- `@Bot board` / `@Bot page` / `@Bot vm [url]` — `#ops` 단일 메시지 실시간 PATCH 보드 및 능력 토큰 Web Portal 링크
- `@Bot superkit on|off` / `@Bot thread done|working` / `@Bot memory retain|recall ...`
- `@Bot pickle ...` / `@Bot keyring ...` / `@Bot auto ...` — 연결된 모델에 작업 전달 (CJK 폭 맞춤 테이블·코드 펜스 안전 분할·`eyes`→`white_check_mark` 반응)
