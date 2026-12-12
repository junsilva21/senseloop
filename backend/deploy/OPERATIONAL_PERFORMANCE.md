# OCI 운영 성능 검증: Research 수집, BLE 체크포인트, 관리자 조회

배포 담당자가 최신 main을 기존 API/단일 수집 워커에 배포한 뒤 사용한다.
기존 DB, 서비스, Research API 키, --require-existing-db, 5분 주기 및
Direct/Mobile 설정은 그대로 유지한다. 성능 측정 때문에 두 번째 워커를 띄우거나
운영 DB의 버전을 고의로 바꾸거나 시험 관측을 삽입하지 않는다.

## 1. 수집 워커 로그

워커는 수집 주기마다 stderr/journal에 `SenseLoop perf `로 시작하는 버전 1 JSON 한 줄을
남긴다. 기존 stdout의 수집 결과 JSON, 오류 로그, 종료 코드, 커서와 쿨다운 동작은 유지한다.
원본 관측/사용자 ID/세션 ID/관리자 응답 본문이나 인증 값은 새 로그에 기록하지 않는다.

| 항목 | 의미 |
|---|---|
| runId, cycle | 한 실행 프로세스와 주기 순서 (재시작하면 runId 변경) |
| startedAt, finishedAt | UTC 서버 벽시계 시각; 다른 서버 로그와 비교 |
| elapsedMs | BLE 갱신·Research 수집·분석 이력과 온도 기준 갱신·결과 출력에 소요된 monotonic 시간 |
| intervalSeconds, cycleStartIntervalMs, overrunMs | 설정 목표 주기, 동일 실행 내 실제 주기 시작 간격, 목표 초과 소요 시간 |
| ble.elapsedMs, ble.status | 체크포인트 갱신 시도 소요 시간 및 결과 (실패/동시 갱신 건너뜀도 구분) |
| cutoffAt, publicationAt | 분석 기준 시각 및 DB 커밋 성공 직후 서버 시각 |
| imported, rebuiltSensors | 새로 반영한 관측 건수와 재생한 센서 수 |
| replayedInputs, maxReplayedInputsPerSensor, replayedBySensor | 해당 주기에 재생한 축약 근거 합계, 최댓값 및 공개 센서 ID별 재생 수 |
| bootstrap | 최초 전체 재생 여부 |
| observedToPublishMinMs / MaxMs | 새로 반영된 관측의 실제 현장 관측 시각부터 게시까지의 최소/최대 시간 (없거나 시계 역전이면 null) |
| direct / mobile | 각 모드 단계의 시작·완료·소요 시간 및 결과 |
| batches | 각 수집창 처리 호출의 시작·완료·경과 시간, 완료/실패/보류 수, 재시도 시각 |

**주의:** 이 버전의 observations 테이블에는 서버 영속 저장 시각을 따로 기록하지 않는다.
observedToPublish는 단말 관측→체크포인트 게시 시간이며, 단말 시계 오차, 오프라인 큐,
전송 지연 및 오래된 초기/지연 관측까지 포함한다. 서버 저장→게시 지연이라고 부르거나
0으로 대체하지 않는다. 최초 bootstrap은 정상 증분 통계와 분리한다. 정확한 서버 저장 후
반영 지연은 기록 계약 및 마이그레이션을 Backend와 합의한 다음 별도 측정한다.
cutoffAt은 실제 게시 완료 시각도 아니다.

mode 단계 시작은 수집 작업 확인/예약까지 포함하며, batches의 시작은 실제 수집 함수
호출 시각이다. 이미 완료된 창, API 쿨다운, 일부 센서만 처리한 경우가 있을 수 있어
resultSensors는 HTTP 요청 건수가 아니라 수집 결과 레코드 수다. no_jobs, disabled,
deferred_by_direct, rate_limited와 error는 정상 수집 완료와 구분한다.
Direct의 429/503으로 Mobile이 보류되면 Mobile 실행 시간이나 시작 시각을 만들어 내지 않는다.
공유 DB 오류 등은 기존과 같이 실패한다.

## 2. 운영 관리자 응답 시간 측정

팀장이 기존 API의 정확한 접속 origin을 확인한다. 가능하면 OCI 내부의 실제
loopback API 주소/포트(아래 8000은 예시)를 사용한다. 외부 HTTPS를 사용하는 경우에는
인증서가 검증되는 실제 origin으로 바꾼다. HTTPS 검증을 끄거나 외부 평문 HTTP로
관리자 인증을 보내지 않는다. 리다이렉트는 따라가지 않는다.

서버에서 배포된 backend 작업 디렉터리, 기존 Python 환경으로 실행한다.
아래 예시는 15초 간격으로 목록과 선택한 센서 상세를 순차 조회하는 80회 루프:
약 20분의 검증 구간이다. 일정은 실제 응답 지연에 따라 길어질 수 있다.
인증은 현재 쉘에 ADMIN_ID/ADMIN_PASSWORD가 설정돼 있으면 사용하고,
아니면 가려진 입력으로 요청한다. 인증 값은 명령행/리포트에 넣지 않는다.

