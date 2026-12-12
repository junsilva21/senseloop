# SenseLoop Android Core 연동 (01 Android Core / BLE·GPS)

**기준:** 2026-11-24 핵심기능3 세부 명세 최종제출본(F3), 통합 요구사항 v1.8, Backend API v1.3, 센서 공용 API v4, `docs/ANDROID_UI_INTEGRATION.md`(UI 연동 계약). 처음 커밋에서는 기존 UI 코드를 고치지 않았다. PR #2 리뷰 반영 때 UI 연동에 필요한 값 두 개를 더했다(아래 "PR #2 리뷰 반영").

## 1. 이 브랜치에서 바뀐 것

| 위치 | 내용 |
|---|---|
| `android/core/` | 새 모듈 `:core`. 순수 Java라서 `./gradlew :core:test`로 실기기 없이 시험한다(테스트 252개). 설명은 `android/core/README.md` |
| `android/settings.gradle` | `include ':app', ':core'` |
| `android/app/build.gradle` | `implementation project(':core')`, `play-services-location:21.3.0`(FusedLocationProviderClient) |
| `android/app/src/main/AndroidManifest.xml` | BLE·위치·INTERNET 권한(아래 3절) |
| `android/app/src/main/java/kr/ac/cbnu/senseloop/corebridge/` | Android 연결 코드 8개(아래 2절) |

앱 동작은 바뀌지 않는다. `CoreIntegration.install()`을 아직 아무 곳에서도 부르지 않기 때문이다. 그래서 지금 앱은 기존 MOCK UI 그대로 실행된다.

## 2. Android 연결 코드 (`corebridge`)

| 클래스 | 하는 일 |
|---|---|
| `CoreIntegration` | 진입점. `CoreIntegration.install(this, coreServerApi, backendAdapter)` 한 줄로 `MainActivity`에 연결한다 |
| `CoreUiAdapter` | `UiIntegrationContract` 구현. Core 이벤트 6개는 Core가 처리하고, 나머지는 Backend 어댑터로 넘긴다 |
| `BleScannerManager` | 세션 대상 `bleName`으로 스캔하고 `ScanRecord.getBytes()`를 Core에 넘긴다. MAC은 기록만 한다 |
| `FusedLocationSource` | FusedLocationProviderClient로 1초마다 위치 표본을 받는다. 표본 시각은 `Location.getElapsedRealtimeNanos()` |
| `DeviceStateMonitor` | 전경·Bluetooth·권한·위치 서비스·스캔 상태를 모아 Core에 알린다 |
| `CorePermissions` | 실행 중 권한 확인·요청 |
| `PrefsKeyValueStore` | 시작 requestId와 미확인 원세션 ID를 SharedPreferences에 `commit()`으로 저장한다 |
| `AndroidClock` | 단조 시계(`elapsedRealtimeNanos`)와 부팅 식별자(`Settings.Global.BOOT_COUNT`) |

### Core가 처리하는 UI 이벤트

| UI 이벤트 | Core 동작 | 근거 |
|---|---|---|
| `START_MISSION` | 권한·Bluetooth·위치 서비스를 먼저 확인한다. 그다음 `POST /attempts`를 보낸다. 응답이 유실되면 다음 클릭에서 UI의 새 UUID 대신 **원 requestId·같은 본문**을 보낸다. 성공하면 sessionId를 바로 저장하고 BLE 스캔·위치 구독을 켠다 | API §4 원세션 복구, F3 TC-07 |
| `REQUEST_GPS_AUTH` | 일반 GPS 조건(50m·30m·30초)을 만족하는 최신 표본이 있으면 `POST /gps`를 보낸다. 0.5초 주기에서도 자동으로 보낸다. 응답을 모르면 같은 요청을 다시 보내고, 422면 다음 표본으로 새 requestId를 쓴다 | F3 FR-10, API §4 |
| `REFRESH_ORIGINAL_SESSION` | `GET /attempts/{id}` 결과를 화면에 적용한다 | API §6 |
| `SUBMIT_ORIGINAL_PROOF` | 이 단말에 정시 근거(FROZEN)가 있을 때만 저장된 JSON을 바이트 그대로 보낸다. 새 근거는 만들지 않는다 | F3 FR-64·66, API §6 |
| `CANCEL_ORIGINAL_SESSION` | `POST /cancel`. 응답을 모르면 같은 requestId로 다시 보낸다. 화면은 서버가 확정한 상태만 보여 준다 | API §6 |
| `RESTORE_SESSIONS` | `GET /me/game` 뒤 로컬 미확인 ID와 `activeSessionId`를 중복 없이 각각 조회한다. 서버가 아직 최초 수신 전이고 로컬 정시 근거가 있으면 같은 JSON을 제출한다. **채굴은 자동으로 다시 시작하지 않는다** | API §3·§4, F3 FR-68 |

