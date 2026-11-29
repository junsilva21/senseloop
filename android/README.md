# SenseLoop Android UI v1.8 구현 (4번 담당)

**상태:** Java/XML UI-01~08, 원세션 상태 변형, 도감·보관함·방출, 정산·상점, 12종 리소스와 시연 애니메이션을 구현했습니다. 실제 GPS/BLE/Backend 판정은 포함하지 않습니다. 2026-11-29에 `assembleDebug`, Android Lint, Pixel 8 에뮬레이터 설치·주요 흐름 탐색을 검증했습니다.

## Android Studio에서 열기

1. Android Studio → **Open** → 저장소의 `senseloop/android/` 폴더 선택 (`senseloop/`가 아님).
2. Gradle Sync. 검증 환경: **Android SDK Platform 35**, **JDK 21**, **Android Gradle Plugin 8.7.3**, **Gradle 8.9**. JDK 17 이상을 사용하고 Android Studio의 Gradle JDK를 Java 25가 아닌 JDK 17/21로 지정하세요.
3. `app` 실행 구성을 선택하고 에뮬레이터 또는 연결한 Android 기기에서 실행합니다.
4. 공식 Gradle Wrapper가 포함되어 있으므로 `./gradlew assembleDebug lintDebug`를 실행할 수 있습니다.

### 실행 시 나타나는 것

화면 상단에 `MOCK DATA · 실제 GPS/BLE/서버 연동 없음` 배너가 표시됩니다. 미션 선택 → GPS 인증 데모 승인 → 에그 HP 시연 → 검증 단계별 상태 선택 → **모의 서버 COMPLETED 응답 주입** → 보상 화면을 탐색할 수 있습니다.

이 흐름은 **실제 연구실 전송·현장 인증·보상 지급을 전혀 수행하지 않습니다.** 수치와 센서 위치는 레이아웃 확인용 예시입니다.

## 화면별 파일

| 화면 | XML | 현재 기능 |
|---|---|---|
| UI-01 추천/수동 미션 | `res/layout/screen_missions.xml` | 탭, 점유/슬롯 정보, 미션 카드, 서버 리스트 바인딩 훅 |
| UI-02 상세 | `screen_detail.xml` | 선택 센서/설치 위치, 시작 제한, 시작 오류 안내 |
| UI-03 GPS 인증 | `screen_gps.xml` | `GPS_PENDING`, 취소, 데모 승인 버튼 |
| UI-04 채굴 | `screen_mining.xml` | 공통 에그 균열·HP·GPS 품질·BLE 항목 표시 |
| UI-05 검증/대기 | `screen_verify.xml`, `screen_ended.xml` | GRACE/RECEIVING/검증·보상 대기, 실패·취소·만료 종료 결과 |
| UI-06 보상 | `screen_reward.xml` | COMPLETED에서만 표시, 모의 지급과 실제 지급 분리 |
| UI-07 도감/보관함 | `screen_collection.xml` | 12종 슬롯·공용 GHOST, 발견/보유, 개체 방출 안내 |
| UI-08 상점 | `screen_shop.xml` | 잔액/미정산/마지막 정산·곡괭이, 실제 요청 인터페이스 |

**진입점:** `MainActivity.java` (네비게이션·UI 바인딩). **UI 규칙:** `UiSessionPolicy.java` (Android 플랫폼에 독립적). **팀 연동 계약:** `UiIntegrationContract.java` (DTO/이벤트). **표시 단위:** `CoinFormat.java` (재화 단위 변환).

## 코드 소유 경계

- **4번 UI:** 화면 레이아웃, 아이콘·캐릭터 리소스, UI 네비게이션, 상태별 버튼 표시, UI 이벤트 발행.
- **1번 Core:** GPS·BLE 권한과 실시간 측정·타이머·HP·BLE 이벤트, 정시 근거의 로컬 영속 보존, 연구실 전송·복구.
- **2번 Backend:** 세션/동시성, 보상 확정·재화 정산·미션 제한/보관함, 모든 실제 API 응답, 사용자 인증과 멱등성.

기존 API 계약을 **변경하지 않았으며**, UI 데이터 클래스는 화면에 필요한 부분집합입니다. Core/Backend 구현 코드, 서버 주소, 인증 토큰은 현재 포함되어 있지 않습니다. `speciesId`, `slotId` 실제 매핑도 기존 `UNCONFIRMED_BACKEND_MAPPING` 상태로 유지합니다.

## 자체 검증

SDK 없이 실행되는 테스트:

```bash
cd senseloop/android
bash tests/plainjava/run.sh
python3 tests/verify_resources.py
```

- UI 상태·재화 환산 **23개 단언 통과**.
- Manifest 포함 **21개 XML**, 88개 View ID와 리소스 참조 정적 검사 통과.
- `assembleDebug`로 약 2.9 MB 디버그 APK 생성, Android Lint 실행.
- Pixel 8 에뮬레이터에서 설치 후 추천/상세/GPS/채굴/검증/완료 보상/실패 종료/도감/보관함/상점을 탐색했습니다.

## 필수 남은 작업

1. Core 담당자와 공용 `applicationId` 및 프로젝트 생성 소유권 확정. 현재 `kr.ac.cbnu.senseloop`는 임시 값입니다.
2. Core/Backend Adapter 구현: [팀 연동 계약](../docs/ANDROID_UI_INTEGRATION.md).
3. 서버 도감 `speciesId`/`slotId`와 `ArtworkKey` 매핑 확정.
4. 실기기 권한·GPS·BLE·실서버 인증/중복·재시도·원세션 복구 검증.

## GitHub 병합

`main`에 직접 올리지 말고 **`feature/android-ui`** 브랜치에서 `android/` 및 `docs/ANDROID_UI_*` 변경을 커밋해 PR을 보내세요. 기본 리뷰어는 **Android Core 담당자**입니다. 기존 루트 `README.md`, `backend/`와 소유권이 다른 코드는 변경하지 않았습니다.
