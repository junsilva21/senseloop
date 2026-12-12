# SenseLoop Android UI → Core / Backend 연동 계약 초안

**기준:** 2026-11-24 최종 핵심기능1·2·3 명세, 통합요구사항 v1.8, Backend API v1.3, UI/UX v1.8. 다음은 기존 API를 **다시 설계하는 문서가 아니라**, 4번 담당 소스의 호출 경계 설명입니다.

## 1. UI를 실제 데이터로 전환하는 방식

현재 `MainActivity`는 `setIntegration(null)`일 때 **시연용 가상 데이터만 표시**합니다. Android Core/Backend 담당자가 `UiIntegrationContract`를 구현해 다음 연결을 제공합니다.

| UI에서 발생하는 동작 | `UiIntegrationContract.Event` | 기존 API/담당 |
|---|---|---|
| 첫 실행 및 세션 확인 | `LOAD_GAME`, `RESTORE_SESSIONS` | Backend `GET /api/v1/me/game` + Core 로컬 원세션 ID 중복 제거 조회 |
| 추천 목록 | `LOAD_RECOMMENDED` | Backend `GET /api/v1/missions?view=recommended` |
| 수동 선택 | `LOAD_MANUAL` | Backend `GET /api/v1/missions?view=manual` |
| 미션 시작 | `START_MISSION` | Backend 시작 API; 실제 엔드포인트·requestId·coreRuleVersion은 API v1.3 사용 |
| GPS 인증 | `REQUEST_GPS_AUTH` | 1번 Core의 GPS 샘플·서버 인증; UI는 결과 수신만 |
| 원세션 상태 확인 | `REFRESH_ORIGINAL_SESSION` | Backend `GET /api/v1/attempts/{sessionId}` |
| 기존 근거 제출·복구 | `SUBMIT_ORIGINAL_PROOF` | Core 보존 원본 + `POST /api/v1/attempts/{sessionId}/submissions` |
| 명시 취소 | `CANCEL_ORIGINAL_SESSION` | `POST /api/v1/attempts/{sessionId}/cancel`, 서버 확정 후 결과 표시 |
| 도감·실제 보유 개체 | `LOAD_COLLECTION`, `LOAD_INVENTORY` | `GET /api/v1/me/collection`, `GET /api/v1/me/monsters` |
| 보유 개체 방출 | `RELEASE_INSTANCE` | `POST /api/v1/me/monsters/{instanceId}/release` |
| 재화 및 곡괭이 조회 | `LOAD_WALLET`, `LOAD_PICKAXE` | `GET /api/v1/me/wallet`, `GET /api/v1/me/pickaxe` |
| 재화 정산 | `SETTLE_PRODUCTION` | `POST /api/v1/me/wallet/settlements` |
| 곡괭이 강화 | `UPGRADE_PICKAXE` | `POST /api/v1/me/pickaxe/upgrades` |

`START_MISSION`의 requestId 반복과 중복 요청 복구, 상태 코드 해석, 409 처리, 인증 헤더, 전송 큐는 Core·Backend 책임입니다. UI는 클릭을 비활성화할 뿐 임의로 재시작하거나 요청 본문을 변경하지 않습니다.

도감·보관함·상점은 탐험과 같은 서버 및 계정 토큰을 사용합니다. 방출·정산·강화 어댑터는 요청 전에 기기에 요청 ID를 기록하고, 결과를 확인할 수 없으면 같은 ID와 본문으로 재시도합니다. 강화 요청의 `expectedLevel`은 화면에서 확인한 현재 레벨의 다음 단계입니다. 재화 및 보유 상태는 서버 응답을 다시 조회해 갱신합니다.

## 2. Core/Backend에서 UI로 전달

`MainActivity`의 다음 메서드는 **검증된 응답**을 Android 메인 스레드로 전달하기 위한 연결 지점입니다.