ACTIVE 중에는 광고마다 타격 연출(피해 없음)을 판정하고 관측 A를 큐에 넣는다. 완료 조건이 성립하면 그 순간 완료 근거를 단말에 저장·동결한다. 그리고 스캔·위치를 끄고 제출한다. 503이나 응답 유실이면 원세션을 조회하고, 아직 최초 수신 전이면 같은 본문을 5초→30초→2분→5분 간격으로 다시 보낸다.

화면에는 HP, 남은 시간, 일반 GPS 유효 여부, 대상 관측·파싱·측정 유효 여부만 보낸다. 엄격 GPS 수치와 GHOST 조건은 보내지 않는다(API §4, OP-12).

### PR #2 리뷰 반영 (2026-12-01)

| 리뷰 | 바뀐 동작 | 바뀐 곳 |
|---|---|---|
| HP 0 검증 전환 | Core가 HP 0을 확인 중이면(`HP_ZERO_VERIFYING`) 같은 세션의 `SessionPresentation`을 `HP_ZERO_VERIFYING`으로 한 번 보낸다. 그래서 채굴 화면에 머물지 않고 검증 화면이 열린다. 서버가 ACTIVE일 때만 이렇게 바꾸고, 서버가 접수·저장·보상 단계(RECEIVING·COMPLETION_PENDING 등)를 주면 서버 값을 그대로 쓴다. 정지·300초 초과로 활동이 끝나면 덧붙이지 않는다. **조건 성립 뒤는 아래 "채굴 규칙 v2"에서 `EVIDENCE_SUBMITTING`으로 나눴다** | `CoreSessionController.present()`·`tick()` |
| 접수 후 저장 재시도 | `RECEIVING`에서 `receivedAt`만 있고 `storedAt`이 비어 있으면 단말에 동결된 원본 본문을 재시도한다. 앱 재실행 후에도 같은 근거를 사용한다. 저장 또는 최종 결과가 확인되면 재시도를 종료한다. | `CoreSessionController.restore()`·`sendSubmission()` |
| 재실행 복원 ACTIVE | `SessionPresentation.liveFieldSession`을 더했다. 이 단말이 지금 그 세션의 BLE·GPS 입력을 받을 때만 true다. 재실행 복원 조회, 지원하지 않는 규칙 버전, 활동 종료 뒤에는 false다. false인데 서버가 GPS_PENDING·ACTIVE면 `MainActivity`가 GPS·채굴 화면 대신 검증 화면을 "진행 중이던 미션 상태 확인"으로 연다(`UiSessionPolicy.needsLookupScreen`) | `Sink.onSession(…, liveField)`, `UiIntegrationContract`, `UiSessionPolicy`, `MainActivity` |
| 잔액 조회 실패 | `RewardSummary.balanceConfirmed`를 더했다. `GET /me/game` 실패·타임아웃이면 false로 보내고, 보상 화면은 "잔액 미확인"을 표시한다. 서버가 실제로 준 0은 (0, true)다 | `CoreUiAdapter.onReward`, `UiIntegrationContract`, `MainActivity.bindReward` |

`SessionPresentation`·`RewardSummary`의 기존 생성자는 그대로 두었다(기존 생성자는 `liveFieldSession=true`, `balanceConfirmed=true`). 그래서 다른 어댑터 코드는 고치지 않아도 컴파일된다.

