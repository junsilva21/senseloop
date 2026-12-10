# 측정 품질 판정 (FR-15~17 / TC-13, TC-29)

이 모듈은 기존 `assess_history`의 불변 최초 전처리 결과를 사용해 품질 사유의
활성 및 해제를 계산한다. 연구실 API 요청, DB 쓰기, 게임 상태 변경은 수행하지 않는다.

- 단위: 센서 ID × Direct/Mobile/현장 BLE 경로 × TEMP/CO2/ECO2/GAS_UNKNOWN/TIMESTAMP.
- 항목 일시 오류: 주의·중간. 동일 항목의 새 정상 측정 한 건으로 일시 오류만 해제.
- 지속 오류: 평가 시점 기준 최근 10분(정확히 10분 포함)의 서로 다른 최신 측정 시각
  3건이 모두 오류인 경우 점검 후보·높음. 이후 같은 센서·경로·항목의 후속 독립
  정상 3건으로만 지속 오류 해제. 창 이탈, 조회 실패, 무수신은 회복 근거가 아니다.
- 값이 동일해도 측정 시각이 다르면 독립 표본이다. 같은 측정 시각의 재전송은 한 건으로
  처리하며, 상충하는 값은 새 승격이나 회복 근거로 사용하지 않는다.
- 유효하지 않은 timestamp는 별도 경고로 관리하고 독립 측정 3건에 포함하지 않는다.
  최초 미래시각 격리 결과는 동일 원본의 재전송이나 시간 경과로 변경하지 않는다.
- 가스 종류 미확정 값은 별도 항목으로 보존하며 CO2/eCO2를 추정하거나 합산하지 않는다.
- `QualityReport`는 사유와 적용 규칙 버전, 발생/최근 확인/해제 시각,
  근거 측정 시각과 원본 fingerprint를 제공한다. 이력 재생은 최초 평가 시각 순서로,
  독립 측정 순서는 실제 측정 시각으로 결정한다.
- `summarize_confirmed_reasons(..., quality_reasons=...)`를 통해 확인된 품질 사유와
  기존 Direct/BLE 사유를 함께 집계할 수 있다. 정보 부족 자체를 정상 또는 높음으로
  승격하지 않는다.

사용 예시:

```python
from sensor_analysis.quality import evaluate_measurement_quality

result = evaluate_measurement_quality(first_assessed_rows, as_of=evaluated_at)
reasons = tuple(
    reason
    for scope, snapshot in result.snapshots.items()
    if scope.sensor == sensor_id
    for reason in snapshot.reasons
)
```

## SQLite 연동 및 관리자 조회

- `measurement_quality_store.py`는 Direct/Mobile history의 완료창 단위로 판정한다.
  마지막 페이지까지 저장된 실제 원본과 불변 최초 전처리 결과를 대조한다. 출처 센서·경로·
  요청 범위가 맞는 유효 시각 표본만 독립 측정에 포함하며, 같은 센서·경로의 시각 오류는
  별도 경고로 남긴다. 최초 전처리 시각/결과는 변경하지 않고 품질 판정 시각은 완료창의
  `checked_at`을 사용한다. 동일 완료창 안에서는 실제 측정 시각 기준 최신 독립 3건을 평가한다.
- 완료창 표시, 품질 체크포인트, 활성/해제 이력 및 처리한 fingerprint는 한 트랜잭션에
  저장한다. 완료 처리 실패 시 이미 저장한 마지막 페이지를 이용해 재시도한다.
  미완료창은 조회 성공이나 회복 근거로 사용하지 않는다.
- `measurement_quality_checkpoints`: 센서·경로별 평가 시각, 최신 독립 표본,
  현재 활성 사유와 근거, 규칙 버전. 다음 완료창에는 이 저장 상태만 이어서 계산한다.
- `measurement_quality_seen`: 이미 반영한 원본 fingerprint. 이전 원본이 재전송돼도
  추가 평가하지 않는다.
- `measurement_quality_transitions`: 활성/해제 시각·항목·경로·근거 fingerprint·규칙
  버전의 변경 이력. 현재 이력은 프로젝트 기간 보존을 전제로 한다.
- 기존 DB에서는 해당 센서·경로의 첫 수집 실행 시 기존 **완료된** 창을 완료 시각순으로
  한 번 복원한다. 원본/판정이 이미 없어 복원할 수 없는 창이 있으면 정보 부족으로 표시한다.
  이미 체크포인트가 있으면 복원하지 않는다. DB를 초기화하거나 원본을 삭제하지 않는다.
- 관리자 `/admin/`는 저장된 품질 결과를 기존 Direct/BLE 근거와 함께 집계하며, 목록 필터와
  센서 상세에 활성 사유·최근 품질 변경(최대 20건)을 표시한다. 기존 인증을 유지하며
  관리자 조회는 읽기 전용이다. 현장 BLE 측정 품질은 보존된 관측을 별도 경로로 재생하며,
  [BLE_QUALITY.md](BLE_QUALITY.md)를 참고한다. 미확인 가스 등 입력 부족은 별도 표시하므로 확인된 활성 사유가 없다는 것만으로 정상으로 확정하지 않는다.

Raw 정리 작업은 이번 PR에서 실행하거나 추가하지 않는다. 향후 Raw 보존 정책을 구현할 때
위 세 품질 테이블은 원본과 별도로 보존해야 한다. checkpoint와 fingerprint 및 근거 이력의
공간 사용량, 34대 동시 처리 성능은 실서버 시험에서 측정할 필요가 있다.
현장 BLE 측정 품질 결과의 별도 영속 체크포인트, 알려진 문제 설정의 운영 해제, 전체 변경 이력 기간 조회,
기능2 추천 API 연동 등은 후속 작업이다.

테스트 (backend 디렉터리):

```powershell
py -m unittest discover -s tests -p test_measurement_quality.py -v
py -m unittest discover -s tests -p test_measurement_quality_store.py -v
py -m unittest discover -s tests -v
```