| 메서드 | 입력 데이터 | UI 동작 |
|---|---|---|
| `applyGameSummary` | `GameSummary` | 확정 잔액, 보유/예약 슬롯, 점유 세션 표시 |
| `applyMissionList` | `List<MissionItem>`, manual 플래그 | 서버 정렬 순서 그대로 추천/수동 탭에 표시 |
| `applySessionPresentation` | sessionId, UI stage, storage boundary, hasTimelyProof, reason, liveFieldSession | GPS/채굴/검증/종료 화면 전환 및 허용 버튼 갱신. `liveFieldSession=false`이고 stage가 GPS_PENDING·ACTIVE면 GPS·채굴 화면 대신 상태 조회 화면 |
| `applyCoreMiningDisplay` | 현재·최대 HP, 곡괭이 단계, 위치 상태, 남은 시간 | 알 균열·진행 바·남은 시간 표시. 현장 관측/파싱 정보는 플레이어 화면에 표시하지 않음 |
| `applyWalletSummary` | WalletSummary | 확정 잔액과 미정산 예상 생산 구분 |
| `applyPickaxeSummary` | PickaxeSummary | 실제 강화 단계·비용 표시, MAX_LEVEL 비활성 |
| `applyCollectionSnapshot` | `CollectionSnapshot` | 서버 공개 상태와 확인된 `ArtworkKey`로 12칸 도감 표시 |
| `applyInventorySnapshot` | `InventorySnapshot` | 실제 `instanceId`, 예약 여부, 생산률로 보관함 표시 |
| `applySurfaceState` | Surface, LoadState, message | 로딩·빈 상태·오류를 명시적으로 표시하고 재시도 이벤트 제공 |
| `applyMutationResult` | MutationResult | 방출·정산·강화 요청 잠금 해제; 성공 후 최신 서버 스냅샷 재조회 |
| `applyCommittedReward` | RewardSummary with **sessionId**, balanceConfirmed | 같은 세션의 `COMPLETED`에서만 확정 결과 표시. `balanceConfirmed=false`면 잔액을 0으로 보이지 않고 미확인으로 표시 |
| `showStartError` | API 오류 코드 | 상태별 사용자 안내 및 시작 버튼 복구 |

### 반드시 구분할 서버·Core 상태

- `GPS_PENDING` → 서버에서 유효한 GPS 인증을 승인한 경우에만 `ACTIVE`.
- `HP_ZERO_VERIFYING` → HP 0이고 현장 조건 확인 중, **부화·확정 등급·보상 금지**. 공통 실루엣·일반 안내만 표시(GHOST 조건·진척도 비공개, OP-12).
- `EVIDENCE_SUBMITTING` (Core 전용, 2026-12-01 추가) → 현장 조건이 성립해 완료 근거를 기기에 저장했고 서버 접수를 기다림. 실루엣 없이 접수·검증·보상 대기 표시, 취소 불가.
- `SUBMISSION_GRACE` → 활동 이후 **기존 정시 근거만** 제출·재제출; 신규 채굴·인정시간 금지.
- `RECEIVING` → 독립 `SessionView.status`가 아니라 **processingPhase**. `receivedAt`이 존재해도 `storedAt` 미발생 가능.
- `COMPLETION_PENDING` 및 관측 근거 대조 → 전체 영속 저장 이후, **취소 불가**.
- `REWARD_PENDING` → 검증/보상 처리 대기. 보상 확정처럼 표시하지 않음.
- `COMPLETED` → 서버 원자 커밋 확정. 같은 `sessionId`의 실제 지급 결과를 받아서 공개.
- `FAILED`, `CANCELLED`, `EXPIRED` → 서버 확정 종료 사유만 표시, 부화 없음.

### 저장 경계 전달은 **3값**

`UiIntegrationContract.StorageBoundary`는 `UNKNOWN`, `CONFIRMED_NOT_STORED`, `CONFIRMED_STORED`로 분리합니다. **UNKNOWN에서는 UI 취소 버튼을 켜지 않습니다.** 저장 여부를 `false/true` 2개 값으로 단순화하지 마세요.

### 배경 전환 / 재시작

