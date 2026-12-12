# Raw 보존 대상 검사 및 정리 (NFR-07)

## 읽기 전용 점검 명령

`raw_retention_audit.py`는 임시/백업 SQLite의 Raw 보존 현황을 읽어 집계하는
Dry-run 도구다. `DELETE`, 원본 변경, 마이그레이션, VACUUM, 외부 API 호출,
워커 등록은 하지 않는다. 출력은 항상 `dry_run=true`, `deletion_allowed=false`이며
`REVIEW_CANDIDATE`는 **검토 후보**일 뿐 실제 삭제 가능 판정이 아니다.

정리 명령은 아래의 커서·분석·관측 보호 조건을 별도로 검증한다.

- history 원본 페이지를 제거하면 현재 커서 완결성 확인, 최근 측정/전날 온도 데이터셋,
  이후 품질 재생 및 시각 정정의 원본 참조가 깨질 수 있다. 메타데이터/원본 보존 대체
  계약을 검증해야 한다. 일부 페이지 또는 마지막 페이지 삭제를 승인하지 않는다.
- BLE 체크포인트 가져오기 여부만으로 Raw 삭제가 안전해지지 않는다. 개별 관측의
  서버 최초 저장 시각, 멱등 키/본문 일치 검증, 지연 업로드 수용, 미션 근거·보상 복구 및
  감사 요구를 먼저 합의한다. 관측/측정 시각을 저장 시각으로 대체하지 않는다.
- 기본 Raw 7일은 완료 제출 유예/사후 관측 수용 7일과 별개다. 경계, 지연 수집,
  운영 백업/복원 및 배포 검증은 정리 명령을 운영 DB에서 실행하기 전에 확인한다.

## 실제 정리

`raw_retention_cleanup.py`는 기존 SQLite에서 보존 조건을 충족한 Raw를 읽고,
`--apply`를 준 경우 해당 원문을 요약으로 교체한다. 기본 실행은 읽기 전용이다.
첨부 자료의 핵심기능1 NFR-07, 핵심기능3 NFR-17과 TC-94를 기준으로 한다.

```powershell
cd backend
py -m raw_retention_cleanup --db "C:\path\to\backup.sqlite3" --days 7
py -m raw_retention_cleanup --db "C:\path\to\backup.sqlite3" --days 7 --apply
```

- Direct와 Mobile의 오래된 완결창은 페이지 번호, 커서, 평가 fingerprint를 남긴다.
  측정 그래프, 전날 KST 온도 데이터셋, 품질 재생과 시각 정정은 기존 전처리 평가를 참조한다.
  최근 24시간, 전날 KST, 미완료, 늦게 수집된 창과 시각 오류 원본은 보존한다.
- BLE는 관측·수신·검증·저장·세션 종료 시각이 확인되고 경계를 넘긴 관측만 대상이다.
  적격 ACTIVE 관측은 호환 품질 체크포인트와 정규화 입력을 확인한다.
  원문 재수신은 해시로 대조하고, 사유·측정 요약·시각·확정 보상·감사 참조는 남긴다.
  진행 중이거나 저장·종료 시각 또는 반영 근거를 확인할 수 없는 관측은 보존한다.
- `--limit`는 실행당 최대 완결창 수와 최대 관측 수를 정한다. 기본은 각각 100개다.
  각 실행은 단일 트랜잭션이며 중간 오류 시 변경 전체가 롤백된다.
  결과의 바이트는 교체 전 payload 크기이며 파일 크기와 차이가 있을 수 있다.
- 운영 적용 전에 새 코드로 읽을 수 있는 SQLite 온라인 백업본에서 먼저 확인한다.
  적용 후 구버전 코드로 되돌릴 때는 정리 직전 백업을 사용한다.

## 실행 방법

DB 백업본(팀에서 승인한 SQLite 온라인 백업/테스트 DB)에서 실행한다.
운영 DB 파일을 실행 중 단순 복사해 불완전한 WAL 상태를 검사하지 않는다.
읽기 트랜잭션이 길어질 수 있으므로 운영 중 긴 검사를 반복 실행하지 않는다.

```powershell
cd backend
py -m raw_retention_audit --db "C:\path\to\backup.sqlite3" --days 7
```

CLI는 존재하는 SQLite를 `mode=ro`와 query_only로 열며 잘못된 경로에 새 DB를
생성하지 않는다. 기본 7일(검사용 1~365일 설정 가능)이며 --apply 등 삭제 옵션은
없다. 시간 비교는 UTC aware datetime 기준이다. 조회 구간 종료/완료 확인 시각 또는
BLE 관측/최종 완료 시각이 정확히 보존 경계이면 유지한다. 점검 시각은 읽기
스냅샷을 설정한 뒤 선택한다.