### 채굴 규칙 v2 (2026-12-01 확정 계약, 이슈 #3)

근거: Backend API 명세서 v1.3(2026-12-01 수정) §2·§4·§6, 통합 FR-G10~G12·OP-12.

| 항목 | 예전 | 지금 | 바뀐 곳 |
|---|---|---|---|
| 시작 HP | 60 | **75** | `MiningRules` |
| 피해 | 1 HP/초 + BLE 추가 피해 2/4/5 | **곡괭이 DPS만**: Lv.1/2/3 = 10/12/14 HP단위/ms(1 HP = 10,000단위 → 1.0/1.2/1.4 HP/초) | `MiningRules`·`HpState`·`MiningSession.hpAt()` |
| HP 식 | 60 − 기본 − 추가 | `max(0, 10000 × initialHp − miningActiveMs × miningDamageUnitsPerMs)`, `miningActiveMs = min(일반 유효시간, HP 0 경계)` | `MiningSession` |
| HP 0 경계 | — | `(10000 × initialHp) ÷ DPS` 올림: 75000 / 62500 / 53572ms | `MiningRules.hpZeroMiningMs()` |
| BLE 광고 | 추가 피해 | **타격 연출만**(HP > 0, ACTIVE 적격 파싱, 5초 간격). 완료 요청에 넣지 않는다 | `StrikeCue`(예전 `BonusHit` 삭제), `AdResult.strikeCue` |
| GHOST 엄격 미관측 | 75초 | **70초** | `CoreRules.defaults()` |
| coreRuleVersion | `ghost-core-v1` | **`ghost-core-v2`** (서버 신규 시작 버전과 같아야 한다. 다르면 409 `CONFIG_VERSION_MISMATCH`) | `CoreRules.DEFAULT_VERSION` |
| settings 필드 | `baseDamagePerSecond`·`minBonusHitIntervalMs`·`bonusHitDamage` | `miningDamageUnitsPerMs`·`minBleAnimationIntervalMs` | `SettingsDto`, `FieldSessionEngine.start()` |
| 완료 요청 | `bonusHits[]` 있음 | `bonusHits` 없음. `observationManifest.targetEventCount` 추가 | `CompletionSubmissionDto`·`SubmissionJson`·`ObservationManifestDto` |

**같은 밀리초 규칙(API §6).** 첫 대상 관측이 GHOST 후보 시각과 같거나 이르면 GHOST가 아니다. 그 관측이 ACTIVE 적격이면 일반 완료 요건을 심사하고, 비적격뿐이면 새 적격 관측을 기다린다. 첫 관측이 GHOST 후보 시각보다 늦으면 GHOST가 그대로 먼저 성립한다(`MiningSession.candidate()`). 그리고 조건이 이미 성립한 뒤 도착한 광고라도 스캔 시각이 조건 성립 시각과 같거나 이르면, 동결 전에 먼저 반영한 뒤 다시 판정한다(`FieldSessionEngine.onAdvertisement()`). BLE 콜백이 스캔 시각보다 늦게 오는 경우를 위해서다.

