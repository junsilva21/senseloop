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

## 정정 커밋 이후 문제 발견 시 복원 (배포 담당자)

정정 트랜잭션이 이미 커밋된 상태에서는 미리보기나 SQL ROLLBACK으로 이전 상태를
되돌릴 수 없다. 위에서 생성한 **정정 직전 백업**을 사용하되, 아래 절차는 팀장 및
Backend와 복원 범위를 합의한 뒤에만 진행한다. 관리자 오류만으로 DB 전체를
복원하거나 정정 스크립트를 역방향으로 실행하지 않는다.

### 1. 신규 쓰기 정지 및 현재 상태 보존

- 문제가 발견되면 사용자 요청/수집을 중단하고, API 서비스와
  `senseloop-research-worker` 및 동일 DB를 사용하는 모든 다른 프로세스를 완전히
  정지한다. 자동 재기동도 방지하고 모든 SQLite 연결이 닫혔는지 확인한다.
  운영 서비스의 실제 이름을 사용하며 재시작 전까지 쓰기를 허용하지 않는다.
- 정정 실행 시점/보고서, 두 서비스의 배포 버전·설정, 재시작 시각과 이후 로그를
  기록한다. 원래 DB 경로, 소유자/권한 및 정정 직전 백업의 정확한 파일명을 확인한다.
- 정정 후 문제가 발생한 **현재 DB도 별도 새 이름으로 백업**한다. 정정 직전 백업을
  덮어쓰지 않는다. 기존 backend 작업 디렉터리에서 서비스 실행 계정과 동일한
  Python 환경을 사용한다. 아래 `BEFORE`는 실제 정정에 사용했던 백업 파일명으로
  지정한다. 이름이 다르면 수정한다.

  ```bash
  DB=/home/opc/senseloop-data/senseloop.sqlite3
  BEFORE=/home/opc/senseloop-data/senseloop-before-timestamp-repair.sqlite3
  AFTER="/home/opc/senseloop-data/senseloop-before-rollback-$(date -u +%Y%m%dT%H%M%SZ).sqlite3"

  python - "$DB" "$AFTER" <<'PY'
  import sqlite3, sys
  from contextlib import closing
  from pathlib import Path
  from repair_history_timestamps import backup_database

  current, saved = (Path(p).resolve() for p in sys.argv[1:])
  if not current.is_file() or current == saved:
      raise SystemExit("Check DB and backup paths.")
  with closing(sqlite3.connect(current.as_uri() + "?mode=ro", uri=True)) as db:
      backup_database(db, saved)
  print("Current DB retained:", saved)
  PY
  ```

  기존 백업이 있는 파일명은 실패하도록 되어 있다. 두 백업을 제한된 권한으로
  보관하고, 현재 DB 백업에 실패하거나 파일/무결성을 확인할 수 없으면 복원을
  진행하지 않는다. 파일 손상이 의심되면 DB와 관련 WAL/저널을 보존한 채 별도
  복구 계획을 합의한다. 실행 중인 SQLite 파일을 단순 cp로 덮어쓰지 않는다.

### 2. 재시작 이후 신규 데이터 확인 및 복원 여부 판단

정정 직전 백업과 위에서 확보한 정정 후 현재 DB를 각각 읽기 전용으로 비교한다.
수집 및 API 로그, 기본키와 행 내용/변경 이력까지 확인하며, 다음 항목을 포함한다.

- Direct/Mobile 원본 페이지(`history_sync_pages`), 완료/실패 구간, 커서 및
  `direct_sync_jobs` / `mobile_sync_jobs`, 신규 측정/판정.
- 사용자 계정, 미션 시도/최종 완료/보상·수집권, BLE 원본 관측, BLE 체크포인트와
  기타 동일 SQLite에 저장된 운영 데이터.
- 정정 자체가 변경하는 `direct_history_assessments`의 측정 시각/입력 오류/규칙
  버전, 구간별 최근 측정 시각/Direct 사유, Research 측정 품질 파생 이력 및
  `history_timestamp_repairs`는 예상 변경으로 별도 확인한다. 이 항목에서도
  수집 재개 후 추가 또는 변경된 기록이 없는지 확인한다.

신규 INSERT뿐 아니라 기존 행 UPDATE/DELETE, 완료 처리, 외부 응답이 이미
성공한 사용자 작업도 확인한다. 행 수나 마지막 측정 시각만 같다는 이유로
신규 쓰기가 없다고 단정하지 않는다.

