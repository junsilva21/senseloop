# 독립 센서 재평가 실행기 (FR-38~41)

## 범위

기존 공통 `analysis_snapshot.read_analysis_snapshot`와 BLE 체크포인트 처리기를
재사용하여 독립적인 전체/개별 센서 재평가와 요청 관리 기능을 제공한다.

- 새로운 Research API 호출/수집 워커나 GPS/세션/보상 검증 로직을 추가하지 않는다.
- 기본 60초 전체 평가, 1초 이벤트 큐 확인. 설정 가능한 간격이며 실시간 SLA가 아니다.
  수집 워커의 시간 단위 조회 및 외부 요청 실패와 독립적이다.
- 개별 요청은 중복 센서끼리 묶어 평가한다. 전체 tick과 요청이 겹치면 전체 한 번으로
  합친다. BLE 체크포인트 갱신은 기존처럼 전체에서 신규 변경분만 가져오며, 공통
  분석 조회를 대상으로 지정한 센서에 적용한다.
- 결과는 실제 공통 분석 결과이며 worker 로그에는 집계만 출력한다.
  새 테이블은 요청 멱등성 및 최근 평가 시각/규칙/체크포인트 확인의 **스케줄러 진행
  메타데이터**다. #37의 sensor_state_checkpoints/operation history를 대체하는 두 번째
  상태 판정 테이블을 만들지 않는다. 관리자/게임은 기존 공통 조회를 계속 사용한다.
- `analysis_recheck_worker.publish_analysis`가 사유별 이력과 운영 상태를 기록한다.
  BLE 갱신 실패 시 운영 상태를 덮어쓰지 않는다.

## Backend/수집 연동 계약

이벤트를 저장할 때 아래 공통 함수를 호출한다.
**저장된 원천 사건과 같은 SQLite 쓰기 트랜잭션**에 넣어 요청과 원천이 함께
커밋/롤백되도록 한다. 호출 후 별도 평가를 동기적으로 실행하지 않는다.

```python
from analysis_reevaluation import enqueue_analysis_recheck
import json

# db는 Backend가 관리하는 진행 중인 쓰기 트랜잭션이다.
# 서버에서 검증·저장한 새로운 ACTIVE 적격 관측 처리 시:
enqueue_analysis_recheck(
    db, sensor_id=sensor_id, kind="OBSERVATION",
    event_key=json.dumps([session_id,event_id],ensure_ascii=False,separators=(",",":")),
    requested_at=server_now,
)
# 검증된 미수신 근거 저장 때:
# kind="VERIFIED_NEGATIVE", event_key=session_id
# 상충 관측으로 인정 미수신 근거를 철회할 때:
# kind="NEGATIVE_RETRACTED", event_key=session_id
# 최종 보상 커밋 시:
# kind="FINAL_COMPLETION", event_key=session_id
# Direct/Mobile 완료창의 처리·저장 시:
# kind="DIRECT_HISTORY" 또는 "MOBILE_HISTORY", event_key=window_key
```

동일 kind/event_key는 처리 전후에 재전송해도 새 요청이 생성되지 않는다.
종류가 다른 사건 A/B는 같은 session_id라도 독립 요청이다. event_key는 서버
정본 식별자를 사용하며 요청마다 임의 UUID를 새로 만들지 않는다.
enqueue는 실제 검증·저장/완료 결과를 생성하지 않으며 호출자가 해당 사실을 확인한다.
트랜잭션 밖 호출은 거부한다. 센서가 다른 동일 원키는 충돌 오류이며 재기록하지 않는다.
워크는 커밋된 요청만 보고 다음 확인 구간에 평가한다. 관리자 화면 요청이 이 큐를
생성하거나 외부 API를 호출할 필요는 없다.

## 처리와 실패

- 이전 전체 평가 시각을 SQLite에 기록하므로 재시작 때 매번 전체 tick을 강제하지 않는다.
  마지막 전체 평가 시각 + 설정 간격을 포함하는 시점부터 다음 전체 평가가 가능하다.
  개별 평가만 수행한 경우 전체 tick 기준은 변경하지 않는다.