**동결 대기(PR #9 리뷰 P1-2).** 조건이 성립해도 바로 동결하지 않는다. 그 이유는 `tick()`·위치·기기 상태 입력이 늦은 BLE 콜백보다 먼저 처리되면, 바로 동결할 경우 같은 밀리초 관측이 버려지기 때문이다. 그래서 엔진은 조건 성립 시각 c에서 `BLE_CALLBACK_SETTLE_MS`(1000ms)가 지난 뒤 동결한다.
- 기다리는 동안 스캔 시각이 c 이하인 광고는 반영하고 다시 판정한다. c보다 늦게 스캔한 광고는 받지 않는다(큐에도 넣지 않는다).
- 위치·기기 상태 입력은 계속 기록한다. 이 입력들은 c 뒤의 일이라 판정 결과(`CONDITION_MET`)를 바꾸지 않는다.
- 대기 상한: 동결 시각은 `300초 − FREEZE_SAFETY_MARGIN_MS`(299,800ms)를 넘지 않는다. c가 그보다 늦으면 기다리지 않는다. 기다리다가 근거 저장이 300초를 넘으면 LATE가 되기 때문이다.
- 한도 직전 tick(PR #9 리뷰, 12/9): ACTIVE 남은 시간이 3초 이하이면 어댑터가 tick을 50ms마다 부른다(`CoreSessionController.nextTickDelayMs`). 그래서 동결은 예정 시각보다 최대 50ms 늦게 시작하고, 나머지 150ms 안에 저장을 마친다. 예전에는 tick이 0.5초마다라서 여유분을 1,000ms로 잡았고, 299초 뒤에 성립한 조건은 같은 밀리초 콜백을 기다리지 않았다.
- 보장 범위: c ≤ 299,800ms이고 콜백이 동결 예정 시각 전에 도착하면 반영한다. c가 299,800ms보다 늦거나 콜백이 그 뒤에 도착하면 반영하지 못한다. 300초 직전에 도착한 콜백은 저장할 시간이 없으므로 이 경계는 없앨 수 없다.
- 200ms는 근거 저장소가 메모리일 때의 Core 추정값이다. 저장소를 Room 등으로 바꾸면 저장 시간을 재서 다시 확인한다.
- `conditionMetOffsetMs`는 c 그대로이고, `evidencePersistedOffsetMs`만 대기한 만큼 늦어진다.
- 화면: 대기 중에는 Core 전용 단계를 덧붙이지 않으므로 직전 화면이 최대 1초 유지된 뒤 `EVIDENCE_SUBMITTING`으로 바뀐다. HP 0과 동시에 조건이 성립하면 실루엣을 건너뛰는 규칙은 그대로다.
- 남은 한계: 콜백이 1초보다 더 늦게 오면 여전히 버려진다. 1000ms는 명세에 없는 Core 내부 값이므로 현장 시험에서 콜백 지연(스캔 시각과 도착 시각의 차이)을 Log로 확인해야 한다.

**HP 0 이후 화면 단계.** 서버가 ACTIVE인 동안 Core가 덧붙이는 단계를 둘로 나눴다.

| Core 상태 | UI 단계 | 화면 |
|---|---|---|
| HP 0, 현장 조건 부족 | `HP_ZERO_VERIFYING` | 공통 실루엣·일반 안내만. 미관측 여부·엄격 GPS·진척도·남은 엄격 시간은 보내지 않는다(OP-12) |
| 조건 성립 + 정시 근거 저장(FROZEN) | `EVIDENCE_SUBMITTING`(새 값) | 실루엣 없이 접수·검증·보상 대기. HP 0과 동시에 조건이 성립하면 `HP_ZERO_VERIFYING`을 거치지 않는다 |
| 조건 성립했지만 근거 저장 실패(LATE 등) | 덧붙이지 않음 | 서버 단계를 따른다(liveField=false면 상태 조회 화면) |

`EVIDENCE_SUBMITTING`은 서버 status가 아니다. 그래서 서버가 이 이름이나 `HP_ZERO_VERIFYING`을 보내면 `SessionStageMapper.stageOf()`가 무시한다. UI 쪽에는 `UiSessionPolicy.Stage`에 같은 이름을 더하고 제목·안내 문구만 넣었다(취소 불가, 화면은 VERIFY). 실루엣·달아나는 연출은 UI 담당 몫이다.

**UI에서 함께 고친 것.** 실제 HP가 75인데 `MainActivity`가 HP를 60으로 잘라 표시했다. 그래서 `MiningPresentation.maxHp`로 최대값을 받아 텍스트·진행 막대·알 이미지 단계에 쓰게 했다. `screen_mining.xml`의 기본값도 75로 바꿨다.

**UI 담당에게 남긴 것.** 상점 문구(`MainActivity` "BLE 추가 피해 … HP")와 `PickaxeSummary.bonusHitDamage`는 API의 `miningDamageUnitsPerMs`(1.0/1.2/1.4 HP/초 표시)로 바꿔야 한다. 공통 실루엣, 피해 없는 타격 연출, 달아나는 연출(실루엣을 보인 세션이 FAILED·CANCELLED·EXPIRED일 때)도 UI 담당 몫이다.

## 3. 권한 (Manifest)

| 권한 | 이유 |
|---|---|
| `BLUETOOTH_SCAN` | Android 12 이상 BLE 스캔. `neverForLocation`은 쓰지 않는다(F3 TC-13 "무조건 neverForLocation 금지") |
| `ACCESS_FINE_LOCATION`, `ACCESS_COARSE_LOCATION` | GPS 판정에 정밀 위치가 필요하다. 근사 위치만 허용하면 권한 부족으로 본다(TC-12). Android 11 이하 스캔에도 필요하다 |
| `BLUETOOTH`, `BLUETOOTH_ADMIN` (`maxSdkVersion=30`) | Android 11 이하 스캔 |
| `INTERNET` | SenseLoop 서버, 연구실 Research 업로드(7단계) |

`BLUETOOTH_CONNECT`와 `BLUETOOTH_ADVERTISE`는 쓰는 API가 없어서 넣지 않았다. 연구실 서버(`http://203.255.81.72:10021`)용 평문 HTTP 허용(`network_security_config`)은 Research 업로드(7단계)를 만들 때 추가한다.

## 4. 남은 작업

**필수**

1. `CoreServerApi`의 HTTP 구현(Retrofit 등). 완료 근거와 관측 A는 Core가 만든 JSON 문자열을 바이트 그대로 보내야 한다. DTO로 다시 직렬화하면 재제출 본문이 달라질 수 있다(API §6).
2. 관측 큐·완료 근거 저장소의 영속 구현(Room/SQLite). 지금 `CoreIntegration`은 메모리 구현을 쓴다. 그래서 앱 프로세스가 끝나면 근거가 사라진다. F3 FR-63·95는 프로세스 종료 뒤에도 남아야 한다고 요구한다.
3. 실기기 확인: Android 16 폰에서 권한 요청, 스캔 필터, FusedLocation 갱신 주기, `ScanRecord.getBytes()` 모양.

**Core 남은 단계**

- 비정상 종료 보고(`POST /terminations`): 지금은 정지 원인을 기록만 하고 서버 판정(SUBMISSION_GRACE → EXPIRED)을 따른다.
- 7단계 Research 큐: 완료 근거의 `researchUploads`는 지금 빈 배열이다.

**UI 담당과 맞출 것(제안, 필수 아님)**

- `showStartError()`에 Core 사전 확인 코드 `PERMISSION_REQUIRED`, `BLUETOOTH_OFF`, `LOCATION_SERVICE_OFF` 문구를 추가하면 좋다. 지금은 기본 문구가 대화상자에 나오고, Core가 Toast로 이유를 따로 보여 준다.
- 미션 화면이 보이는지 알려 주는 연결점이 없다. 그래서 `missionScreenActive`를 지금은 전경 여부와 같은 값으로 보낸다.
- `RewardSummary.displayName`: speciesId ↔ 이름 매핑표가 정해질 때까지 speciesId를 그대로 보낸다.

## 5. 확실하지 않은 것

- `play-services-location` 버전 21.3.0과 `LocationRequest.Builder` 사용법은 이 작업 공간에서 실제 Gradle 빌드로 확인하지 못했다. Android SDK가 없어서 `corebridge` 코드는 시그니처를 옮겨 적은 스텁으로 컴파일만 확인했다. 그래서 Android Studio에서 Sync·빌드를 꼭 확인해야 한다.
- GPS 인증 요청의 `measuredAt`은 "추정 서버 시각 − 표본 나이"로 만든다. 단말 벽시계를 쓰지 않기 위한 Core 결정이며, 서버 검증 방식과 같은지는 연동 때 확인한다.
- `Settings.Global.BOOT_COUNT`를 읽지 못하는 기기에서는 부팅 시각을 분 단위로 내린 값을 부팅 식별자로 쓴다. 사용자가 시계를 바꾸면 이 값이 달라질 수 있다.
