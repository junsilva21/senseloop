# OCI 연구실 수집 워커 배포

이 문서는 배포 권한이 있는 담당자가 서버에서 실행하는 운영 가이드다.
Windows 개발 PC에서 아래 Linux 명령을 실행하는 것이 아니다.

## 1. 배포 전 확인

- 최신 main의 backend 코드와 Python 3.11 이상 환경을 서버에 배포한다.
  기존 API 서비스 코드/배포 방식은 Backend 담당자와 합의한다.
- 기존 API 서비스의 `SENSELOOP_DB`가
  `/home/opc/senseloop-data/senseloop.sqlite3`를 가리키는지 확인한다.
  환경변수 전체를 PR/로그/채팅에 복사하지 않는다.
- DB와 부모 디렉터리에 API 및 워커 실행 계정의 필요한 접근 권한이 있는지 확인한다.
  서로 다른 실행 계정이라면 배포 담당자가 공유 권한을 검토한다.
- DB는 배포 담당자가 SQLite 온라인 백업 방식으로 백업한다.
  DB 파일이 없다면 경로와 API DB 초기화 상태를 확인한다. 임의로 빈 DB를 만들지 않는다.
- 실제 연구실 API 주소, 승인된 API 키 및 OCI에서 연구실 API로 접근 가능한지 확인한다.
  Research API는 SenseLoop 공개 서버 주소/관리자 계정과 별개다.
- 동일 API 키를 사용하는 워커는 모든 서버와 개발 PC를 통틀어 하나만 실행한다.
  기존 워커가 완전히 종료된 뒤에만 새 워커 또는 일회성 수집을 실행한다.

### 연구실 API 운영 조건

- 최신값 `GET /sensor/api/map/`이 필요한 작업은 팀 전체에서 60초에 한 번 이하로
  요청하고 저장한 결과를 재사용한다. 센서가 약 10초마다 측정값을 전송하는 주기와는 별개다.
- 과거 데이터 `GET /sensor/api/history`는 팀 키당 분당 최대 30회다. 요청을 센서 1대,
  최대 7일, 최대 5,000행으로 나누고 `next_cursor`로 이어받는다.
  같은 워커가 모든 센서와 페이지에 최소 5초 간격을 적용한다(분당 최대 12회).
  HTTP 429/503은 `Retry-After`를 따른다. HTTP 401/403, 그 밖의 5xx, 연결 장애 또는
  응답 전송 중단 시 같은 키를 쓰는 Direct·Mobile 수집을 멈추고 최소 한 시간 대기한다. 더 긴
  `Retry-After`가 있으면 그 시각을 우선한다. 대기는 같은 SQLite를 열면 재시작 후에도 유지된다.
  완료 구간은 SQLite에 보존하고 새 구간과 미완료 페이지를 이어서 수집한다.
- 연구실 서버는 원칙적으로 24시간 운영된다. KST 03시 DB 백업 때에도 서비스는 유지되며,
  업데이트 시 약 30초의 응답 중단이 있을 수 있다. KST 07시경 센서 재부팅에 따른
  2~3분 Direct 공백만으로 센서 이상을 판정하지 않는다.
  조회 지연과 확인된 측정 공백을 분리하며, 서버 중단 중 누락된 Direct를 보간하지 않는다.
  접속 문제가 생기면 발생 시각(KST), 요청 주소, 오류 화면 또는 메시지를 남긴다.
- 연구실 데이터를 변경하는 `/sensor/sensing/`은 시험 전에도 연구실과 협의한다.
  승인된 지연 전송은 원래 측정 시각을 `time`에 유지하고 오래된 기록부터 보낸다.

## 2. 비밀값 설정

서버에서 배포 담당자가 `/etc/senseloop/research-worker.env`를 생성한다.
service 관리자만 읽을 수 있도록 root 소유 및 0600 권한으로 유지한다.

```bash
sudo install -d -m 0750 /etc/senseloop
sudoedit /etc/senseloop/research-worker.env
sudo chown root:root /etc/senseloop/research-worker.env
sudo chmod 600 /etc/senseloop/research-worker.env
```

파일 내용의 형식(실제 값은 승인된 별도 경로로 전달):

```ini
RESEARCH_BASE_URL=<연구실 API의 실제 기본 URL>
RESEARCH_API_KEY=<승인된 연구실 API 키>
```

`RESEARCH_BASE_URL`에는 `/sensor/api/history`를 붙이지 않는다.
키를 명령 인자, Git, README, PR 또는 일반 로그에 기록하지 않는다.
API 주소와 전송 방식은 연구실의 승인된 운영 설정을 확인한다.

## 3. 독립 systemd 서비스 등록

`senseloop-research-worker.service.example`을 참고해 두 절대 경로와
실행 계정(`opc` 예시)을 실제 배포 구성에 맞춘다.
DB 경로는 기존 API 서비스와 반드시 일치시킨다.

