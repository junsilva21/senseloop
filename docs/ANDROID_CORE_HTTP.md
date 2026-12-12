# Android Core HTTP 연동 (CoreServerApi 구현)

Core가 SenseLoop 서버와 실제로 통신하는 방법이다. `CoreServerApi` 인터페이스의 HTTP 구현과, 사용자 등록·토큰·서버 주소 설정을 설명한다.

## 구성

| 클래스 | 위치 | 하는 일 |
|---|---|---|
| `HttpCoreServerApi` | `:core` `integration.http` | 미션 목록, 게임 상태, 현장 세션 요청에 JDK `HttpURLConnection`을 쓴다 |
| `AccountTokenProvider` | `:core` `integration.http` | 첫 호출 때 `POST /api/v1/users`로 등록하고 토큰을 저장한다. 토큰·사용자 ID·등록 요청 ID는 서버 주소별로 따로 저장한다 |
| `ApiJson`, `JsonReader` | `:core` `integration.http` | 요청 JSON 만들기, 응답 JSON 읽기. 외부 JSON 라이브러리를 쓰지 않는다 |
| `CoreServerFactory` | `:app` `corebridge` | 위 클래스와 서버 주소를 묶어 `CoreServerApi`를 만든다 |

Retrofit을 쓰지 않은 이유: Core는 외부 라이브러리 없이 JVM에서 시험하는 규칙이다. 이 구현도 같은 방식으로 시험한다.

## 결과 처리 규칙

모든 호출은 예외 없이 `ApiResult`를 돌려준다.

| 상황 | 결과 | Core의 처리 |
|---|---|---|
| 2xx이고 본문을 읽음 | `SUCCESS` | 정상 진행 |
| 2xx가 아님 | `HTTP_ERROR` (`error.code`, `error.details.sessionId` 포함) | 409·422는 서버가 확정한 답이다. 5xx·408·429는 `isOutcomeUnknown()`이 true다 |
| 연결 실패, 시간 초과, 응답 중간 끊김 | `TRANSPORT_FAILURE` | 서버가 처리했는지 모른다. 같은 requestId·같은 본문으로 다시 보낸다 |
| 2xx인데 본문을 읽을 수 없음 | `TRANSPORT_FAILURE` | 위와 같다. 서버가 멱등으로 같은 결과를 돌려준다 |
| 토큰을 얻지 못함 | `TRANSPORT_FAILURE` (요청을 보내지 않음) | 다음 호출 때 등록을 다시 시도한다 |

관측 A와 완료 근거는 Core가 만든 JSON 문자열을 UTF-8 바이트 그대로 보낸다. 리다이렉트는 따라가지 않는다. 시간 제한은 연결 3초, 응답 10초다(`HttpCoreServerApi`의 상수).

### 처리 중 단계의 자동 조회

서버가 `RECEIVING`·`COMPLETION_PENDING`(관측 대조 포함)·`REWARD_PENDING`이라고 답하면, 서버가 근거를 처리하는 중이고 단말이 할 일은 없다. 그래서 Core가 tick에서 원세션(`GET /attempts/{id}`)을 다시 조회해 다음 단계를 가져온다. 사용자가 "결과 확인"을 누르지 않아도 보상 확정이나 실패가 화면에 반영된다.

- 간격: 2·3·5·10·30·60초, 그 뒤로는 60초(`CoreSessionController.PENDING_REFRESH_DELAYS_MS`). 단계가 바뀌면(예: `COMPLETION_PENDING` → `REWARD_PENDING`) 2초부터 다시 센다. 관측 대조는 최대 1시간 걸릴 수 있어 간격을 60초에서 멈췄다.
- 최종 상태(`COMPLETED`·`FAILED`·`CANCELLED`·`EXPIRED`)나 처리 중이 아닌 단계를 받으면 조회를 멈춘다.
- 조회가 실패하면 같은 간격으로 다시 묻는다.
- 완료 근거 제출의 결과를 아직 모르면(503 등) 조회하지 않는다. 그때는 제출 재시도가 서버 상태를 가져온다.
- 화면의 "결과 확인" 버튼은 그대로 둔다. 바로 확인하고 싶을 때 쓴다.

## 앱에 연결하기

빌드에서 `-PsenseloopServerUrl=...`로 주소를 지정하면 `MainActivity`가 `CoreIntegration.install(this)`를 호출한다. Core와 `BackendUiAdapter`가 같은 HTTP 클라이언트와 계정 토큰을 사용한다. 주소를 생략한 빌드는 UI 미리보기로 열린다.

