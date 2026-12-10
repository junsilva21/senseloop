# 검증·저장된 인정 미수신과 완료 사건 분리 (FR-21~26, FR-39)

## 적용 범위

`sensor_analysis.negative_evidence.read_verified_negatives(db, sensors=..., as_of=...)`
는 서버가 검증·저장한 인정 미수신 자료를 읽는 내부 함수다. 기존
`sensor_read_model.read_field_evidence`에서 사용한다. 별도 API를 추가하거나
GPS/스캔 검증, 세션 전이, 보상, 운영 Gate 또는 DB 스키마를 수정하지 않는다.

| 사건 | 인정 기준 | 분석 |
|---|---|---|
| A: 인정 미수신 | 서버가 검증·영속 저장한 NEGATIVE_COMPLETE, REWARD_PENDING 또는 COMPLETED, 원세션 규칙 충족 | 단일/반복 미수신에 반영 |
| B: 최종 미션 완료 | 기존 status=COMPLETED, 최종 completedAt | 기존 공백 원천 갱신 |

COMPLETION_PENDING, ACTIVE, FAILED, CANCELLED, EXPIRED는 완료 제출 주장이나 저장 기록이
있어도 인정 미수신으로 승격하지 않는다. REWARD_PENDING도 상태명만으로 인정하지 않는다.
`storedAt`, `verifiedAt` 및 실제 수행 시각(서버 activeAnchorAt + conditionMetOffsetMs)이
시간대 인식 시각이고 실제 수행 ≤ 저장 ≤ 검증 ≤ 읽기 기준 시각이어야 한다.
잘못된/미기록 시각은 임의 추정하지 않는다. completedAt을 미수신 확인 시각으로 사용하지
않는다. 자료가 잘못된 기존 행은 수정하거나 보상 상태를 변경하지 않는다.

입력은 Backend의 검증 결과 계약을 소비한다. GPS, BLE 스캔, GHOST 자격 및 본문 무결성을
분석에서 재검증하거나 인정 이벤트를 새로 생성하지 않는다. 한 session_id는 한 사건으로
취급한다. REWARD_PENDING에서 COMPLETED가 되어도 기존 동일 미수신 횟수가 증가하지 않는다.
복사된 비정상 스키마의 상충된 중복 세션도 중복 집계하지 않는다.

## 원세션 스캔 기준

- 명시적으로 동결된 `snapshot.ghostScanRequiredMs`가 있으면 해당 양의 정수 값을 사용한다.
  불명확하거나 잘못된 값은 전역 기본값으로 덮어쓰지 않는다.
- 필드가 없는 기존 세션은 #37 통합 브랜치의 호환 기준을 적용한다.
  고정 피해량 설정(`settings.miningDamageUnitsPerMs`)이 있는 호환 v2는 70,000ms,
  해당 설정이 없는 기존 규칙은 75,000ms다. 잘못된 설정은 미확인으로 제외한다.
  실제 과거 세션이 이 호환 분류와 맞는지는 Backend와 확인한다.
- 신규 세션의 엄격 기준 생성/고정 및 미래 변경은 Backend 소유다. 분석은 미래에 공급될
  유효 동결 기준을 사용하며 전체 기존 세션을 일괄 70초로 변경하지 않는다.
- 검증·저장 시각은 Backend 기록 시각이다. 별도 DB 커밋 직후 계측 시각은 아니다.

## 시간순 판정 및 재평가 연계

기존 C-06 재생 규칙의 독립성을 유지한다. 미수신 실제 수행 시각을 24시간 창 및 동일 사용자
6시간 간격의 입력으로 사용한다. 기존 재생에서는 검증 시각을 그 근거가 평가 가능해진
시각으로 삼아 확인 순서/집계창을 재현하고, 이미 활성화된 반복 사유를 단순 창 만료로
해제하지 않는다. 보상 지연은 근거의 평가 가능 시각을 뒤로 미루지 않는다.
실제 재평가/최초 활성·회복 시각의 영속 이력은 후속 사유별 이력 작업에서 분리한다.
최신 ACTIVE 적격 관측 이전의 미수신은 뒤늦게 검증돼도 회복을 뒤집지 않는다.

BLE 체크포인트가 있다면 양성 관측과 미수신을 같은 `refreshed_at` 기준으로 읽는다.
새로 검증된 미수신이 해당 경계 이후라면 체크포인트 갱신 후 확인된다. 이는 오래된 양성
체크포인트와 더 최신 음성만 섞어 잘못된 판정을 만드는 것을 방지하기 위해 유지한 기존 계약이다.
체크포인트 장애 시 기존처럼 BLE 분석을 보류한다. 최종 완료 공백과 Direct는 별도로 읽는다.

60초 재평가/사건 A 저장·검증 및 사건 B 보상 커밋 직후 재평가 요청 연결은 후속 작업이다.
Backend 담당자가 원세션 처리에 연결할 때 확인된 데이터 커밋 뒤 체크포인트 갱신 및
관련 분석 재평가를 요청하고, 미수신 분석에서 보상 상태를 변경하지 않는다.
C-07 적격 완료 추가 2회 집계는 계속 최종 COMPLETED 및 실제 해당 사유 재평가 기준이다.

## 통합 검증

```powershell
cd backend
py -m unittest discover -s tests -p test_verified_negative_evidence.py -v
py -m unittest discover -s tests -v
```

서버 저장 상태를 모사한 임시 SQLite를 사용한다. REWARD_PENDING 인정, 공백 미갱신,
70/75초 경계, 보상 지연, 중복, 미검증/시간 오류, 적격 관측 이후 과거 미수신,
공통 체크포인트 경계를 검사한다. 실제 API 승인 및 OCI/Android 시험과는 구별한다.
