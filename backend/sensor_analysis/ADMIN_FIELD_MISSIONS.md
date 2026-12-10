# 관리자 현장 검증 상세 조회 (FR-47 일부)

기존 관리자 인증 및 `/admin/?sensor=sensor+01` 상세 페이지에서 최근 미션 이력
아래의 현장 검증 상세를 펼쳐 본다. 기존 목록/요약·측정 이력과 분석 판정은 유지한다.
새 API 경로, 로그인 방식, DB 컬럼, 세션 전이, 보상 및 운영 Gate를 변경하지 않는다.

## 표시 근거와 조회 한계

- `attempts`에 저장된 상태와 reason을 그대로 보여 준다. GPS_PENDING, ACTIVE,
  HP_ZERO_VERIFYING, SUBMISSION_GRACE, COMPLETION_PENDING, REWARD_PENDING,
  COMPLETED, FAILED, CANCELLED, EXPIRED를 서로 합치지 않는다. 관리자 조회 자체는
  기한 경과에 따른 상태 전이를 수행하지 않는다. 실제 저장된 상태와 기한을 표시한다.
- 시작·GPS 승인·ACTIVE/제출 기한, 제출에 포함된 GPS 정확도와 fix age 및 원세션
  시작 거리/정확도·유효 스캔 기준을 표시한다. 실패한 GPS 요청의 위치/시각은
  현재 저장하지 않는 경로가 있어 추정하지 않는다. 단말의 GPS 좌표는 노출하지 않는다.
- 사건 A: `observations`에 영속 저장된 행을 서버 자격 및 제외 사유로 집계한다.
  ACTIVE_QUALIFIED, SESSION_ONLY, PRE_ACTIVE_GHOST_EXCLUSION, UNQUALIFIED,
  거부 사유를 별도로 표시한다. 단말 제출 관측/측정 시각, 파싱·대상 관측 주장, 거리·
  정확도는 서버 자격과 분리한다. 단말 파싱 주장만으로 측정 유효성이나 수집 성공
  보상을 추론하지 않는다. 현재 관측 테이블에는 개별 서버 수신/저장 시각과
  항목별 서버 파싱·검증값이 없으므로 해당 값을 완료 제출 시각으로 대체하지 않는다.
  집계는 행 수이며 멱등 전송 횟수/충돌 이력이나 저장되지 않은 요청 수가 아니다.
- 사건 B: `snapshot.completion.receivedAt/storedAt/verifiedAt/completedAt`을 구분한다.
  KST 표시는 마이크로초까지 유지한다. storedAt 등은 Backend가 기록한 시각이며
  별도 SQLite 커밋 직후 계측값은 아니다. 실제 필드가 없으면 미기록이다.
  최종 완료 및 보상은 상태 COMPLETED인 경우에만 표시한다. 제출 주장과 누적
  스캔 시간, 근거 저장 오프셋은 원본문의 정보이며 관리자 조회에서 재검증하지 않는다.
- Research 업로드는 제출 시 동결된 researchUploads 상태별 개수만 표시한다.
  실제 후속 업로드 이력/실패 복구 또는 외부 Research 성공을 새로 확인하지 않는다.
  SenseLoop 완료 및 공백 해소와 독립이다.
- 서버에 확정 저장된 보상 snapshot의 몬스터 등급/속성, 지급 항목별 내부 금액 단위와
  쿨타임 종료를 표시한다. 시작 시 고정된 숨김 등급/추천점수는 표시하지 않는다.
- 사용자 식별자는 현재 UUID 기반 user_id를 도메인 분리 SHA-256으로 가명화한
  짧은 값이다. 익명화나 인증 수단으로 사용하지 않는다. 원시 user_id·토큰·요청 ID·
  위치 좌표·원본 BLE 패킷/MAC·Research 식별 원문은 렌더링하지 않는다.
  문자열은 HTML escape하고 관측 원문은 그대로 출력하지 않는다.

## 범위 및 통합

최근 10세션만 조회하고 각 세션의 관측 수와 자격별 전체 집계를 표시하며, 개별 행은
관측 시각을 UTC 마이크로초 정수로 변환해 내림차순 최대 20건을 조회한다.
실제 시각이 같은 경우에만 event_id 오름차순으로 정렬하고, 미확인 시각은 마지막에 배치한다.
관측 저장 구조 또는 일부 필드가 없는 경우 미확인/미기록으로 구분한다.
목록 전체 조회에서는 상세 쿼리를 하지 않는다. 기존 운영 DB를 읽기 전용으로 사용한다.
장기간 이력이 쌓인 OCI에서 상세 조회 응답 시간은 운영 검증 시 확인한다.

구현은 `admin_field_missions.render_field_mission_details(db, sensor)`로 분리되어 있다.
현재 main에서 기존 recent_missions 결과에 이 HTML을 추가한다. Backend 통합 브랜치의
관리자 세션 인증, 운영 Gate, 기존 감사 필드를 삭제하거나 덮어쓰지 않고 필요한
경우 기존 상세에 이 함수/필드만 합친다. 팀의 가명 규칙이 별도로 확정되면 통일한다.
새로운 감사 필드(관측 서버 저장 시각, 안전 사건 ID, 완료 전 저장/복구 경합 등)는
실제 저장 계약이 합의·구현된 이후 표시하며 이번 PR에서 가짜 이력을 생성하지 않는다.

## 검증

```powershell
cd backend
py -m unittest discover -s tests -p test_admin_field_missions.py -v
py -m unittest discover -s tests -v
```

임시 DB로 저장 기록 구분, 개인정보/숨김 등급 미표시, HTML escape, 조회 상한 및
읽기 전용 여부를 검증한다. 실제 OCI/연구실 서버는 변경하지 않는다.
