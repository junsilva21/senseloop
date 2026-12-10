# Backend 내부 분석 조회 계약 (FR-31, FR-57 일부)

## 책임과 호출 방법

`analysis_snapshot.read_analysis_snapshot(db)`는 기존 SQLite를 읽어 센서별
현재 분석 결과를 반환하는 내부 Python 함수다(계약 버전 `analysis-snapshot-1`).
관리자 목록은 같은 `read_analysis_inputs`와 `evaluate_sensor`를 사용한다.
기존 상태/필요도 규칙(C-04), BLE 체크포인트 장애 격리, 관리자 인증/표시와
history 수집 결과는 변경하지 않는다.

별도 HTTP endpoint, 게임 점수 계산, 추첨, 보상, 세션 변경, DB 쓰기 및 외부
Research API 호출은 이 함수의 책임에 포함되지 않는다. 게임 미션과 관리자 조회는
`read_analysis_inputs`와 `evaluate_sensor`를 공유하며, 운영 상태와 접근 허용 여부는
별도 Backend 정책으로 적용한다. 플레이어 응답에는 내부 스냅샷 전체를 반환하지 않는다.

예시(Backend에서 실제 사용하는 기존 DB 연결, 사용자 인증/권한 처리 이후):

```python
from analysis_snapshot import read_analysis_snapshot
from research_map import read_map_snapshot

# db는 호출자가 관리하는 기존 SQLite 연결
# 이미 트랜잭션이 있다면 이를 사용한다. 아래는 아직 트랜잭션이 없는 읽기 예시.
db.execute("BEGIN")
try:
    analysis = read_analysis_snapshot(db)
    location_candidates = read_map_snapshot(db)
    sensor_analysis = analysis["sensors"]["sensor 07"]
    map_candidates = location_candidates["sensors"]["sensor 07"]
    # 기능2가 운영/안전/위치 등록과 별도 정책을 확인해 미션 제공 여부를 결정한다.
finally:
    db.rollback()
```

기본은 표준 센서 34대 전체, `sensors=("sensor 07",)`로 필요한 센서를 선택할 수 있다.
opensrc 별칭은 표준 ID로 정규화하고 중복은 제거한다. 관리 대상 외 ID는 오류다.
호출자가 트랜잭션을 열었다면 함수는 종료/커밋/롤백하지 않는다. 그렇지 않으면
함수 안에서 일관된 읽기 스냅샷을 설정하고 종료한다. 조회 시각은 스냅샷이
설정된 뒤의 UTC 서버 시각이다. 과거 전체 상태를 재구성하는 API가 아니다.
`SENSELOOP_DIRECT_MAX_LAG_SECONDS`는 관리자와 동일한 설정을 사용하고
유효하지 않은 값은 오류로 처리한다. 목록 제공 시 센서마다 전체를 재조회하지 않고
한 번의 스냅샷을 재사용한다.

## 반환 필드

| 경로 | 의미 |
|---|---|
| contract_version, analysis_rule_version | 내부 구조 버전 및 적용 분석 규칙 |
| evaluated_at, direct_max_sync_lag_seconds | 이번 조회의 UTC 평가 시각 및 자료 확인 지연 설정(null이면 미설정) |
| sensors[sensor_id].state, recheck_need | NORMAL/CAUTION/INSPECTION_CANDIDATE/PENDING 및 LOW/MEDIUM/HIGH/null |
| need_unavailable_reason, insufficient_data, missing_inputs | 미산출 사유, 정보 부족 여부, 경로/항목별 부족 코드·상세 |
| active_reasons | 활성 사유 코드, 경로, 항목, 필요도·상태, 규칙 버전, 가능한 근거 |
| direct | 최근 수집 확인 여부, 마지막 측정 시각, 성공/실패 시각, 실패 이유, 최신 완료 구간의 유효 이력 여부 |
| field | 적격 BLE 관측 및 측정 시각, 체크포인트 시각/오류, 마지막 최종 완료 시각, 공백(ms), 완료 이력 부재 |
| quality_sources | Direct/Mobile/BLE별 품질 평가 시각/규칙 버전, 기존 이력 일부 확보 불가 여부 |
| operation | 운영 설정 미연동 명시(NOT_INTEGRATED), gate/access/safety/version 미확정(null) |

- `reason_key`는 같은 경로/항목/사유를 식별하기 위한 안정적인 문자열이다.
  C-07 모집 구간/원인 활성화 에피소드 ID나 집계 횟수가 아니다.
  품질 사유는 저장된 활성/확인 시각 및 측정 근거 요약을 제공하지만, Direct와 BLE
  미수신의 최초 활성 시각 등 현재 저장하지 않는 사실은 null로 유지한다.
  Direct 사유의 evidence는 현재 read model의 마지막 확인 자료로, 최초 발생 증거를
  소급 확정하는 것이 아니다. 원시 관측·세션 ID·사용자 ID·토큰은 내보내지 않는다.
- 최신 Direct 수집 실패 또는 자료 확인 지연은 확인 불가로 구분하며, 기존 확정 이상
  사유가 있으면 유지한다. 정보 부족과 활성 이상은 동시에 존재할 수 있다.
  설정/근거 부족으로 확정 이상이 없으면 PENDING/null이다. 현재 알려진 문제 운영
  설정이 미연동이므로 이를 임의로 NORMAL/LOW 처리하지 않는다.
- BLE 체크포인트 오류는 BLE 근거만 보류하며 기존 Research 판정 및 미션 완료 정보는
  독립적으로 유지한다. map의 fresh/좌표는 센서 상태나 참여 가능 여부를 변경하지 않는다.
- 최종 COMPLETED 시각으로 계산한 field_gap_ms가 0인 경우와 null(이력 없음)을 구별한다.
  적격 BLE 관측이나 완료 자료 저장만으로 공백을 해소하지 않는다. 별도
  공백 해소 버전의 영속 계약은 아직 없어 gap_resolution_version은 null이다.
- `operation.status=NOT_INTEGRATED`는 참여 허용/금지 어느 쪽도 확정하지 않는다.
  운영 Gate/알려진 문제 설정/확인된 좌표 등록/관리자 명시 안전 제한과 연동하기 전에
  기존 테스트 미션을 실제 운영 미션으로 자동 교체하면 안 된다.
- map 읽기는 별도 `read_map_snapshot` 계약을 유지한다. 최신 성공 응답 포함 여부와
  보존된 이전 행을 구별한다. 실제 좌표 사용/현장 접근 가능 여부는 별도 팀 등록 정보를
  확인한다. 두 함수를 같은 트랜잭션에서 읽을 수 있다.
- 추천 S/확률/실제 등급/추첨/보너스/쿨타임/온도 기준 발행은 기능2 담당이다.
  분석 결과를 진행 중인 세션에 소급 적용하지 않는다.

## 테스트

```powershell
cd backend
py -m unittest discover -s tests -p test_analysis_snapshot.py -v
py -m unittest discover -s tests -v
```

실제 운영 DB 대신 임시 SQLite와 모의 응답으로 관리자와의 판정 일치,
미확인/경계/장애, 트랜잭션 유지 및 map 독립성을 검증한다.
