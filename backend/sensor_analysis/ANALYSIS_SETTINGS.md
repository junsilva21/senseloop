# 분석 기준 설정 및 버전 관리 (NFR-05)

분석 설정은 `backend/analysis_policy.py`가 관리한다. 기존 승인 초기값은
`backend/analysis_settings.example.json` 및 코드의 기본 설정에 동일하게 정의한다.
환경변수가 없으면 현재 배포와 동일한 초기값이다. JSON 일부 필드만 지정해도 나머지는
기본값이다. Python 프로세스가 시작될 때 한 번 읽으며 변경은 명시적인 재시작을
요구한다. 알 수 없는 필드, 중복 키, 범위/형식 오류는 기본값으로 조용히 대체하지 않는다.

| 설정 | 승인 초기값/운영 기본값 | 적용 |
| --- | ---: | --- |
| direct_delayed_seconds | 300 | Direct 지연 (경계 포함) |
| direct_stale_seconds | 3600 | Direct 장시간 미갱신 (경계 포함) |
| ble_stale_seconds | 3600 | 관측 당시 측정 노후 |
| quality_error_window_seconds | 600 | 지속 오류 승격창 |
| quality_required_samples | 3 | 경로·항목별 승격/회복 독립 표본수 |
| negative_window_seconds | 86400 | 인정 미수신 실제 수행 창 |
| negative_independent_seconds | 21600 | 같은 사용자 독립 수행 간격 |
| comparison_tolerance_seconds | 60 | Direct/Mobile 최근접 비교 허용폭 |
| direct_max_sync_lag_seconds | null | 최신 조회 지연 경계(기존 환경변수 우선) |
| history_interval_seconds | 3600 | Direct/Mobile 수집 주기(초). 이전 설정이 더 짧아도 최소 1시간을 적용한다. |
| map_interval_seconds | 60 | map 수집 워커 기본 주기 |
| reevaluation_interval_seconds | 60 | 재평가 워커 연동 후 사용 |
| raw_retention_days | 7 | Raw 보존 후보 검사 연동 후 사용 |

미수신 독립 반복의 2개 사건 기준은 승인된 판정 그대로 유지한다. 3개 이상 독립성
판정의 의미와 C-07 점검 대기 횟수는 팀 합의 및 Backend 운영 Gate 연동에서 확정한다.
센서별 알려진 문제 설정, 원본 API 전처리 계약, 70/75초 동결 스캔 기준, 현장 공백
48시간, GPS/보상/추천/온도 기준, API 호출 제한은 이 작업에서 변경하지 않는다.
새로운 값의 운영 승인은 별도다.

## 조회/검증

```powershell
cd backend
py -m analysis_policy
py -m analysis_policy --check-db ".\senseloop_dev.sqlite3"
```

설정 파일을 쓰려면 예시를 별도 위치에 복사하고 환경변수로 지정한다.
API 서버와 모든 분석 워커는 동일한 판단 설정을 사용해야 한다.
`--interval-seconds`로 지정한 워커 주기는 설정 기본값보다 우선한다.
기존 `SENSELOOP_DIRECT_MAX_LAG_SECONDS` 환경변수도 파일 기본값보다 우선한다.
실제 적용 주기는 워커 계측 로그, 실제 Direct 조회 지연은 공통 조회의
`direct_max_sync_lag_seconds`로 확인한다.

## 판정 버전과 DB 안전

- 판단 설정 해시(`decision_version`)와 전체 파일 해시(`settings_version`)를 분리한다.
  주기/보존 후보 검사 기본값만 바뀌면 기존 품질 체크포인트 규칙 버전이 바뀌지 않는다.
- 승인 초기 판단 설정에 대해서는 기존 `v2026-11-22`,
  `measurement-quality-2026-11-24` 및 BLE 체크포인트 버전 문자열을 유지한다.
  비기본 판단 설정은 동일 기준 버전과 설정 해시를 결합한다.
- `analysis_policy_binding`은 DB가 최초 바인딩된 판단 설정과 실제 바인딩 시간을
  보존한다. 기존 DB는 기본 판단 설정으로 조회 가능하며 첫 수집/체크포인트 갱신 시
  바인딩한다. 기본값이 승인된 날짜와 실제 DB 바인딩 날짜는 별개다.
- `analysis_policy_settings_revisions`는 쓰기 경로에서 처음 확인한 파일 설정 버전과
  값을 보존한다. 처음 사용 여부를 기록하는 이력이며 실제 CLI별 재시작/배포 시각
  전체를 추적하는 운영 감사 로그는 아니다.
- 공통 내부 조회의 `analysis_policy`에 버전과 설정, 바인딩/최초 사용 정보가 담긴다.
  관리자 기준 문구도 실제 설정에 맞춘다.
- 불일치한 판단 설정으로 기존 DB를 다시 판정하지 않는다. 수집을 시작하기 전에
  오류를 반환하고, 기존 관리자 조회 경로는 명시적인 503을 반환한다.
  기존 자료·체크포인트·게임/미션 데이터는 변경하지 않는다.

## 비기본 판단값 검증은 신규 격리 DB에서만

현재 버전은 운영 DB의 소급 판정/마이그레이션을 제공하지 않는다.
새 판단 설정은 데이터가 없는 **기존 SQLite 파일**에 명시적으로 바인딩해야 한다.
운영 DB 파일이나 데이터가 든 백업본에 `--init-db`를 실행해도 다른 설정으로
덮어쓰지 않는다. 설정 바인딩과 자료를 지우는 우회는 금지한다.
아래는 팀의 로컬 검증용이며, 승인된 운영값을 바꾸는 안내가 아니다.

```powershell
# backend 폴더, 로컬 빈 테스트 DB (운영 경로 사용 금지)
Copy-Item .\analysis_settings.example.json .\analysis_settings.local.json
# local 파일의 판단 기준을 검증하려는 값으로 편집
$env:SENSELOOP_ANALYSIS_SETTINGS = (Resolve-Path .\analysis_settings.local.json).Path
py -c "import sqlite3; sqlite3.connect('isolated_policy_test.sqlite3').close()"
py -m analysis_policy --init-db ".\isolated_policy_test.sqlite3"
py -m analysis_policy --check-db ".\isolated_policy_test.sqlite3"
# 테스트 후 현재 PowerShell 기본값 복원
Remove-Item Env:SENSELOOP_ANALYSIS_SETTINGS
```

모든 분석 PR과 Backend 통합이 끝나기 전에는 비기본 판단 기준을 운영/팀 배포 DB에
적용하지 않는다. 재평가 워커, Raw 보존 후보 검사 및 사유 이력의 실제 설정값 연동은
해당 PR 병합 후 별도 통합 패치로 처리한다. 게임 설정/운영 Gate 변경, 기존 DB 정책
전환, 승인·변경 운영 이력 및 실제 Raw 삭제는 각각의 후속 합의 범위다.

## 테스트

```powershell
py -m unittest discover -s tests -p test_analysis_policy.py -v
py -m unittest discover -s tests -v
```

가짜 history 응답과 임시 SQLite, 별도 설정으로 실행한 로컬 Python 프로세스를
사용한다. 실제 Research 호출 및 OCI 배포를 하지 않는다.
