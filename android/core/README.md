# SenseLoop Android Core (`:core` 모듈)

01 Android Core / BLE·GPS 담당 코드다. Android 클래스를 쓰지 않는 순수 Java 모듈이다. 그래서 실기기 없이 JVM에서 단위 테스트를 돌릴 수 있다.

```
./gradlew :core:test      # android/ 폴더에서 실행. 테스트 252개
```

기준 문서: 핵심기능3 세부 요구사항 명세서 최종제출본(F3, 2026-11-24), 통합 요구사항 명세서 v1.8, Backend API 명세서 v1.3, 센서 공용 API v4.

## 패키지

| 패키지 | 하는 일 | 근거 |
|---|---|---|
| `com.senseloop.core.ble` | 광고 전체 AD 바이트 해석, 대상 식별(Local Name 정확 일치 + UUID 0x181A, MAC 미사용), 일반 8바이트·opensrc 13바이트 파싱, 항목 유효성(온도·CO₂ 범위, timestamp 부호·미래 +30초) | F3 FR-33~48 |
| `com.senseloop.core.ble.api` | 관측 A의 BLE 필드를 API 형식으로 변환 | API v1.3 §5 |
| `com.senseloop.core.session` | GPS 일반·엄격 판정, 단계 기준점(`PhaseClock`), 두 누적시간(`PhaseTimeline`), HP(곡괭이 DPS)·타격 연출·완료 조건(`MiningSession`) | F3 FR-15~31·51~59·96 |
| `com.senseloop.core.session.api` | 관측 A 한 건과 완료 근거 본문 DTO, JSON 직렬화 | API v1.3 §5·§6 |
| `com.senseloop.core.session.store` | 완료 근거 2단계 영속 저장과 동결(`CompletionFreezer`). 같은 세션은 항상 같은 JSON 바이트를 제출한다 | F3 FR-63·64, API §6 |
| `com.senseloop.core.session.queue` | 관측 A 영속 큐: 첫 적격 관측 즉시, 후속 10초 배치, 원 eventId 재시도, 7일 | F3 FR-92~95, API §5 |
| `com.senseloop.core.integration` | 서버 응답과 기기 입력을 위 클래스에 순서대로 넣는 흐름 관리(아래 절) | API §3·§4·§6, F3 FR-63~68 |

## `integration` 패키지 (2026-11-30 추가)

| 클래스 | 하는 일 |
|---|---|
| `api.CoreServerApi` | Core가 쓰는 서버 호출 7개(`/me/game`, 시작, GPS 인증, 관측 A, 완료 제출, 원세션 조회, 취소)의 경계. HTTP 구현(Retrofit)은 이 인터페이스 뒤에 따로 만든다 |
| `api.*Dto`, `api.*Request` | 요청·응답 DTO. public 필드 이름이 JSON 키와 같아서 Gson으로 바로 읽고 쓸 수 있다 |
| `PendingStartRegistry` | 결과를 모르는 시작 요청을 **보내기 전에** 저장한다. 응답이 유실되면 UI가 새 UUID를 줘도 원 requestId·같은 본문으로 다시 보낸다(§4 원세션 복구, TC-07) |
| `OriginalSessionRegistry` | 최종 결과를 화면에 반영하기 전까지 원 sessionId를 남긴다. 재실행 때 `activeSessionId=null`이어도 로컬 ID를 조회한다(§3·§4, BT-02) |
| `SessionStageMapper` | SessionView → UI 단계(`UiSessionPolicy.Stage`와 같은 이름)와 저장 경계 3값(UNKNOWN이면 취소 불가) |
| `FieldSessionEngine` | 세션 하나의 현장 진행: GPS_PENDING 기준점 → GPS 인증 요청 후보 → ACTIVE 기준점 → 광고마다 타격·관측 큐 → 조건 성립 뒤 늦은 BLE 콜백을 1초 기다려 동결(300초 한도 근처는 바로), 그 뒤 입력 차단 |
| `CoreSessionController` | UI의 Core 이벤트 처리와 0.5초 주기 작업(화면 값, GPS 자동 인증, 완료 제출, 503 뒤 원세션 조회·같은 본문 재전송, 관측 큐 전송, 재실행 복원) |
| `ServerTimeTracker` | 응답마다 받은 serverNow로 지금 서버 시각을 추정한다. 관측 큐의 7일 판정에 쓴다 |

Android 쪽 연결 코드는 `app/src/main/java/kr/ac/cbnu/senseloop/corebridge/`에 있다. 설명은 `docs/ANDROID_CORE_INTEGRATION.md`를 본다.

## 테스트

| 묶음 | 개수 |
|---|---|
| 3단계 패킷 파서(`ble`) | 78 |
| 4단계 GPS·누적시간 | 48 |
| 5단계 HP·타격·완료 조건 | 32 |
| 6단계 ① 완료 근거 동결 | 22 |
| 6단계 ② 관측 A 큐 | 33 |
| 연동(`integration`) | 39 |

기대값은 F3 TC와 API v1.3 예시(관측 A `ev-1`, 완료 `s1`·`s2`)다. 새 테스트가 실제로 오류를 잡는지 보려고 코드를 일부러 틀리게 바꿔 보는 확인도 했다.