- 동일 DB에는 한 평가 주기만 진행되도록 OS 파일 잠금을 적용한다.
  잠금 파일은 DB 옆의 `*.analysis-worker.lock`이고 실행 동안 제거하지 않는다.
  잠금 파일을 공유하지 않는 별도 DB/호스트에는 적용되지 않으므로 운영 단일 워커는 필수다.
- 선택한 커밋된 요청을 평가하고 ACK한다. 새로 들어온 요청을 이전 평가의 ACK에
  포함하지 않는다. 최대 1,000건을 선택하며 나머지는 후속 확인에서 처리한다.
- BLE 체크포인트 미게시/비호환/일시 경합이면 BLE A 요청을 ACK하지 않고
  기본 60초 재시도 대기로 남긴다. Direct와 최종 완료 공백 조회는 계속한다.
  이전 체크포인트에서 계산한 상태를 최신 BLE 회복 근거로 사용하면 안 된다.
  ACK는 평가 처리 완료이지 개별 증거 승인/보상 지급의 뜻이 아니다.
- 평가 또는 최종 기록 실패 시 요청은 보존된다. 선택/계산 중 공유 DB에
  장시간 쓰기 잠금을 갖지 않는다(기존 체크포인트 내부의 단기 트랜잭션은 유지).
- Direct는 확인된 수집 범위와 기존 장애 정책을 유지한다. 시간 재평가가 확인되지 않은
  구간을 미수신으로 만들어서는 안 된다. 자료 확인 지연 한계는 기존
  SENSELOOP_DIRECT_MAX_LAG_SECONDS를 사용하며, 미설정 시 새 임계값을 가정하지 않는다.
  현재 설정이 없으면 elapsed만으로 새 Direct 이상을 확정하지 않는다.
- 서버 시간이 동기화돼 있어야 한다. 평가 중 시계 역전 시 완료 처리하지 않는다.

## 종합 이력 합의용 연결점

`run_analysis_cycle(..., publish=writer)`를 사용하면 같은 ACK/진행 기록 트랜잭션 안에서
`writer(db,snapshot,ble_refresh_ok=...,ble_refresh_error=...)`를 호출한다.
기존 #37 상태 이력/사유 이력에 연결할 계약이며 현재 기본 CLI는 새로 중복 기록하지 않는다.
writer는 commit/rollback하지 않아야 하며, 오래된 평가가 최신 관리자 변경을 덮지 않도록
버전/시각을 재검사하고, BLE 미확인 시 기존 모집 구간/집계 보존 정책을 적용해야 한다.
writer 실패 시 ACK·진행 기록은 롤백되며 BLE 체크포인트 자체는 이미 별도 커밋되었을 수 있다.
실제 기존 상태 이력 연결 및 재확인 모집 정책은 Backend와 함께 후속 적용한다.

## 로컬 실행 / 배포 전 확인

테스트용 기존 DB에서만 시작한다.

```powershell
cd backend
py -m analysis_recheck_worker --db ".\test.sqlite3" --once
# 반복 실행 예시: Ctrl+C로 종료
py -m analysis_recheck_worker --db ".\test.sqlite3" --interval-seconds 60 --poll-seconds 1
```

항상 guard mode=rw로 열므로 DB가 없거나 실행 중 사라져도 새 파일을 만들지 않는다.
로그는 평가 시각/센서 수/처리·보류 요청 수/상태 집계 및 BLE 오류 코드만 포함한다.
실제 운영 OCI에서는 팀장이 다음을 확인하기 전 새 워커를 활성화하지 않는다.

1. 같은 운영 SQLite 및 단일 분석 워커 소유권.
2. 기존 history 워커의 BLE 체크포인트/종합 상태 기록 호출과 중복되지 않도록 소유자 전환.
   Research 수집 간격은 최소 3,600초이며 온도 기준 발행과 호출 제한을 유지한다.
3. 관측·보상·history 완료 요청의 처리 여부와 관리자 화면의 이력 확인.
4. 실제 OCI의 34대 평가 주기, 이벤트 반영 지연, DB 경합 측정.

## 검증

```powershell
py -m unittest discover -s tests -p test_analysis_reevaluation.py -v
py -m unittest discover -s tests -v
```

임시 SQLite 및 모의 데이터에서 60초 경계, 실제 개별 관측 회복, 큐/트랜잭션/
재시작/경합 및 기존 DB 보호를 검증한다. OCI나 Android 실제 연동은 별도다.