| 확인 결과 | 결정 |
|---|---|
| 정정 이외 신규/변경 데이터 및 외부에 확정한 작업이 없음을 확인 | 팀장·Backend 승인 후 정정 직전 백업으로 전체 복원 가능 |
| 재시작 후 수집, 미션, BLE 관측, 계정/보상 등 신규·변경 데이터가 있음 | 전체 복원 보류. 현재 DB를 보존하고 수정 코드로 전진 복구를 우선 검토 |
| 신규 쓰기 여부 또는 재현/대사 가능성이 불확실 | 전체 복원 금지. 두 백업 및 로그를 보존하고 검토 |

새 데이터가 있는 상태에서 과거 전체 DB를 복원하면 신규 측정뿐 아니라
미션/보상이나 이미 저장 성공으로 응답한 BLE 관측도 유실될 수 있다.
연구실 API에서 다시 수집할 수 있다는 가정만으로 복원하지 않는다.
전체 복원이 꼭 필요하면 별도 복제 DB에서 백업 이후 데이터를 대사·재생하는
계획(원본 확보 가능 여부, 커서/구간 정합성, 중복 제거, 미션/보상 멱등성,
BLE 근거 보존 포함)을 검증하고 팀장·Backend가 승인한 후 별도 작업으로 수행한다.
이번 정정 스크립트에는 신규 데이터 자동 병합/역정정 기능이 없다.

### 3. 전체 복원이 승인된 경우에만 백업 복원

서비스가 계속 정지되어 있고 정정 후 현재 DB의 별도 백업이 정상적으로
확보된 상태에서만 실행한다. `BEFORE`가 정정 직전의 정확한 파일인지 다시
확인하고, 아래 SQLite backup API로 기존 운영 DB에 논리적 복원을 수행한다.
정정 직전/정정 후 백업 파일은 모두 보존한다. SQLite가 저널과 WAL을 처리하게
하고, `-wal` / `-shm` / `-journal`을 임의로 삭제하지 않는다.

  ```bash
  python - "$DB" "$BEFORE" "$AFTER" <<'PY'
  import sqlite3, sys
  from contextlib import closing
  from pathlib import Path

  current, before, after = (Path(p).resolve() for p in sys.argv[1:])
  paths = (current, before, after)
  if not all(p.is_file() for p in paths):
      raise SystemExit("All three existing DB files are required.")
  if any(a.samefile(b) for i, a in enumerate(paths) for b in paths[i+1:]):
      raise SystemExit("DB and backups must be distinct files.")

  def verify(db):
      if db.execute("PRAGMA integrity_check").fetchall() != [("ok",)]:
          raise SystemExit("SQLite integrity_check failed.")

  with closing(sqlite3.connect(after.as_uri() + "?mode=ro", uri=True)) as saved:
      verify(saved)
  with closing(sqlite3.connect(before.as_uri() + "?mode=ro", uri=True)) as source:
      verify(source)
      with closing(sqlite3.connect(current.as_uri() + "?mode=rw", uri=True)) as dest:
          source.backup(dest)
          verify(dest)
  print("Backup restored; verify data before restarting services.")
  PY
  ```

명령 실패 또는 무결성 검사 실패 시 서비스를 올리지 말고 원인을 확인한다.
정정 직전 백업과 복원 DB의 주요 데이터/수집 상태를 대조하고 DB 경로·권한을
확인한다. 새 파일로 빈 DB를 만들거나 복원 뒤 곧바로 자동 정정을 반복하지 않는다.

### 4. 코드 및 서비스 복구 순서

1. 복원된 DB와 호환되는 검증된 배포 버전을 팀장·Backend와 확정한다.
   이전 버전으로 되돌릴 경우 소수 초 처리 오류도 다시 발생할 수 있으므로
   신규 수집에서 같은 문제를 반복하지 않도록 수정 계획을 합의한다.
2. DB 경로, 서비스 계정/권한, Python 환경, 설정 및 Research API 키를 확인한다.
   기존 API 서비스를 먼저 시작하고 health 및 관리자 인증, 목록·상세,
   측정 기록/미션/BLE 데이터 상태를 점검한다. 점검 동안 외부 쓰기는 보류한다.
3. API 확인 후 기존 단일 워커를 시작한다
   (`sudo systemctl start senseloop-research-worker`). 기존 Direct/Mobile 설정을
   유지한다. 별도 수집 프로세스를 추가 실행하지 않는다. 로그에서 수집 성공,
   보존된 커서/구간 재개 및 정상적인 다음 수집 주기를 확인한다.
4. 관리자 최근 측정 시각/그래프 및 신규 데이터 저장, 미션/보상/BLE 자료의
   정합성을 확인한 뒤 정상 트래픽을 재개한다. 복원 결과와 확인 시각, 사용한
   백업 파일/배포 버전을 기록한다. 재시작 이후 다시 문제가 생기면 1~2단계부터
   재검토한다. 새로운 쓰기가 있을 수 있으므로 동일 백업을 반복 덮어쓰지 않는다.
