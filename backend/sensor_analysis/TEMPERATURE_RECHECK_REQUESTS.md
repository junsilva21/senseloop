# 전날 Direct 온도 데이터 정정 재검사 계약

## 데이터 정정 후 날짜별 재검사 요청 계약

데이터/분석 측은 정정한 Direct 자료가 속하는 KST 달력 날짜별로
`temperature_recheck_requests.request_temperature_rechecks(db, days, requested_at=...)`
를 정정과 **동일한 명시적 쓰기 트랜잭션**에서 한 번 호출한다.
`days`는 실제 변경된 `datetime.date`들의 집합이다. 기존 재실행으로 변경이 없으면
빈 집합을 전달하고, Mobile 전용/여전히 무효인 측정은 Direct 날짜에 포함하지 않는다.
기존 소수 초 timestamp 정정 CLI에 연결했다. dry-run의 요청 날짜는 예상치이며 DB에는
남지 않는다. 정정 실패 시 평가 변경과 요청 버전 모두 롤백된다.

| SQLite 테이블 `temperature_dataset_recheck_requests` | 의미 |
|---|---|
| day (TEXT PK) | KST YYYY-MM-DD |
| revision (INTEGER > 0) | 해당 날짜의 정정 요청 버전; 한 정정 트랜잭션에서 한 번 증가 |
| requested_at (TEXT) | 마지막 요청의 UTC 시각, 마이크로초 포함 |

Backend는 `read_temperature_recheck_requests(db) -> dict[date, int]`를
읽기 스냅샷 안에서 활용한다. 테이블이 없으면 빈 dict이며, 없는 날짜 revision은 0으로
취급한다. 발행 모듈의 기존 pending 날짜와 요청 날짜를 합치고, 날짜별 revision을
기존 coverage/규칙 마커에 함께 넣어 동일 revision의 반복 재검사를 방지한다.
마커에 사용한 revision은 실제 평가와 동일 스냅샷에서 읽어야 한다. 후속 정정 revision을
미리 처리한 것으로 표시하지 않는다. 이미 발행된 날짜는 그대로 건너뛰고 기존
checked_at, game_temperature_basis, 기존 마커 스키마를 이 producer가 변경하지 않는다.
요청 행을 소비 측이 삭제하거나 초기화하지 않는다. 발행 직전 쓰기 트랜잭션에서
마커를 다시 비교하여 정정과 검사 결과가 어긋나면 다음 주기에 재검사한다.
기존 `game_temperature_review_requests`의 대기 날짜와 revision은 읽기 전용으로
계속 반영한다. 두 테이블의 revision이 같은 값이어도 새 요청은 별도로 처리한다.

독립 온도 검사는 `python -m temperature_review_worker --db <기존 SQLite 경로>`로
실행한다. 배포 예시의 `senseloop-temperature-review.timer`는 매분 이 명령을 실행하며,
00:30 최초 검사와 03:30 보조 점검은 발행 모듈이 KST 기준으로 처리한다.
이 검사는 연구실 서버를 호출하지 않는다. 수집 직후 발행 검사는 유지하고 두 경로가
같은 마커와 이미 발행된 날짜를 확인한다. 별도 수동 정정은 다음 타이머 검사에도 반영된다.