```bash
umask 077
STAMP=$(date -u +%Y%m%dT%H%M%SZ)
ADMIN_LOG="$HOME/senseloop-admin-perf-$STAMP.jsonl"
WORKER_LOG="$HOME/senseloop-worker-perf-$STAMP.log"
SUMMARY="$HOME/senseloop-perf-summary-$STAMP.json"

python -m benchmarks.operational_performance probe \
  --base-url http://127.0.0.1:8000 --sensor 'sensor 01' \
  --rounds 80 --interval-seconds 15 --output "$ADMIN_LOG"

sudo journalctl -u senseloop-research-worker --since '30 minutes ago' \
  --no-pager -o cat > "$WORKER_LOG"

python -m benchmarks.operational_performance summarize \
  --worker-log "$WORKER_LOG" --admin-log "$ADMIN_LOG" > "$SUMMARY"
```

관리자 세션 로그인을 적용한 배포에서는 `--base-url`에 인증서를 검증할 수 있는 운영
HTTPS 주소를 지정하고 `--auth session`을 추가한다. 실행 시작 때 로그인 폼으로 세션을
발급받고, 이후 측정 구간에서는 그 세션으로 기존 두 GET을 호출한다.

- 관리자 응답 본문과 로그인 쿠키는 파일에
  저장하지 않으며, 측정 상태/소요 시간/대상 센서만 기록한다. 인증 실패 또는
  리다이렉트 시 반복 조회를 종료한다. 파일명 충돌 시 덮어쓰지 않는다.
- 스크립트는 1~240회, 10초 이상의 요청 쌍 간격, 1~30초의 네트워크 타임아웃을
  허용한다. 동시 대량 요청이 아니며, 200이어도 관리자 페이지가 아니면 실패로 센다.
  발생한 실패가 있으면 probe 종료 코드 1로 반환되며 기록된 JSONL은 보존한다.
- journal 조회 시간 범위는 실제 probe 시작/종료와 그 전후 한 주기를 충분히 포함해야 한다.
  긴 수집 주기로 30분보다 오래 걸렸으면 --since / --until 범위를 조정한다.
  journal의 다른 메시지와 인증 정보가 포함될 가능성이 있으므로 외부에 원본 로그를
  그대로 공유하지 않고 검토한 요약만 공유한다.
- 조회 시간은 GET 시작부터 응답 본문 수신 및 페이지 확인까지다. 서버 내부 함수
  실행 시간과는 다르며, 원격 HTTPS 이용 시 네트워크 시간도 포함한다.

## 3. 결과 해석·공유

summary의 workerRuns는 프로세스별로 구분하고, 중간 기록 누락 수와 주기
실패/초과 횟수도 표시한다. 최초 배포/재시작 경계를 연결해 실제 시작 간격을
추정하지 않는다. phaseStartInterval은 동일 프로세스의 연속 기록된 두 주기에서
해당 단계가 실행됐을 때, firstBatchStartInterval은 실제 수집 호출이 있었을 때만 집계한다.
쿨다운 반환 또한 수집 함수 호출이므로 네트워크 개별 요청 시작 간격이라는 뜻이 아니다.

관리자 all과 byWorkerOverlap에 정상 HTTP 응답 중앙값/p95/최대, 성공 표본 수,
전체 요청/실패 수와 HTTP 상태/오류 유형을 제공한다. nearest-rank p95이며
표본이 적으면 안정적인 추정으로 해석하지 않는다. worker와 probe는 같은 OCI의
동기화된 시계를 사용해야 한다.

- during_logged_cycle: 기록된 worker 주기의 시작~완료에 요청 구간이 겹침.
- between_logged_cycles: 같은 run에서 연속 기록된 두 주기의 종료~시작 사이.
  다른 서버/API의 무부하가 보장된다는 뜻은 아니다.
- unmatched: 로그 범위 밖, 재시작/누락 사이 또는 시각 불명. 유휴 성능에 합산 금지.

보고 시 다음을 함께 남긴다.

| 항목 | 실제 OCI 측정 결과 |
|---|---|
| 배포 커밋 / 측정 구간 UTC 또는 KST / 대상 센서 | |
| Direct / Mobile 활성화 및 목표 주기 | |
| 주기 시작 간격 중앙값/p95/최대, 목표 초과 횟수 | |
| Direct/Mobile 단계 및 첫 수집 호출 시작 간격 | |
| BLE 초기/증분 갱신 시간, 갱신 오류/보류 | |
| 연속 유입 센서의 최대 재생 근거 수·갱신 시간·다음 수집 시작 지연 | |
| 목록/상세 전체 및 수집 중 응답 중앙값/p95/최대, 실패 수 | |
| BLE 관측→게시 시간 (서버 저장→게시 아님) | |
| SQLite 경합, 수집 실패/커서 재개, 관리자 표시 | |

새 관측이 연속 유입된 경우 journal 원본 JSON의 cycle, ble.replayedInputs,
ble.replayedBySensor, ble.maxReplayedInputsPerSensor, ble.elapsedMs, direct.startOffsetMs 및
다음 cycleStartIntervalMs를 주기 순서로 비교한다. 센서 ID별 재생 수로 동일 센서를
추적하며 해당 센서에서 어떤 품질 상태가 변경됐는지는 관리자/운영 근거를 별도로 확인한다.
실기기 관측이 없다면 의도적인 운영 자료 삽입 대신 별도 개발 DB와
기존 가상 BLE 벤치마크를 사용한다. 실제 OCI 성능 목표/합격 여부는 측정 후 팀과 합의한다.

## 4. 로컬 검증

```powershell
py -m unittest discover -s tests -p test_operational_performance.py -v
py -m unittest discover -s tests -v
```

모의 Research 응답 및 임시 SQLite로 연속 수집, BLE 장애 격리, 집계, 인증 실패,
쿨다운과 로그 형식 보존을 확인한다. OCI 운영 데이터를 수정하지 않는다.
