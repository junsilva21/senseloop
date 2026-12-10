# Research history 소수 초 처리 및 기존 DB 복구 (1회)

## 수정 범위

연구실 API 예시 `1794668407.0288808` (Unix seconds)는 정상 시각이다.
UTC `2026-11-14 15:00:07.028880+00:00`, KST `2026-11-15 00:00:07.028880+09:00`로
정규화한다. Python datetime의 마이크로초 표현에서만 6자리 이후를 내림하고,
SQLite 원본 `history_sync_pages.rows_json`과 fingerprint를 변경하지 않는다.
초·날짜 경계를 올림으로 넘기지 않으며, 미래 30초 초과 판정은 내림 전
Decimal 값 및 최초 evaluated_at 기준으로 유지한다.
측정 시각은 수신/수집/전처리 판정 시각으로 대체하지 않는다.
동일 마이크로초로 정규화된 기록은 기존 독립 측정 정책대로 같은 시각으로 처리한다.

새 기록은 `history-input-2026-12-10`으로 판정한다. 이전 버전
`history-input-2026-11-24` 중 `INVALID_TIMESTAMP` 및 측정 시각 NULL인 행만
저장된 원본 fingerprint와 일치할 때 다시 판정한다. 실제 잘못된 timestamp는 유지하고,
미래 시각은 계속 오류로 격리한다. 센서·경로·항목별 오류와 최초 evaluated_at,
원본/커서/수집 완료 및 실패 표시, 게임 완료/보상/BLE 현장 관측은 변경하지 않는다.
관리자 최근 측정 기록 표에서만 전처리 판정 시각 열을 제거한다.
기존 서버 필드/DB의 evaluated_at과 분석 판정 기준 시각은 유지한다.

복구된 센서/경로의 수집 구간별 최신 측정 시각, 완료된 구간의 Direct 사유,
측정 품질 체크포인트와 상태 변경 이력은 원래 저장된 완료 시각 순서로 재구성한다.
기존 품질 전이 이력은 수정 전 백업에 있으며, 복구 결과는 당시 판정의 정정이지
새로운 현장 관측 또는 운영자 이벤트가 아니다. 원본, 이전/새 판정 버전,
기존/새 입력 오류 및 복구 실행 시각을 `history_timestamp_repairs`에 남긴다.
완료된 구간의 원본이 유실되어 완전한 재생을 할 수 없으면 전체 작업을 롤백한다.
정정된 원본은 기존 전날 온도 데이터셋 조회에도 반영된다. 이미 발행된 게임 기준
버전과 보상 기록은 고치지 않으며, 기능 2의 재검사/발행은 Backend와 협의한다.

## OCI 적용 (배포 담당자만)

아래는 서버에서 실행한다. Windows 개발 PC에서 운영 경로에 실행하는 명령이 아니다.
먼저 여유 디스크(백업, SQLite 트랜잭션/저널, 임시 공간)와 작업 시간을 확보한다.
원본 DB를 건드리는 작업이므로 팀장과 작업 시간을 합의한다.

1. 수정 PR을 배포할 때 **기존 API/수집 워커 및 동일 DB를 쓰는 다른 프로세스가
   쓰지 않는 점검 시간**을 잡는다. 모든 DB 쓰기 프로세스를 완전히 정지하고
   최신 코드와 기존 API/워커와 동일한 Python 환경을 사용한다.
   워커는 `sudo systemctl stop senseloop-research-worker`로 중지할 수 있다.
   API 서비스 이름/작업 디렉터리/실행 계정은 실제 systemd 설정을 사용한다.
2. 실제 backend 작업 디렉터리에서, 기존 DB를 읽고 쓰는 서비스 계정(예: opc)으로
   다음 명령을 실행한다. 기본 실행은 전체 정정을 미리 수행한 뒤 롤백하는 미리보기다.
   운영 DB 경로가 없으면 생성하지 않고 실패한다.

   ```bash
   python -m repair_history_timestamps \
     --db /home/opc/senseloop-data/senseloop.sqlite3
   ```

3. 미리보기의 `legacyCandidates`, `timestampReassessed`,
   `usableTimestampAndIdentity`, `remainingInvalidTimestamp`,
   `futureTimestampQuarantined`, `affectedPaths`, `rebuiltWindows`를 확인한다.
   `usableTimestampAndIdentity`는 입력 시각·센서·경로 유효 건수이며,
   온도/가스 개별 값까지 정상이라는 뜻은 아니다.
   미리보기가 실패하면 원인을 확인하기 전 적용하지 않는다.
4. 백업 이름을 새로 지정해 실제 정정을 한 번 실행한다.
   백업은 SQLite backup API로 생성되며 확인된 기존 백업을 덮어쓰지 않는다.
   아래 예시는 최초 실행용 파일명이다(같은 파일명이 이미 있으면 새 이름 사용).

   ```bash
   python -m repair_history_timestamps \
     --db /home/opc/senseloop-data/senseloop.sqlite3 \
     --apply --backup /home/opc/senseloop-data/senseloop-before-timestamp-repair.sqlite3
   ```

   `"applied": true` 및 건수 확인 후, 재실행 미리보기의 `timestampReassessed`가
   0인지 확인한다. 실제 형식 오류는 여전히 `remainingInvalidTimestamp`에 남을 수 있다.
   오류/원본 누락 발생 시 전체 트랜잭션이 롤백된다. 실패 시 남은 백업은 별도로 보관한다.
   새 백업 파일이 유효한지 확인하고 외부로 공유하지 않는다.
5. 최신 코드로 기존 API 서비스와 단일 수집 워커를 재시작한다.
   원래 서비스가 쓰던 Python, DB, 환경변수 및 Direct/Mobile 설정을 유지한다.
   새 수집 워커/별도 DB를 만들지 않는다.

## 검증 체크리스트

- `applied`와 복구 건수, 잔여 실제 오류 수를 기록.
- 관리자 센서 목록/상세에서 마지막 Direct 측정 시각(KST)이 채워지는지 확인.
- 최근 24시간 범위에 해당하는 기존 기록에서 측정 시각, 온도·가스 그래프가 복구되는지 확인.
  유효값 없는 센서 및 실제 시간·측정 오류는 계속 구분한다.
- 다음 자동 수집 이후 새 데이터에도 측정 시각이 표시되고 그래프에 추가되는지 확인.
- Direct/Mobile 측정 기록 표에는 측정 시각·온도·가스만 표시되고,
  수집/분석의 기존 판정 기준 시각과 DB/API 필드가 유지되는지 확인.
- 워커 로그에서 34대 수집 완료와 다음 주기 동작 확인.
- 복구용 테스트 DB에서 운영 실행과 같은 명령을 검증한 뒤에만 운영에 적용한다.
  실제 운영 데이터 상태에 따라 점검 시간이 달라질 수 있다.
