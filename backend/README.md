# SenseLoop Backend

## 로컬 실행

Python 3.11 이상이 필요합니다. 저장소 루트에서 PowerShell을 열고 아래 명령을 실행합니다.

```powershell
cd backend
python -m pip install -r requirements.txt

# 처음 실행할 때 등록용 키를 생성합니다.
$env:SENSELOOP_TOKEN_KEY = (python -c "import secrets; print(secrets.token_hex(32))")

python -m uvicorn main:app
```

`SENSELOOP_TOKEN_KEY`는 32자 이상이어야 합니다. 키가 없거나 짧으면 사용자 등록 API가 `503 SERVER_NOT_CONFIGURED`를 반환합니다. 같은 개발 DB를 계속 사용할 때는 기존 키를 재사용하고, 키는 Git에 커밋하지 않습니다.

## 동작 확인

서버를 켜둔 상태에서 다른 PowerShell 창으로 확인합니다.

```powershell
Invoke-RestMethod http://127.0.0.1:8000/health | ConvertTo-Json -Compress
```

예상 응답은 `{"status":"ok"}`입니다.

## 연구실 map 동기화

map은 별도 단일 운영 워커가 60초 이상 간격으로 수집하며 같은 SQLite 캐시를 재사용합니다.
기존 history 워커와 게임 판정은 변경하지 않습니다.
설치·조회·제한·모의 테스트는 [연구실 map 동기화 가이드](deploy/RESEARCH_MAP.md)를 참고하세요.

## 게임 판정 이력

- 완료 제출의 최초 접수 기록을 SQLite 잠금으로 저장할 수 없으면 단일 API 프로세스가
  인증된 세션의 최초 접수 시각과 본문 해시를 보관한다. 다음 쓰기 트랜잭션에서
  만료 판정보다 먼저 저장한다. 최초 기록이 DB에 반영되기 전 API 프로세스가 종료되면
  이 정보는 복구할 수 없다.

- 미션 목록 응답의 `listId`를 시작 요청에 보내면 발급 당시 센서 순위·점수와
  승인/거절 사유를 연결합니다. 예전 앱은 같은 사용자의 최근 발급 목록을 참고하므로
  감사 기록에서 `LATEST_ISSUED`로 표시합니다. 서버는 시작 시점의 Gate를 다시 검사합니다.
- 관리자 로그인 후 `/admin/sensors/{sensorId}/start-history`,
  `/admin/audit/mission-lists/{listId}`에서 목록과 시작 결정을 조회할 수 있습니다.
  승인 결정의 `sessionId`는 GPS 검증·종료·보상 이력으로 이어집니다.
- `/admin/audit/temperature`는 기준일별 발행·실패 사유, 센서별 표본 수,
  Q33·Q67, 표본의 ICE·EARTH·FIRE 분포를 보여줍니다. 실제 지급 속성과 선택에
  사용한 온도 근거는 인증된 관리자 세션 상세에서 확인합니다.
- 센서 상세에서 map 응답과 실제 미션에 사용된 좌표의 버전 이력을 조회할 수
  있습니다. 정적 등록 좌표는 목록 발급 또는 시작 판단에 처음 반영한 시각부터
  기록합니다. GPS 검증은 세션에 고정한 좌표·버전을 사용합니다.

## Direct history 정기 수집 워커 실행 조건

- **동일 `RESEARCH_API_KEY`당 수집 워커 프로세스는 반드시 하나만 실행합니다.** 여러 서버나 컨테이너에서 같은 키를 공유할 때도 전체 배포 기준으로 한 개만 실행합니다.
- 배포 및 재시작 시 기존 수집 워커가 완전히 종료된 것을 확인한 뒤 새 워커를 시작합니다. 정기 워커가 실행 중인 동안에는 같은 키로 `--once` 실행이나 별도의 수동 Direct/Mobile 수집 작업을 동시에 실행하지 않습니다.
- 재시작할 때는 기존 SQLite DB 경로를 재사용해 미완료 구간, 저장된 커서와 HTTP 429·503의 재시도 가능 시각이 이어지도록 합니다.

같은 DB 경로를 사용하는 `direct_sync_worker`, `direct_history_batch`, `direct_history_pipeline`은
`.history-worker.lock` 파일을 공유합니다. 정기 워커가 대기 중이어도 두 번째 수집 명령은 요청 전에 종료됩니다.
프로세스가 종료되면 운영체제가 잠금을 해제하므로 잠금 파일을 직접 삭제하지 마세요.
단일 센서 조회도 DB에 저장된 재시도 대기 시간을 지킵니다.
다른 DB나 다른 서버에서 같은 키를 쓰는 경우와 직접 작성한 HTTP 요청은 이 잠금으로 제어할 수 없습니다.

