# Android Core HTTP 연동 (CoreServerApi 구현)

Core가 SenseLoop 서버와 실제로 통신하는 방법이다. `CoreServerApi` 인터페이스의 HTTP 구현과, 사용자 등록·토큰·서버 주소 설정을 설명한다.

## 구성

| 클래스 | 위치 | 하는 일 |
|---|---|---|
| `HttpCoreServerApi` | `:core` `integration.http` | 서버 호출 7개를 HTTP로 보낸다. JDK `HttpURLConnection`만 쓴다 |
| `AccountTokenProvider` | `:core` `integration.http` | 첫 호출 때 `POST /api/v1/users`로 등록하고 토큰을 저장한다 |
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

## 앱에 연결하기

`MainActivity.onCreate` 끝에 한 줄을 추가한다. `MainActivity`는 UI 담당 파일이라 이 변경에는 넣지 않았다.

```java
CoreIntegration.install(this, CoreServerFactory.create(this), null);
```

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

3. 앱을 빌드해 실행한다. 서버 주소 기본값은 `http://127.0.0.1:8000`이다. 다른 주소는 `-PsenseloopServerUrl=...`로 준다.
4. 시연 센서는 `sensor 07`이다(MANUAL_ONLY, 패킷 OPENSRC).

평문 HTTP는 `127.0.0.1`과 `localhost`에만 허용한다(`network_security_config.xml`). 다른 주소를 쓰려면 그 파일에 추가한다.

## 문제가 생기면

| 증상 | 원인 | 조치 |
|---|---|---|
| 모든 호출이 실패하고 토큰이 없음 | Backend에 `SENSELOOP_TOKEN_KEY`가 없음(503) | 위 1번처럼 환경변수를 주고 서버를 다시 켠다 |
| 401 `AUTH_REQUIRED`가 계속 옴 | Backend DB(`senseloop_dev.sqlite3`)를 지웠는데 앱에는 예전 토큰이 남음 | 앱 데이터를 지운다. 코드로는 `AccountTokenProvider.reset()` |
| 연결 실패 | `adb reverse`를 안 했거나 Backend가 꺼져 있음 | `adb reverse --list`로 확인하고 `/health`를 본다 |
| 세션을 시작하면 GPS 입력이 안 켜짐 | 시작 응답 `settings`에 `minBleAnimationIntervalMs`가 없음 | Backend가 이 키를 넣어야 한다(PR #9 리뷰 P1-1) |
| GPS 인증 뒤 현장 입력이 꺼짐 | GPS 인증 응답에 `activeAt`이 없거나 `serverNow`보다 늦음 | Backend 응답을 확인한다. Core는 ACTIVE 기준점을 `activeAt`으로 정하므로 이 값이 없으면 엔진을 내린다 |
| 관측이 모두 `OBSERVATION_TIME_INVALID`로 거절됨 | 관측의 `phaseAnchorAt`이 서버의 `startedAt`·`activeAt`과 ms까지 같지 않음 | Core는 두 값을 기준점으로 쓴다(`PhaseClock.anchoredAt`). 이 증상이 나오면 서버 응답의 두 값과 관측 JSON을 대조한다 |

등록이 실패한 이유는 `AccountTokenProvider.lastFailure()`로 볼 수 있다.

## 알려진 한계

- 서버 호출이 동기이고, 현재 구조에서는 BLE 입력과 같은 스레드(`senseloop-core`)에서 실행된다. 서버가 느리거나 끊기면 그 시간(최대 연결 3초·응답 10초)만큼 BLE 광고 처리가 밀린다. 이 영향은 현장에서 확인해야 하고, 문제가 되면 서버 호출을 별도 스레드로 옮긴다.
- 토큰은 SharedPreferences에 평문으로 저장한다(파일 `senseloop_auth`). 시연용 수준이다.
- 연구실 서버(Research 업로드), `/terminations`, Room 저장소는 이 구현의 범위가 아니다.