배포 담당자가 예시 파일을 `/etc/systemd/system/senseloop-research-worker.service`
위치에 복사하고 수정한 후 아래를 실행한다.

```bash
sudo systemd-analyze verify /etc/systemd/system/senseloop-research-worker.service
sudo systemctl daemon-reload
sudo systemctl enable --now senseloop-research-worker
sudo systemctl status senseloop-research-worker --no-pager
sudo journalctl -u senseloop-research-worker -n 50 --no-pager
```

기본은 Direct만 수집한다. 일회성 수집은 기존 서비스가 완전히 종료된 상태에서
같은 DB, 같은 Research 환경변수, 같은 Python으로 `--once`를 붙여 실행한다.
처음 수집하는 모드는 최근 7일을 한 구간으로 요청한다. 이력이 있다면 마지막 구간 끝부터
매시간 새 구간만 추가한다. 이전 서비스 설정에 300초가 남아 있어도 최소 3,600초로 실행한다.
밀린 구간은 저장된 페이지가 없을 때만 최대 7일까지 합친다. 일부라도 저장한 구간은
같은 센서와 시작·종료 시각을 유지하고 저장한 커서로 이어받는다.
연결 실패 시 남은 센서와 다른 모드의 요청도 멈추고 공용 DB에 1시간 대기를 기록한다.
정기 워커와 단일 센서·배치 수동 조회는 같은 SQLite 경로의 `.history-worker.lock`을 공유한다.
워커의 대기 시간에도 잠금을 유지한다. 중복 실행 오류가 나면 기존 프로세스와 DB 경로를 확인한다.
프로세스 종료 시 잠금이 해제되므로 파일을 직접 지우지 않는다. 분석·지도 워커의 잠금은 각각 독립적이다.
접속 차단이 의심되면 워커를 중지하고 연구실과 복구를 확인한 뒤 재개한다.
최근 측정 시각은 마지막으로 확인한 구간까지의 결과이며 분석 워커는 별도로 실행된다.

`--require-existing-db`는 경로 오류로 새 DB를 만드는 실수를 방지한다.
시작 시 기존 파일의 열기/SQLite 여부를 검사하고, 이후 정기 주기, Direct/Mobile
수집, 페이지·커서 저장, 실패 기록 및 분석 결과 저장에서 DB를 열 때에도 SQLite
URI의 `mode=rw`를 적용한다. 실행 중 DB 파일이 사라져 다시 열 수 없으면
새 파일을 생성하지 않고 워커가 종료되며 오류는 journalctl에서 확인할 수 있다.
systemd는 현재 설정상 60초 뒤 재시작을 시도하므로, 경로/권한을 바로잡기 전에는
서비스를 중지하고 원인을 확인한다. API의 DB 설정과 같은 파일임을 자동 보장하거나
모든 권한/중복 워커 여부를 확인하는 기능은 아니다. DB 이동·교체 중에는
API와 워커를 안전하게 정지하는 등 배포 담당자와 작업을 조율한다.

## 4. 운영 검증

- API 담당자가 공개 `/health`에서 정상 응답을 확인한다.
- 워커 로그의 `complete`, `failedSensors`, `failureReasons`,
  `deferredSensors`, `retryAt`을 확인한다. HTTP 429/503이면 저장된
  재시도 시각과 커서를 유지한다. 중복 실행으로 재시도를 강제하지 않는다.
- 관리자 웹에 로그인하여 최근 Direct 측정 시각(KST)이 실제로 채워지고
  센서 상세의 최근 성공 시각과 그래프가 표시되는지 확인한다.
  조회 완료와 유효 측정 없음은 별개이며 34대 모두에 유효값을 보장하지 않는다.
- 이후 Backend와 합의한 시점에 같은 워커의 ExecStart에 `--include-mobile`을
  추가하고 daemon-reload 및 restart한다. 별도의 Mobile 워커는 만들지 않는다.
- 등록 서비스의 자동 시작 여부는 `systemctl is-enabled senseloop-research-worker`로
  확인한다. 실제 재부팅 시험은 서비스 담당자와 시간을 합의한 후 진행한다.

## 5. 장애 확인

| 로그/화면 | 확인할 사항 |
|---|---|
| Existing SQLite database required | API DB 경로와 실제 파일 존재 여부 |
| Cannot open the existing SQLite database | SQLite 파일 및 접근 권한 |
| HTTP 401/403 | 수집을 중지하고 연구실 API 주소·키·접근 허용 여부 확인 |
| HISTORY_DEFERRED | 공통 대기로 해당 센서의 Direct 조회가 보류됨. 직전 성공 시각과 확정 사유를 유지하며 같은 종료 시각 또는 이후 구간을 확인하면 보류 해제 |
| HTTP 429/503 | 재시도 시각과 중복 워커 유무 |
| HTTP 500/502/504 등 | 서버 또는 게이트웨이 장애, 마지막 저장 커서와 다음 재시도 시각 |
| HISTORY_CONNECTION_FAILED | OCI에서 연구실 서버까지 네트워크 연결 |
| INVALID_HISTORY_RESPONSE | 실제 연구실 응답과 API 명세 |
| 수집 완료인데 관리자에 값이 없음 | 서버·워커 DB 경로 일치, 유효 측정 유무, 최신 코드 |