Direct와 Mobile을 모두 수집할 때는 기존 워커에 `--include-mobile` 옵션을 추가합니다. 두 경로는 하나의 HTTP 클라이언트와 SQLite DB를 공유하여 호출 간격 및 429·503 재시도 대기를 적용합니다. Mobile은 기존 Direct 완료 구간과 별도로 최초 실행 시 최근 7일을 수집하고 이후 매시간 새 구간만 수집합니다.

```powershell
# backend 폴더, Research 환경변수 및 팀 DB 경로 설정 후
py -m direct_sync_worker --db ".\senseloop_dev.sqlite3" --include-mobile
```

기존 명령의 기본 동작은 Direct 수집입니다. 단일 실행 검증은 기존 워커를 종료한 상태에서 위 명령에 `--once`를 추가합니다. Mobile history는 연구실에 저장된 측정 자료이며 SenseLoop의 BLE 현장 검증 또는 미션 완료 근거와 독립입니다.

## 측정 품질 판정 저장 및 관리자 연동

별도 마이그레이션 명령 없이 기존 수집 워커를 같은 SQLite DB로 실행하면 센서·경로별
품질 체크포인트와 활성/해제 이력이 저장됩니다. 배포 전 기존 DB를 백업하고 동일 키의
단일 워커 실행 조건을 지켜 주세요. 관리자 서버는 수집 워커와 동일한 DB 경로를
`SENSELOOP_DB` 환경변수로 사용합니다. 기존 관리자 인증 설정은 그대로 유지합니다.

품질 상태는 완료된 수집창에 대해서만 갱신되며, 실패나 부분 수집만으로 해제되지 않습니다.
상세 규칙·기존 데이터 복원·품질 테이블 보존 조건은
[sensor_analysis/QUALITY.md](sensor_analysis/QUALITY.md)를 참고하세요.

## OCI 배포: 연구실 수집 워커 연결

운영 서버의 API/관리자와 수집 워커는 **같은 SQLite 파일**을 사용해야 합니다.
팀에서 지정한 운영 경로는 `/home/opc/senseloop-data/senseloop.sqlite3`입니다.
기존 API 서버 또는 Android 설정을 변경하지 않고 별도 수집 서비스를 실행합니다.

배포 담당자와 최신 main 배포 여부, 실행 계정/권한, 실제 backend 절대 경로와
Python 실행 파일, 기존 DB 백업, 동일 Research 키의 다른 워커 종료 여부를 확인하세요.
관리자 웹에 목록이 보이는 것만으로 SQLite 파일 및 수집 연결이 확인된 것은 아닙니다.

상세 절차와 systemd 예시는 [OCI 수집 워커 배포 가이드](deploy/README.md)를 참고하세요.

## 관리자 센서 목록 필터·정렬

기존 관리자 인증으로 `/admin/`에서 상태, 재확인 필요도, 활성 사유, 최근 Direct
수집 결과, 최종 미션 완료 기준 현장 공백을 동시에 필터링할 수 있습니다.
조회 완료 후 유효 이력이 없는 경우, 연결 실패·지연, 수집 확인 이력이 없는
경우는 별도 조건입니다. 측정 품질 사유는 Direct/Mobile/현장 BLE 중 활성 사유가
있는 모든 경로를 대상으로 검색합니다.

기본 센서 번호 순 외에 필요도 높은 순, 마지막 Direct 측정 오래된 순/최신 순,
현장 공백 긴 순을 선택할 수 있습니다. 미산출 필요도, 미확인 측정 시각과
완료 이력 없음은 각 정렬의 마지막에 배치하며 동률은 센서 번호 순입니다.
필터·정렬은 기존 관리자 판정 결과에 적용되며 DB와 게임 추천 점수는 변경하지
않습니다. 공백 48시간 이상 및 완료 이력 없음은 별도 조회 조건입니다.
현재 운영 Gate/알려진 문제 설정은 아직 연동되지 않아 별도 필터를 제공하지
않습니다.

## Backend 내부 분석 결과 조회

`analysis_snapshot.read_analysis_snapshot(db)`로 관리자와 같은 센서 상태,
필요도, 활성 사유와 최종 완료 기준 현장 공백을 읽을 수 있습니다.
게임 미션과 관리자 조회는 공통 평가를 사용합니다. 참여 가능 여부는 팀에서 확인한
센서 등록 정보와 Backend의 운영 상태·안전 제한을 적용합니다.
내부 데이터 계약은 [sensor_analysis/ANALYSIS_CONTRACT.md](sensor_analysis/ANALYSIS_CONTRACT.md)를 참고하세요.

## 관리자 로그인과 운영 API

HTTPS로 `/admin/login`에 접속합니다. API 서비스에 `ADMIN_ID`와
`SENSELOOP_ADMIN_PASSWORD_HASH`를 설정하면 세션 로그인 방식이 적용됩니다.
기존 `/admin/`의 센서 상세·필터 화면도 같은 세션으로 확인할 수 있습니다.
로그인 설정을 적용하기 전에는 기존 `/admin/`의 Basic 인증을 사용합니다.

