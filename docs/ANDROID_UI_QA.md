# SenseLoop UI-only 테스트 체크리스트

> 시연 화면의 버튼은 **임시 Core/Backend 이벤트를 강제로 주입**하는 기능입니다. 실제 GPS·BLE·결제·몬스터 지급 여부를 검증하지 않습니다.

| ID | 절차 | 예상 결과 |
|---|---|---|
| UI-T01 | 미션 → 추천/수동 탭 전환 | 추천 점수는 추천에서만, 수동은 일반 참여로 표시. 등급/확률 누설 없음 |
| UI-T02 | 센서 07 선택 → 상세 → 데모 시작 | 서버 승인 시연 후 `GPS_PENDING`, 채굴은 아직 안 됨 |
| UI-T03 | GPS 화면에서 데모 ACTIVE 승인 | 채굴 화면으로 이동, 공통 에그 표시 |
| UI-T04 | 채굴에서 GPS 품질 저하 토글 | HP 감소 버튼 비활성, HP 유지 |
| UI-T05 | 품질 복구 후 데모 타격으로 HP 0 | 검증 대기, 부화 없음 |
| UI-T06 | 대기 상태 선택 `SUBMISSION_GRACE` | 정시 근거 제출 버튼, 재조회, 저장 전 취소 표시 |
| UI-T07 | `RECEIVING` | `receivedAt`/`storedAt` 구분, 저장 전 취소 가능 시나리오 |
| UI-T08 | `COMPLETION_PENDING`, `REWARD_PENDING` | 취소·근거 새 제출 없음, 조회·대기만 표시 |
| UI-T09 | 데모 서버 `COMPLETED` 주입 | 보상 화면, 신규 발견/보너스 예시/쿨타임 표시 |
| UI-T10 | `FAILED` 또는 `EXPIRED` 선택 | 부화/보상 없음, 만료와 GPS 인증 5분 제한 혼동 없음 |
| UI-T11 | 도감 12칸 열기 | 기본 실루엣 9칸·숨겨진 공용 GHOST 3칸 및 발견 구별 |
| UI-T12 | 보관함 개체 클릭·방출 요청 | 상세·확인 모달, 실제 서버 변동 없음 |
| UI-T13 | 상점 정산·강화 버튼 | 실제 서버 없이 잔액/장비 변동 없음 |
| UI-T14 | 앱 강제 종료·재시작 | 화면 임의 채굴 재개 없음 (원세션 복구는 Core 미연동) |

테스트 스크립트:

```bash
cd senseloop/android
bash tests/plainjava/run.sh
python3 tests/verify_resources.py
```

**실기기 확인이 필요한 사항:** Android Studio Gradle Sync/컴파일, Android 15 edge-to-edge 화면 여백, 버튼 가림, 스크롤, 기기 회전/재시작, Core GPS·BLE 권한·경고, 네트워크 연결과 상태 유지, 실서버 쿠키/토큰/중복·재시도.

## 2026-11-29 실행 결과

- `UiPolicySmokeTest`: 23개 단언 통과.
- 리소스 검사: Manifest 포함 21개 XML, 88개 View ID 및 참조 통과.
- Gradle: `assembleDebug`로 디버그 APK 생성, Android Lint 실행.
- Pixel 8 에뮬레이터: UI-T01~05, UI-T09~13의 화면과 실패 종료 변형을 직접 탐색.
- 에뮬레이터 기존 서명이 달라 테스트용 패키지를 삭제 후 재설치했으며, 실제 사용자 데이터나 서버 데이터는 없었습니다.

**미검증:** 실제 Core GPS/BLE 권한·판정, 실서버 인증/멱등성/409/네트워크 복구, 실제 Research 업로드, 실제 지급·방출·정산·강화, 장시간 회전·프로세스 강제 종료 복원.