## 결과 해석

- history.by_mode: Direct/Mobile/unknown별 분류 사유, window·page·JSON 배열 원소 수,
  읽을 수 없는 페이지 수, 저장 JSON payload 바이트. age_by_window_end는 **요청 구간
  종료 시각** 기준 별도 연령 집계이며 실제 각 행의 측정/수신 시각이라는 뜻이 아니다.
- BLE.by_reason: 관측 행 수와 JSON payload 바이트. age_by_observed_at는 단말 관측
  시각을 기준으로 분류하며 서버 저장 시각이 아니다.
- 바이트는 SQLite의 CAST(... AS BLOB)으로 구한 payload 텍스트 크기이다. 실제
  SQLite 파일 크기/인덱스/축약 근거/WAL 사용량 또는 삭제로 회수할 공간이 아니다.
- NOT_AVAILABLE: 필요한 원본 테이블/컬럼이 아직 없음. 0건 수집 성공과 구분한다.
- UNKNOWN/UNCONFIRMED 계열: 원천 계약/시간/근거가 불확실하여 검토 후보로 분류하지 않음.
  읽을 수 없는 JSON의 실제 측정 행 수는 확인 불가이며 known_raw_rows에 포함하지 않는다.
  JSON 배열 원소가 객체인지도 후보 검토 시 추가 확인한다.
- protected_tables: 기존 평가/커서/온도/게임/운영 등 제외 테이블 목록. 모든 다른
  테이블은 범위 밖이며 audit는 명시된 두 Raw 테이블조차 변경하지 않는다.

### history 검토 후보 조건

1. 표준 센서·모드·조회 구간이 저장 window와 일치.
2. 구간 종료 및 완료 확인이 cutoff보다 이전. 미완료/최근/늦은 수집 보존.
3. 최근 24시간과 KST 전날 범위를 보존 기간 설정과 별도로 보호.
4. 1부터 이어지는 페이지 번호, 마지막 null 커서, 중복 없는 중간 커서 및 읽을 수
   있는 JSON 객체 배열 확인.
5. 최신 호환 품질 체크포인트 메타데이터, bootstrap 완결 상태, 각 raw fingerprint의
   기존 평가 및 품질 반영 ledger 확인. 시각/입력 오류 등 불확실 기록은 보존.
6. 위 조건은 품질 체크포인트 완전성/모든 관련 소비자 안전성을 보증하는 검사가 아니다.

### BLE 검토 후보 조건

1. 원본 관측 시각과 세션 최종 완료 시각이 모두 cutoff보다 이전이며 실제 COMPLETED.
2. 서버 ACTIVE_QUALIFIED, target/phase/센서 일치, 제외 사유 없음.
3. 호환 BLE 체크포인트 및 같은 session/event의 가져온 축약 행·관측 시각 연결 확인.
4. 나머지 상태/시간 불확실/미반영/장애 관측은 보존.
5. 현재 저장 시각, 미션 검증 재현 및 멱등 원본문 보존 문제는 별도 해결 필요.

보고서에는 Raw payload, 원시 사용자·세션·event ID, API 키, cursor, fingerprint를
출력하지 않는다. 실제 삭제에 사용할 목록/SQL을 생성하지 않는다.
메타데이터 불일치로 인한 검사 오류 시 삭제가 가능한 것으로 해석하지 않는다.

## 검증

```powershell
py -m unittest discover -s tests -p test_raw_retention_audit.py -v
py -m unittest discover -s tests -v
```

모의 history와 임시 BLE 저장 DB를 사용해 완결/미완료/경계/늦은 수집/원본 오류/
미반영/체크포인트 장애를 검증하고, 보고 전후 DB 바이트와 읽기 전용 동작을 확인한다.
OCI 운영 DB와 Raw 데이터는 변경하지 않는다.

## 센서·수집 경로·조회 구간별 상세 검사 (#39 후속)

기존 집계는 그대로 사용하고, Direct/Mobile의 상세 보고서는 별도 명령으로
조회한다. 7일 초과 구간만 보려면 다음과 같이 실행한다.

```powershell
cd backend
py -m raw_retention_details --db "C:\path\to\backup.sqlite3" --days 7 --older-only
```

특정 센서·수집 경로에서 선택한 조회 구간만 확인하려면 (최근 구간도 포함):