`SENSELOOP_ADMIN_PASSWORD_HASH`는 16바이트 이상의 솔트(16진수)와
PBKDF2-SHA256(600,000회) 결과(16진수)를 `$`로 연결한 값입니다.
backend 폴더에서 아래 명령으로 생성하고 OCI의 API 서비스 비밀 설정에 보관합니다.

```bash
python -c 'from getpass import getpass; from secrets import token_bytes; from admin_auth import hash_password; salt = token_bytes(16); print(salt.hex() + "$" + hash_password(getpass("관리자 비밀번호: "), salt))'
```

세션 만료는 기본 8시간이며 `SENSELOOP_ADMIN_SESSION_SECONDS`에서 초 단위로 설정할 수 있습니다.
관리자 JSON 조회는 `GET /admin/sensors`에 `Accept: application/json`을 보냅니다.
운영 상태 변경과 안전 취소에는 이 응답의 `X-CSRF-Token`을 요청 헤더로 함께 보냅니다.
운영 상태 변경에는 조회한 `operationVersion`을 `expectedVersion`으로 보내야 합니다.
센서 상세에서 현장 검증 이력·운영 변경·안전 취소·상태 변경 이력으로 이동할 수 있습니다.
세션 로그인 환경의 성능 측정은 운영 HTTPS 주소와 `--auth session`을 사용합니다.
[운영 성능 검증 가이드](deploy/OPERATIONAL_PERFORMANCE.md)를 참고하세요.

## 실측 센서 위치와 게임 연동

조교가 안내한 `GET /sensor/api/map/`의 `latitude`와 `longitude`를 설치 좌표로 사용합니다.
[34개 센서 등록 예시](sensor_registry.map.example.json)를 운영 설정 폴더에 복사합니다.
센서 공용 API v4 부록 B에 명시된 5개 장소명을 반영했으며 나머지 29개는 센서 ID로 표시합니다.
예시 파일은 모든 센서의 접근을 꺼 둡니다. [지도 캐시 점검](deploy/RESEARCH_MAP.md#센서-설치-좌표-확인) 후
현장 접근이 가능한 센서만 `accessAllowed`를 `true`로 바꿉니다.

API 서비스의 `SENSELOOP_SENSOR_REGISTRY`에 팀에서 확인한 센서 위치 JSON 파일 경로를 지정합니다.
형식은 `sensorId`, `locationName`, `latitude`, `longitude`를 담은 객체의 배열입니다.
센서 ID는 `sensor 01`부터 `sensor 34`까지 사용합니다.
등록하지 않았거나 좌표를 확보하지 못한 센서는 목록에 참여 불가로 표시합니다.
위치 파일을 지정하기 전에는 개발용 미션 목록이 나옵니다.

현장 접근을 확인한 센서의 두 좌표를 `null`로 두고 `useMapCoordinates: true`를 지정하면
같은 SQLite에 저장된 map 좌표를 사용할 수 있습니다. 팀 확인 좌표를 넣은 센서에는 그 좌표를 우선 적용합니다.
지도 좌표를 사용하는 경우 최근 성공 응답에서 빠졌거나 Direct와 Mobile의 위치가 서로 다르면 새 미션을 열지 않습니다.
`accessAllowed: false`는 좌표가 있어도 시작을 차단합니다. 이미 시작한 세션은 시작 응답의 좌표로 검증합니다.
map 캐시의 조회 상태는 history의 최신 확인 및 센서 이상 판정과 구분해 관리자 화면에 표시합니다.

독립 분석 워커를 쓸 때는 수집 워커에 `--external-analysis`를 설정합니다.
분석 워커는 센서 판정·운영 이력을 기록하고 수집 워커는 KST 전날 Direct 온도 자료를 검사합니다. 완결성과 표본 조건을 만족한 기준은
새 세션에 고정되며, 서버는 기준 유효 기간과 최신 기준일을 조회해 적용합니다.
연구실 업로드 상태 보고는 Android가 수행한 업로드의 상태만 보관합니다.


### 미션 완료 후 재참여

일반 미션과 GHOST 미션 모두 최종 보상 확정 시각부터 같은 사용자가 같은 센서에 다시 참여하기까지 30분을 적용한다.
미션 목록의 `cooldownRemainingMs`가 0이 되는 시각은 보상 응답의 `cooldownUntil`과 같다.
다른 참여 제한이 없으면 정확히 30분 후부터 새 미션을 시작할 수 있다.
이미 저장된 완료 기록은 해당 기록의 `cooldown_until`을 적용한다.
GPS 대기 만료는 별도로 5분을 적용하며, 같은 사용자의 독립 BLE 미수신 집계는 기존 6시간 간격을 적용한다.