| 처리하는 곳 | UI 요청 | 서버 API |
|---|---|---|
| Core(`CoreUiAdapter`) | `START_MISSION`, `REQUEST_GPS_AUTH`, `REFRESH_ORIGINAL_SESSION`, `SUBMIT_ORIGINAL_PROOF`, `CANCEL_ORIGINAL_SESSION`, `RESTORE_SESSIONS` | 시작·GPS 인증·조회·완료 제출·취소, 복원 때 `GET /me/game` |
| Core(자동, UI 요청 없음) | — | 활동이 완료 조건 전에 멈추면 `POST /attempts/{id}/terminations` (아래 "비정상 종료 보고") |
| Backend 어댑터 | `LOAD_GAME` | `GET /api/v1/me/game` |
| Backend 어댑터 | `LOAD_RECOMMENDED`, `LOAD_MANUAL` | `GET /api/v1/missions?view=recommended`, `?view=manual` |

도감, 보관함, 상점은 서버 연동 대기 상태를 표시한다. 해당 기능의 API 계약은 `docs/ANDROID_UI_INTEGRATION.md` 1절을 참고한다.

## 비정상 종료 보고 (`/terminations`)

무엇인지: ACTIVE에서 완료 조건이 성립하기 전에 활동이 멈추면, Core가 그 사실을 서버에 알리는 요청이다.
왜 필요한지: 알리지 않으면 서버는 ACTIVE 300초와 제출 유예 600초가 지나야 세션을 `EXPIRED`로 닫는다. 그동안 점유가 풀리지 않고, 화면에는 실패 원인이 나오지 않는다.

어떻게 동작하는지:

1. `FieldSessionEngine`이 정지(STOPPED)를 판정하면 `terminationJson()`이 본문을 만든다. 사유는 `StopReason` 이름 그대로다(`OUT_OF_RANGE`, `PERMISSION_REVOKED`, `BLUETOOTH_OFF`, `SCAN_INTERRUPTED`, `FOREGROUND_EXIT`).
2. 종료 시각은 관측 A와 같은 기준으로 적는다. `occurredAt = phaseAnchorAt + offsetMs`이고, `deviceEvent`도 같은 오프셋의 기기 상태다. 서버는 이 값과 사유별 기기 신호(예: `BLUETOOTH_OFF`면 `bluetoothEnabled=false`)를 대조한다.
3. `gpsFix`는 정지 시각에 적용돼 있던 표본이다. 원 표본 시각(`sampledAt`)이 없으면 `null`로 보낸다.
4. `CoreSessionController`가 보낸다.
   - 200이면 응답(`FAILED`, `reasonCode`)을 그대로 화면에 적용한다.
   - 결과를 모르면(통신 실패·5xx) 같은 requestId·같은 본문으로 5초·30초·2분·5분 간격으로 다시 보내고, 그사이 서버 상태를 조회해 보여 준다.
   - 409(`SESSION_CLOSED`)·422(`TERMINATION_EVIDENCE_INVALID`)면 다시 보내지 않는다. 서버 상태를 조회하고, 세션은 서버 기한이 닫는다.

보내지 않는 경우와 이유:

| 경우 | 이유 |
|---|---|
| GPS 대기(GPS_PENDING) 중 기기 상태 변화 | Core는 이 단계에서 정지를 판단하지 않는다(센서로 걸어가는 중). 180초 기한은 서버가 관리한다 |
| 완료 조건 성립·근거 동결 | 종료가 아니라 기존 근거의 제출·복구로 간다(F3 FR-14 2항) |
| 300초를 넘긴 뒤의 정지, 다른 부팅 | 서버가 기한으로 판정한다 |
| 위치 서비스 꺼짐 | Core는 종료가 아니라 누적 정지로 다룬다 |