문제가 있으면 수집 서비스만 중지한다:
`sudo systemctl stop senseloop-research-worker`.
자동 재시작까지 중지하려면 배포 담당자가 `sudo systemctl disable --now senseloop-research-worker`를 사용한다.
DB 삭제나 초기화, API 서비스 중단으로 해결하지 않는다.

## 네트워크 장애 중 실기기 서버 확인

연구실 접속 장애가 의심될 때는 history·map 워커의 자동 수집을 중지한 상태에서 확인한다.
외부에서 SenseLoop에 접속하는 경로와 OCI에서 연구실로 나가는 경로를 각각 검사한다.
아래 조회는 서비스 재시작이나 history 수집, Mobile 전송을 하지 않는다.

```bash
git rev-parse --short HEAD
systemctl show -p Id -p LoadState -p ActiveState senseloop-{backend,analysis-worker,research-worker,map-worker}.service
curl -sS --max-time 8 http://127.0.0.1:8000/health
```

연구실과 협의한 연결 점검은 OCI와 별도 네트워크에서 각각 한 번만 실행한다.
`RESEARCH_BASE_URL`은 승인된 기본 주소로 지정한다. API 키를 포함하거나 전체 환경 설정을 출력하지 않는다.

```bash
date -Is
curl -sS --connect-timeout 5 --max-time 15 --retry 0 -o /dev/null -w 'dashboard HTTP %{http_code} (%{time_total}s)\n' "${RESEARCH_BASE_URL:?}/sensor/dashboard/"
```

대시보드 응답만으로 키 인증이나 수집 성공을 확정할 수 없다. 시간 초과 시 반복 조회를 피하고
점검 시각과 네트워크별 결과를 연구실과 대조한다. 연결·접근 허용이 확인된 후에만 기존 DB로
단일 수집 워커를 재개하고 실제 구간 완료, 저장된 커서, 관리자 최신 시각을 확인한다.

`oci_field_test.py`는 최초 분석 워커 분리용이다. 이미 분리한 서버에서 다시 실행하지 않는다.
후속 배포는 진행 중인 세션과 미확정 보상을 확인하고 DB 온라인 백업 후 기존 서비스 구성을
유지한다. 외부 연결이 복구되기 전에는 API·분석만 갱신하고 기존 수집 중지 상태를 보존한다.

메인 SQLite 잠금으로 완료 접수를 기록하지 못하면 API는 같은 데이터 디렉터리의
`senseloop.sqlite3.receipts/pending.sqlite3`에 접수 시각과 해시를 저장한다. API 계정에
이 디렉터리를 생성하고 쓸 권한이 필요하다. 재시작과 코드 배포 중에도 같은 경로를 사용한다.
DB를 복원할 때는 API를 중지한 상태의 동일 시점 메인 DB와 접수 저널을 함께 복원한다.

## 현장 BLE 체크포인트 운영 확인

최신 워커는 Direct/Mobile 수집 주기 시작 전 같은 SQLite에 BLE 판정 체크포인트도
갱신한다. 별도 서비스나 Research API 호출은 필요 없다. 기존 API/워커의 DB 경로를
일치시키고, 최초 갱신 전에는 관리자 원본 재생 안내가 나오며 이후에는 반영 시각이
표시되는지 확인한다. stderr/journal에서 `Field BLE checkpoint: imported=...` 및
`Field BLE checkpoint deferred: database busy` 로그를 확인한다.
`Field BLE checkpoint unavailable [VERSION_MISMATCH]` 등 체크포인트 자체 오류 시
기존 BLE 데이터는 보존되고 Direct/Mobile 수집은 계속된다. 관리자에는 BLE 판정 보류가
표시되며, 기존 Direct 수집 상태는 확인할 수 있다. 운영 DB의 규칙 버전 문자열 변경이나
체크포인트 삭제로 우회하지 않는다. 마이그레이션은 배포 담당자와 별도 협의한다.

실제 OCI에서 수집과 조회가 동시에 발생할 때 목록/상세 응답시간, HTTP 실패,
DB 잠금, 갱신 지연을 확인한다. 로컬 측정과 재현 방법 및 Raw 보존 주의사항은
[현장 BLE 체크포인트 가이드](../sensor_analysis/BLE_CHECKPOINT.md)를 참고한다.

## 운영 성능 측정

수집 주기와 BLE 재생 범위, 관리자 GET 응답 시간의 실제 OCI 측정 및 결과 집계는
[운영 성능 검증 가이드](OPERATIONAL_PERFORMANCE.md)를 참고한다.
