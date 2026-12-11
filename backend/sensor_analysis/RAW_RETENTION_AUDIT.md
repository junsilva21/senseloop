# Raw 보존 대상 검사 (NFR-07 준비 작업)

## 절대 삭제 기능이 아니다

`raw_retention_audit.py`는 임시/백업 SQLite의 Raw 보존 현황을 읽어 집계하는
Dry-run 도구다. `DELETE`, 원본 변경, 마이그레이션, VACUUM, 외부 API 호출,
워커 등록은 하지 않는다. 출력은 항상 `dry_run=true`, `deletion_allowed=false`이며
`REVIEW_CANDIDATE`는 **검토 후보**일 뿐 실제 삭제 가능 판정이 아니다.

실제로 정리하기 전 팀 합의가 필요한 항목은 다음과 같다.

- history 원본 페이지를 제거하면 현재 커서 완결성 확인, 최근 측정/전날 온도 데이터셋,
  이후 품질 재생 및 시각 정정의 원본 참조가 깨질 수 있다. 메타데이터/원본 보존 대체
  계약을 검증해야 한다. 일부 페이지 또는 마지막 페이지 삭제를 승인하지 않는다.
- BLE 체크포인트 가져오기 여부만으로 Raw 삭제가 안전해지지 않는다. 개별 관측의
  서버 최초 저장 시각, 멱등 키/본문 일치 검증, 지연 업로드 수용, 미션 근거·보상 복구 및
  감사 요구를 먼저 합의한다. 관측/측정 시각을 저장 시각으로 대체하지 않는다.
- 기본 Raw 7일은 완료 제출 유예/사후 관측 수용 7일과 별개다. 경계, 지연 수집,
  운영 백업/복원 및 재배포 검증을 확정한 후 실제 정리 기능을 별도 PR로 구현한다.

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
