# 알려진 센서 문제 등록·해제 이력 (FR-19)

## 목적과 적용 범위

센서별 알려진 문제를 단순 측정 오류 이력과 구별하기 위한 독립적인 내부 등록부다.
`known_sensor_issues` 테이블에 센서 ID, 수집 경로, 측정 항목, 문제 코드, 확인 근거,
등록 주체·시각·규칙 버전과 해제 근거·주체·시각·규칙 버전을 보관한다.

확인된 Direct·Mobile·현장 BLE의 `TEMP/KNOWN_ZERO` 등록은
`effect=TEMPERATURE_ZERO_EXCLUSION`으로 표시한다. 같은 센서·경로에 해당하고
등록 시각 이상, 해제 시각 미만에 처음 판정한 0℃를 제외한다. Direct와 Mobile은
전처리 시각, BLE는 검증된 광고의 관측 시각을 적용한다. 기존 판정과 Raw 원본을
보존하며, 등록 해제 이후의 새 판정은 기존 범위 검사와 코드 수준 규칙을 따른다.

분석 결과와 관리자 조회는 현재 열린 등록 범위와 규칙 버전을 함께 표시한다.
주의·점검 필요도는 저장된 개별·반복 오류 근거에 따라 결정한다. 명확히 등록된 현장
BLE의 `HUMIDITY/KNOWN_ZERO`는 `effect=HUMIDITY_ZERO_EXCLUSION`으로 표시하고
OPENSRC 패킷의 해당 0%를 별도로 기록한다. 다른 습도 수치의 유효성은 미확인으로
표시한다. 미확인 경로와 판정 조건이 정의되지 않은 문제는 `REGISTER_ONLY`로 표시한다.

## 현재 코드에 이미 적용된 0값 제외

| 범위 | 적용 사항 |
|---|---|
| sensor 31/32의 Mobile TEMP | history 전처리에서 0℃만 KNOWN_ZERO |
| sensor 31/32의 현장 BLE TEMP | 해당 opensrc3/4 명칭·OPENSRC 패킷의 0℃만 KNOWN_ZERO |
| sensor 31/32의 현장 BLE HUMIDITY | 같은 패킷의 0%를 KNOWN_ZERO로 기록. 온도·가스·광고 사실은 각 항목의 판정을 유지 |
| sensor 31/32의 Direct TEMP | 전날 게임용 온도 데이터셋에서만 0℃ 제외, Direct 전체 전처리로 확대하지 않음 |

`builtin_policy_references`는 현재 코드의 제외 조건·적용 모듈·규칙 버전을 표시하는
읽기 전용 참조 정보다. 실제 운영자가 등록한 문제나 등록 일시를 추정해서 DB에 넣지
않는다. 등록부의 수동 해제로 위 기존 제외 규칙이 해제되지 않으며,
`can_resolve_in_register=false`로 구별한다. 다른 센서의 실제 0℃, 정상 가스값,
광고 관측 및 미션 완료 근거는 그대로 유지한다. 습도 수집 경로가 확인되지 않은
문제는 경로를 임의 확장하지 않고 `unconfirmed`로 기록할 수 있다.

## 내부 호출 계약

Backend의 권한 검증을 거친 서버 코드가 호출자 소유의 `BEGIN IMMEDIATE` 트랜잭션에서
호출한다. 신뢰된 서버가 실제 주체 식별자, 시각 및 근거를 설정해야 한다.
임의 플레이어 제출로 호출하지 않으며 비밀번호/토큰/API 키/원시 개인정보를 근거 필드에
넣지 않는다. 내부 함수는 등록·해제 기록을 저장하며 호출자가 커밋한다.

관리자 인증과 기존 CSRF 검사를 사용하는 API로 운영 설정을 변경할 수 있다.