로컬 Backend 시험(PR #38 backend, 작업 공간): 실제 `CoreSessionController` + `HttpCoreServerApi`로 sensor 07 시작 → GPS 인증 → 2초 뒤 Bluetooth 꺼짐 → `200 FAILED BLUETOOTH_OFF`.
범위 이탈(`OUT_OF_RANGE`)은 지금 서버에서 422로 거절된다. 서버가 `gpsFix.sampledAt`을 `phaseAnchorAt + sampledOffsetMs`와 1ms 안에서 같아야 한다고 검사하기 때문이다. 그런데 API 명세에서 `sampledAt`은 원 GPS 표본 시각(선택)이고 `sampledOffsetMs`는 Core가 표본을 적용한 오프셋이라, 두 값은 표본 나이와 단말 시계 차이만큼 다르다. 서버에서 이 한 줄을 빼면 같은 요청이 `200 FAILED OUT_OF_RANGE`가 된다(관측 A처럼 `sampledAt <= occurredAt`만 검사).

## PC Backend와 실기기 연동 시험

1. PC에서 Backend를 켠다. **`SENSELOOP_TOKEN_KEY`는 32자 이상이어야 한다.** 없거나 짧으면 사용자 등록이 `503 SERVER_NOT_CONFIGURED`로 실패한다.

   ```powershell
   cd backend
   $env:SENSELOOP_TOKEN_KEY = "0123456789abcdef0123456789abcdef"
   python -m uvicorn main:app --host 127.0.0.1 --port 8000
   ```

2. 폰을 USB로 연결하고 포트를 이어 준다. 폰의 `127.0.0.1:8000`이 PC의 `8000`으로 간다.

   ```powershell
   adb reverse tcp:8000 tcp:8000
   ```

3. `android` 디렉터리에서 로컬 서버 주소를 명시해 앱을 설치한다.

   ```powershell
   .\gradlew.bat :app:installDebug "-PsenseloopServerUrl=http://127.0.0.1:8000"
   ```

   OCI 서버로 테스트할 때는 위 주소 자리에 서버의 HTTPS 주소를 지정한다.
4. 시연 센서는 `sensor 07`이다(MANUAL_ONLY, 패킷 OPENSRC).

평문 HTTP는 `127.0.0.1`과 `localhost`에만 허용한다(`network_security_config.xml`). 다른 주소를 쓰려면 그 파일에 추가한다.

## 문제가 생기면

| 증상 | 원인 | 조치 |
|---|---|---|
| 모든 호출이 실패하고 토큰이 없음 | Backend에 `SENSELOOP_TOKEN_KEY`가 없음(503) | 위 1번처럼 환경변수를 주고 서버를 다시 켠다 |
| 401 `AUTH_REQUIRED`가 계속 옴 | 같은 주소의 Backend DB(`senseloop_dev.sqlite3`)를 지웠는데 앱에는 그 서버의 예전 토큰이 남음. 서버 주소를 바꾼 경우에는 주소별로 따로 등록하므로 이 문제가 없다 | 앱 데이터를 지운다. 코드로는 `AccountTokenProvider.reset()` |
| 연결 실패 | `adb reverse`를 안 했거나 Backend가 꺼져 있음 | `adb reverse --list`로 확인하고 `/health`를 본다 |
| 세션을 시작하면 GPS 입력이 안 켜짐 | 시작 응답 `settings`에 `minBleAnimationIntervalMs`가 없음 | Backend가 이 키를 넣어야 한다(PR #9 리뷰 P1-1) |
| GPS 인증 뒤 현장 입력이 꺼짐 | GPS 인증 응답에 `activeAt`이 없거나 `serverNow`보다 늦음 | Backend 응답을 확인한다. Core는 ACTIVE 기준점을 `activeAt`으로 정하므로 이 값이 없으면 엔진을 내린다 |
| 관측이 모두 `OBSERVATION_TIME_INVALID`로 거절됨 | 관측의 `phaseAnchorAt`이 서버의 `startedAt`·`activeAt`과 ms까지 같지 않음 | Core는 두 값을 기준점으로 쓴다(`PhaseClock.anchoredAt`). 이 증상이 나오면 서버 응답의 두 값과 관측 JSON을 대조한다 |

등록이 실패한 이유는 `AccountTokenProvider.lastFailure()`로 볼 수 있다.

## Research 업로드 (연구실 API2)

주소를 준 빌드에서만 켜진다. 기본은 꺼짐이고, 꺼져 있으면 완료 근거의 `researchUploads`는 `[]`다.

```
# PC Mock 서버로 시험 (실서버로 보내지 않음)
python android/tools/mock_research_server.py
adb reverse tcp:10021 tcp:10021
.\gradlew.bat installDebug -PsenseloopServerUrl=https://161.33.22.54 -PsenseloopResearchUrl=http://127.0.0.1:10021

# sender UUID 확인 (실서버 시험 전에 조장에게 전달)
adb logcat -s SenseLoopResearch
```

- 대상: 현장 세션에서 받은 대상 센서 측정 중 온도·CO₂(eCO₂)·측정 시각이 모두 VALID이고 관측 MAC이 있는 것. opensrc3·4의 온도 0은 무효라 빠진다. 서버 시각 기준점이 없어 시각을 검사하지 못한 측정은 넣지 않는다(같은 측정의 다음 광고 때 다시 판정).
- 중복: 키는 `sensor NN@원 timestamp`. SQLite에 영속 저장해 앱을 다시 켜도 같은 측정을 다시 보내지 않는다. 같은 키에 값이 다르면 충돌로 보고 넣지 않는다.
- 간격: 한 번에 한 건(결과를 받은 뒤 다음 건), 앱 전체 1초, 같은 센서 10초. 오래된 측정부터 보낸다. 요청이 나가지 않은 실패는 간격 계산에 넣지 않는다.
- 결과: 200 + `status=success` + `id` → SUCCEEDED. 400 → FAILED(재전송 없음). 응답 시간 초과·끊김·5xx·200인데 본문 이상 → UNKNOWN(재전송 없음). 연결 거절 등 요청이 나가지 않은 것이 확실하면 5초·30초·2분·5분(이후 5분) 뒤 다시 보낸다.
- 재실행: 보내는 중(SENDING)으로 남은 항목은 UNKNOWN으로 바꾼다. 연구실이 중복을 지우지 않으므로 다시 보내지 않는다.
- 7일: 원측정 시각부터 7일이 지난 대기 항목은 EXPIRED로 바꾸고 보내지 않는다. 판정에 서버 시각이 필요하므로, 재실행 뒤 서버 시각을 얻기 전에는 전송을 보류하고 시각을 얻은 뒤 만료를 먼저 판정한다.
- 요청은 별도 스레드 `senseloop-research`에서 보낸다. 연결 3초·응답 10초 제한. 인증 헤더는 보내지 않는다.
- 전송 방식: `HttpURLConnection`은 JDK와 Android(OkHttp) 모두 전송 계층에서 GET을 다시 보낼 수 있고 끌 방법이 없다. 그래서 `HttpResearchApi`는 소켓에 HTTP/1.1 요청을 직접 한 번만 쓴다. 연결 단계 실패만 NOT_SENT이고, 요청을 쓰기 시작한 뒤의 실패는 UNKNOWN이다(재전송 없음). 소켓을 직접 쓰므로 Android cleartext 정책은 이 요청에 적용되지 않는다.

## 알려진 한계

- 관측 A 전송(`postObservations`)은 별도 스레드(`senseloop-net`)에서 실행한다. 그래서 관측 요청이 느려도 tick·BLE 입력·완료 근거 동결이 밀리지 않는다. 결과는 Core 스레드(`senseloop-core`)가 다음 tick에서 큐에 반영한다. 어댑터를 끌 때 응답을 기다리던 묶음은 결과를 모르는 실패로 돌려 다음 어댑터가 다시 보낸다.
- 나머지 호출(시작·GPS 인증·완료 제출·조회·취소·종료 보고)은 여전히 Core 스레드에서 동기로 실행한다. GPS 인증은 ACTIVE 전에, 완료 제출은 근거를 동결한 뒤에, 조회·취소는 사용자 요청 때 일어나므로 완료 근거 동결 시각에 영향을 주지 않는다. 다만 그동안(최대 연결 3초·응답 10초) BLE 광고 처리는 밀린다.
- 토큰은 SharedPreferences에 평문으로 저장한다(파일 `senseloop_auth`). 시연용 수준이다.
- Research 항목 상태를 SenseLoop 서버에 따로 보고하는 `/research-upload-status`는 아직 구현하지 않았다. 완료 근거의 `researchUploads[]`(동결 순간 스냅샷)만 보낸다.
- 관측 큐와 완료 근거는 SQLite 파일 `senseloop_core.db`에 저장한다(`CoreDatabase`, `SqliteObservationQueueStore`, `SqliteCompletionEvidenceStore`). 앱을 다시 실행하면 보내지 못한 관측을 원 eventId·같은 본문으로 다시 보내고, 동결(FROZEN)한 완료 근거를 서버가 아직 받는 상태면 같은 본문으로 다시 제출한다. 앱을 지우면 파일도 지워진다.
- 저장 메서드는 SQL 문 하나를 실행하고 커밋 뒤에 돌아온다. 완료 근거 동결 여유 200ms는 메모리 저장소 기준으로 정한 값이라, 실기기에서 `saveSealed` 시간을 재 볼 필요가 있다.
- 데이터베이스는 앱 시작(`CoreIntegration.install`) 때 메인 스레드에서 열고 관측 큐를 읽는다. 행이 많아지면 시작이 느려질 수 있다. 끝난 관측 행을 지우는 정리는 아직 없다.
- 종료 보고는 메모리에만 들고 있다. 결과를 모르는 채로 앱이 꺼지면 다시 보내지 않고, 서버 기한이 세션을 닫는다.
