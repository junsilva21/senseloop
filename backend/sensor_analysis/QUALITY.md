# 측정 품질 판정 (FR-15~17 / TC-13, TC-29)

이 모듈은 기존 `assess_history`의 불변 최초 전처리 결과를 사용해 품질 사유의
활성 및 해제를 계산한다. 연구실 API 요청, DB 쓰기, 게임 상태 변경은 수행하지 않는다.

- 단위: 센서 ID × Direct/Mobile 경로 × TEMP/CO2/ECO2/GAS_UNKNOWN/TIMESTAMP.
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

현재 범위는 분석 규칙과 집계 인터페이스를 먼저 검증하는 것이다. 실제 저장소 연동 시에는
수집한 센서/경로/구간에 속하는 최초 판정만 입력으로 제공하고, 이력이나 동등한 영속 체크포인트를
유지해야 한다. 최근 10분 또는 관리자 그래프 24시간 자료만 전달하면 이전 활성 사유를
복원할 수 없다. 관리자 연결, 영속 상태/이력/Raw retention 대응, 별도 현장 BLE 측정 노후 판정,
알려진 문제 설정의 운영 해제, 실서버/현장 시험은 후속 작업이다.

테스트 (backend 디렉터리):

```powershell
py -m unittest discover -s tests -p test_measurement_quality.py -v
py -m unittest discover -s tests -v
```