| API | 요청과 결과 |
|---|---|
| `GET /admin/sensors/{sensorId}/known-issues` | 등록·해제 이력과 내장 규칙을 조회한다. |
| `POST /admin/sensors/{sensorId}/known-issues` | `requestId`(UUID), `mode`, `metric`, `issueCode`, `evidence`를 받아 등록한다. |
| `POST /admin/sensors/{sensorId}/known-issues/{issueId}/resolve` | `requestId`(UUID), `evidence`를 받아 해당 센서의 문제만 해제한다. |

쓰기에는 `X-CSRF-Token`이 필요하다. 등록·해제 시점 및 주체는 서버에서 기록한다.
동일한 요청을 재시도하면 최초 결과를 반환하며, 요청 ID가 같은 상태에서 내용을
바꾸면 충돌로 처리한다.

- `register_known_issue(db, issue_id=..., sensor_id=..., mode=..., metric=...,
  issue_code=..., evidence=..., actor=..., at=..., rule_version=...)`
  - exact sensor + mode + metric + code별 하나의 미해제 기록을 유지한다.
  - mode는 direct/mobile/ble/unconfirmed 중 하나이며, unconfirmed는 wildcard가 아니다.
  - 동일 issue_id 및 동일 등록 내용 재전송은 기존 기록을 반환한다.
    서로 다른 내용/중복 활성 범위/과거 이력과 겹치는 등록은 거부한다.
- `resolve_known_issue(db, issue_id=..., evidence=..., actor=..., at=..., rule_version=...)`
  - 확인된 수정 근거를 명시하여 해당 기록만 해제한다.
  - 단순 새 정상 측정이나 다른 경로의 회복으로 자동 해제하지 않는다.
  - 해제 이전 시각 입력과 이미 기록된 해제의 덮어쓰기를 거부한다.
  - 재발은 새로운 issue_id로 등록하고 이전 등록·해제 이력을 유지한다.
- `read_known_issues(db, as_of=..., sensor_id=..., mode=..., metric=..., active_only=...)`
  - 센서/경로/항목별 정확한 조회와 시점별 미해제/해제 조회를 제공한다.
  - 시점 이전에 해제되지 않은 기록은 열린 상태로 표시하며 이후 해제 근거는 노출하지 않는다.
  - 테이블이 없으면 NOT_INITIALIZED로 표시한다. 등록된 문제가 없다는 확인 또는
    센서 정상 판단과 동일하지 않다.
  - 코드 수준 정책 참조는 과거 운영 설정 복원이 아니라 현재 실행 코드의 기준이다.

경로를 처음에는 확인하지 못한 경우 unconfirmed로 기록한다. 이후 실제 확인 근거를
확보하면 기존 기록을 해제하고 해당 경로의 새 기록을 별도 ID로 등록할 수 있다.
불확실한 경로를 전체 센서나 전체 측정 항목에 적용하지 않는다.

## 읽기 전용 확인과 검증

```powershell
cd backend
py -m known_sensor_issues --db "C:\path\to\backup.sqlite3" --sensor "sensor 31"
py -m known_sensor_issues --db "C:\path\to\backup.sqlite3" --mode mobile --metric TEMP --active-only
py -m unittest discover -s tests -p test_known_sensor_issues.py -v
py -m unittest discover -s tests -v
```

CLI는 기존 DB만 mode=ro로 열며 등록·해제 명령을 제공하지 않는다. 조회는 하나의
SQLite 스냅샷 안에서 수행한다. 쓰기 트랜잭션을 이미 소유한 호출자의 작업은 보존한다.
등록·해제 주체와 증거는 보호된 서버 내부 자료이므로 공개 게임 응답에 넣지 않는다.

테스트는 임시 SQLite와 모의 측정·관측을 사용한다. 실측·관리자 로그인 또는 OCI 검증은
아직 진행하지 않는다. 이 등록부는 프로젝트 기간 동안 보존할 감사 이력이며 Raw 측정
원본 7일 정리 후보가 아니다.
