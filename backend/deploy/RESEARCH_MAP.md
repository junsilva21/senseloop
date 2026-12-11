# 연구실 map API 동기화 (FR-01, FR-50, NFR-02)

## 범위 및 운영 경계

- 연구실 API v4 API1의 `GET /sensor/api/map/`은 JSON 배열이며 query/API 키가 없다.
  기존 `RESEARCH_BASE_URL`에 경로를 붙인다. 자동 리다이렉트와 요청 내부 재시도는 하지 않는다.
- map은 **팀 전체 60초에 최대 한 번**이다. OCI에서 전용 워커 하나만 시작하며
  기존 Direct/Mobile history 워커와는 별개다. Android, 관리자 요청, 다른 서버/개발 PC에서는
  map을 직접 요청하지 않는다. 운영 DB를 복사한 개발 DB도 같은 외부 호출 한도를 공유하므로
  로컬에서는 아래 모의 테스트와 캐시 읽기만 실행한다.
- 해당 DB에 대한 동일 호스트의 중복 CLI 실행은 OS 파일 잠금으로 거부한다.
  DB 옆 `<DB 파일명>.map-worker.lock`은 실행 중 삭제하지 않는다. 잠금은 프로세스 종료 시
  OS가 해제한다. 별도 서버/다른 DB까지 자동으로 잠그지는 못하므로 팀 단일 운영 주체가 필수다.
- 요청 전 SQLite에 다음 호출 가능 시각을 예약하고 커밋한다. 네트워크 수행 중 공유 DB의
  쓰기 잠금을 잡지 않는다. 성공/실패 모두 응답 처리가 끝난 뒤 최소 설정 간격(기본 60초)을
  기다린다. HTTP 429/503은 유효한 Retry-After(초 또는 HTTP-date)와 기본 간격 중 늦은 시각을
  저장한다. 정상 완료한 예약/재시도 정보는 재시작해도 유지된다.
- 비정상 종료로 응답 결과를 기록하지 못한 요청은 최초 예약의 최소 120초가 지난 뒤
  중단으로 표기하고 발견 시각부터 추가로 설정 간격을 기다린 후 재개한다.
  이전 요청의 정확한 종료 시각이나 기록 전에 받은 Retry-After를 추정하지 않는다.
  운영 서버 시각은 동기화하고, 다른 주체가 동시에 API를 호출하지 않도록 조율한다.
- 새 요청 실패는 기존 캐시 및 마지막 성공 시각을 보존한다. history 수집/센서 판정/
  BLE 체크포인트/게임 점수에는 영향이 없다. map의 `fresh`는 원본 표시 정보이며
  실제 센서 상태·유효 측정·게임 참여 가능 여부를 확정하지 않는다.

## 캐시 데이터 및 내부 읽기 계약

기존 SQLite에 `research_map_state`, `research_map_rows` 두 테이블을 생성한다.
관측/미션/history 테이블은 수정하지 않는다. 항상 34개의 표준 센서 ID를 반환하고
opensrc1~5를 각각 sensor 07/15/31/32/33으로 변환한다. 관리 대상 외 행은 제외한다.

`research_map.read_map_snapshot(db)`는 기존 SQLite 연결을 사용하는 읽기 전용 함수이며
HTTP를 호출하지 않는다. Backend/관리자 연동 시 같은 DB에서 이 함수를 사용한다.

- `status` / `latest_available`: 최근 요청의 결과(NOT_CHECKED, IN_FLIGHT, SUCCESS, FAILED) /
  해당 요청 성공 여부. 이는 실제 측정 시각의 최신성 보증이 아니며 오래된 캐시를 사용하는
  소비자는 `last_success_at` / `next_request_at`으로 자체 동기화 지연 정책을 적용해야 한다.
- `last_attempt_at`, `last_finished_at`, `last_success_at`, `next_request_at`, `error`:
  UTC 시각(없으면 null)과 오류 코드. 중단된 예약에 완료 시각을 만들어 넣지 않는다.
- `sensors[sensor_id][direct|mobile]`: 수집된 적이 없으면 null. 각 경로의 마지막 응답 행,
  출처 센서명, 원본 map 필드, 변환된 UTC 측정 시각, 검증 가능한 좌표(쌍으로 제공),
  원본 fresh 값(확정 bool만), 캐시 저장 시각, 항목 경고를 제공한다.