```powershell
py -m raw_retention_details --db "C:\path\to\backup.sqlite3" --sensor "sensor 01" --mode direct --limit 200 --offset 0
```

위 필터는 **실제 원본이 저장된 수집 구간**을 선택하는 용도다. 판정 대상이 Direct인
원본이 Mobile 구간에만 있을 수도 있으므로 선택한 센서·경로의 결과만으로 전체
재처리 근거를 판단하지 않는다.

전체 재처리 근거를 확인하려면 `--sensor`, `--mode`, `--older-only`를 모두 생략한다.

```powershell
py -m raw_retention_details --db "C:\path\to\backup.sqlite3" --limit 200 --offset 0
```

응답의 `next_offset`이 null이 될 때까지 같은 필터·limit에서 offset을 그 값으로
바꾸어 다음 페이지를 확인한다. 변경되지 않는 백업본을 사용한다. 원본이 저장된
구간과 실제 판정 대상 센서·경로가 다를 때에는
`pending_legacy_raw_refs_in_window.assessment_paths`에서 판정 대상을 확인한다.

- 각 행: 센서 ID, direct/mobile/unknown, 조회 시작·종료 시각(UTC), 완료 확인
  시각, 페이지 수, 원본 배열 원소 수, payload 바이트, 기존 집계 사유 및
  추가 보존 사유. 구간 식별이 불확실하면 미확인으로 표시한다.
- `aggregate_reason`은 기존 #39 분류와 동일하다.
  `REVIEW_CANDIDATE`여도 `deletion_allowed=false`를 유지한다.
- `PENDING_LEGACY_TIMESTAMP_REPAIR_PATH`: #30이 검사하는 기존 규칙 버전의
  측정 시각 미확정·INVALID_TIMESTAMP 평가가 해당 센서/경로에 남아 있다.
  #30은 정정 대상 평가가 있는 경로의 **전체 등록 조회 구간**을 재계산하므로
  정상 평가/빈 완료 구간도 이 사유가 표시된다.
- `PENDING_LEGACY_TIMESTAMP_RAW_REFERENCE`: 실제 원본 페이지에 위 조건을
  만족하는 평가의 원본 fingerprint가 존재한다. 구간 내 재전송 중복은
  한 건으로 계산하고, 평가에 저장된 센서/경로별 매칭 건수를 제공한다.
  요청 경로와 평가 경로가 다를 때도 원본 참조를 놓치지 않는다.
- `FUTURE_TIMESTAMP_OR_QUALITY_REPLAY_SOURCE`,
  `WINDOW_COVERAGE_AND_CURSOR_SOURCE`: 향후 재처리와 구간 완결성 검증에
  필요한 원본 의존성을 나타낸다. 현재 legacy 대상이 0이어도 해당 원본의
  삭제가 안전하다는 뜻이 아니다.
- `COMPLETED_WINDOW_RAW_MISSING`: 완료 메타데이터는 있으나 Raw 페이지가
  없다. 기존 집계에 포함되지 않는 행이므로 `counted_in_aggregate=false`이며,
  `aggregate_reason=null`이다. 페이지가 없는 미완료 구간과 스키마 미확인
  상태도 별도 표시한다.
- pending 평가 또는 원본 확인이 불가능하거나 데이터가 깨져 있으면
  `PARTIAL`/`NOT_AVAILABLE` 등의 상태와 보존 사유를 표시한다. 해당 구간의
  확인된 매칭 건수는 전체 DB에 대한 유일한 건수가 아니므로 합산하지 않는다.
  현재 오류 후보가 실제로 정정 가능한지 판단하거나 #30 정정을 실행하지 않는다.
- `--older-only`는 요청 구간 종료가 cutoff보다 **엄격히 이전**인 행만
  출력한다. 정확한 경계와 시각 미확인 대상은 필터에서 제외되므로
  전체 검사는 이 옵션 없이 실행한다. `next_offset` 값으로 다음 페이지를
  조회할 수 있다. 일관된 페이지 결과가 필요하면 변경되지 않는 백업본을
  사용한다. 기본 200행(1~1000); 전체 후보 수와 legacy backlog는 필터
  결과 및 페이지와 구분해서 읽는다.
- CLI는 읽기 전용으로 DB를 열며, 원본 payload·cursor·fingerprint·사용자 ID를
  출력하지 않는다. 임시 DB 테이블 생성이나 시각 정정, 실제 삭제도 실행하지
  않는다. 원본 페이지를 순회하므로 운영 서비스가 아닌 승인된 백업본에서 검사한다.

```powershell
py -m unittest discover -s tests -p test_raw_retention_details.py -v
```