앱 재실행 시 UI가 무조건 채굴을 자동 재개하면 안 됩니다. Core가 저장한 원 sessionId와 서버 `activeSessionId`를 중복 제거하여 조회하고, 이미 정시 영속 보존된 증거만 복구합니다. 본 초안의 앱 실행에서는 **무조건 미션 목록으로 열리며**, 서버 확인은 Adapter 연결 이후 처리해야 합니다.

## 3. 이미지 식별자 / 비공개 정보

- 서버의 `slot-01`~`slot-09`는 ICE·EARTH·FIRE 순으로 각 등급의 실루엣에 대응합니다. `HIDDEN` 슬롯에는 공통 실루엣을 사용하고 `REVEALED` 슬롯은 응답의 `speciesId`·등급·속성을 바탕으로 일러스트를 선택합니다.
- 미발견 기본 몬스터 9종은 각각의 실루엣, 미발견 GHOST 3칸은 공통 `ghost_unknown` 이미지를 보여줍니다.
- 플레이어에게 시작/채굴/검증 단계의 **실제 추첨 등급·확률·GHOST 인정 조건**을 노출하지 않습니다.
- 완료 응답의 `speciesId`가 백엔드의 `grade-element` 형식이고 응답의 등급·속성과 일치하면 해당 일러스트를 보여줍니다. 아직 매핑할 수 없는 종은 이미지 영역을 숨깁니다.
- `ArtworkKey`는 Adapter가 확정 매핑을 완료한 후에만 전달하며 `speciesId`나 `slotId`를 디자인 키로 대체하지 않습니다.
- 발견 기록은 보유 개체를 방출해 **0마리**가 되어도 유지합니다.

## 4. 팀 합의가 필요한 최소 항목

- Android 프로젝트의 확정 `applicationId`와 최초 프로젝트 소유자.
- Android Core의 UI 상태 전달 방식 (동일 Activity 접근/StateFlow 대신 Java listener 등).

**보안:** Research API 키, 로그인 토큰, 서버 비밀번호를 XML/Java/PR에 작성하지 마세요. 테스트에서 실제 장치·Research 업로드/보상 지급을 수행하지 않습니다.

## 길들이기 및 타격 연출 (2026-12-11)

- `HP_ZERO_VERIFYING`에서만 종과 무관한 공통 실루엣을 반복 표시한다. 검증 시간, 엄격 GPS 조건, GHOST 조건을 화면에 노출하거나 UI 타이머로 완료하지 않는다.
- Core가 바로 `EVIDENCE_SUBMITTING`을 전달하면 길들이기를 생략한다. 다른 제출/처리 상태로 전환되면 반복 연출을 중지한다.
- 해당 세션에서 실루엣을 표시했던 경우에만 `FAILED` / `CANCELLED` / `EXPIRED`에서 도망 연출을 표시한다. GPS 품질 저하와 통신 오류만으로 이 상태를 만들지 않는다.
- 실제 몬스터 공개는 기존 `COMPLETED`와 동일 세션의 확정 보상 조건을 유지한다.
- `CoreUiAdapter`는 `CoreSessionController.onAdvertisement()`의 `AdResult.strikeCue`가 있을 때만 UI 타격 함수를 호출한다. 적격 판정/간격 제한은 Core가 담당하며 UI는 HP를 차감하지 않는다. Backend API 변경은 없다.
- 상점 설명은 기본 DPS Lv.1 1.0 / Lv.2 1.2 / Lv.3 1.4이며 채굴 HP는 기존 Core 표시값을 따른다.

기기 확인 시 개발 화면에서 ACTIVE → HP_ZERO_VERIFYING → EVIDENCE_SUBMITTING → COMPLETION_PENDING 순서로 전환하여 반복 중지와 하단 탐험 목록 복귀를 확인한다. HP_ZERO_VERIFYING 이후 FAILED/CANCELLED/EXPIRED는 도망을, ACTIVE에서 바로 종료하면 일반 종료를 표시해야 한다. 실제 GPS/BLE 및 서버 보상 흐름은 실기기 연동 검증이 필요하다.