- `present_in_latest_success`: 그 행이 가장 최근 성공한 응답에 존재했는지 표시한다.
  이후 실패로 현재 확인할 수 없는지와는 별개다. 빠진 센서/경로 값은 삭제하지 않고
  이전 캐시로 남긴다. 빈 배열 역시 성공 응답이지만 센서 고장이나 유효 측정의 증거가 아니다.
- `time`은 API v4의 KST 문자열을 UTC로 정규화한다. 시각 오류/미확정 좌표는 null과 경고로
  표현하고 원값을 보존한다. 동시 응답의 동일 표준 센서·경로에 서로 다른 행이 있으면
  전체 갱신을 보류한다(임의 선택 금지). map 원본 온도·가스 값은 history 전처리 결과가
  아니며 비교·온도 기준·오류 판정의 입력으로 사용하지 않는다.

이번 변경은 map 수집 및 캐시 계약이다. 공개 미션 API/관리자 웹에 데이터를 적용하거나
센서 좌표를 검증 완료로 간주하는 기능은 후속 Backend 연동에서 별도 합의한다.

## OCI 배포 (팀장/배포 담당자만 실행)

최신 main 배포, 기존 DB 백업, API 및 history 워커와 DB 경로/파일 권한 일치,
연구실 API 접근 승인 및 **팀 내 다른 map 호출이 없는 것**을 확인한다.
기존 `senseloop-research-worker.service`는 그대로 유지한다.

`senseloop-map-worker.service.example`의 실행 계정, Python 경로, 작업 디렉터리와 DB 경로를
기존 배포와 맞춰 `/etc/systemd/system/senseloop-map-worker.service`에 등록한다. 예시의
기존 Research 환경 파일을 재사용할 수 있지만 map은 API 키를 전송하지 않는다.

```bash
sudo systemd-analyze verify /etc/systemd/system/senseloop-map-worker.service
sudo systemctl daemon-reload
sudo systemctl enable --now senseloop-map-worker
sudo journalctl -u senseloop-map-worker -n 30 --no-pager
```

기본 60초는 최소 간격이다(요청·저장 소요 시간만큼 시작 간격이 길어질 수 있다).
`--require-existing-db`는 실행 중에도 DB가 없어지면 새 DB를 만들지 않는다.
로그의 status(SUCCESS, FAILED, SKIPPED, DEFERRED 등), nextRequestAt,
receivedRows(고유 센서/경로 행 수), ignoredRows, error를 확인한다.
운영 중 실제 요청을 추가로 발생시키는 `--once` 실행은 하지 않는다.

배포한 backend 디렉터리에서 캐시만 읽어 검사할 수 있다.

```bash
python -m map_sync_worker --db /home/opc/senseloop-data/senseloop.sqlite3 --inspect
```

표준 센서 수 34, 각 경로의 원래 측정 시간 및 좌표, 마지막 성공 시각, 이전 캐시인지와
최근 응답 포함 여부를 검증한다. 실제 응답의 행 수나 좌표 확보 수는 사전에 단정하지 않는다.
동시에 기존 history 수집 및 관리자가 정상 작동하는지도 확인한다.

## 로컬 테스트

```powershell
cd backend
py -m unittest discover -s tests -p test_research_map.py -v
py -m unittest discover -s tests -v
```

테스트는 모의 HTTP와 임시 DB만 사용하며 실제 연구실 API나 OCI의 DB를 변경하지 않는다.


## 관리자 및 미션에서 캐시 사용

관리자는 센서별 마지막 map 확인 시각과 Direct/Mobile 행의 현재·보존 여부를 센서 상세에서 확인한다.
map에 포함된 좌표만으로 접근을 허용하지 않는다. 팀이 확인한 센서 위치 파일을 API 서비스에 설정하고,
확인된 센서별로 map 좌표 사용을 지정한다. 조회 실패와 부분 응답은 history 분석 사유와 별도로 표시한다.
배포 전 연구실에 map/history의 Retry-After 적용 범위를 확인한다.
