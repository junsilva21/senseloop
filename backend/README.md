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

## Direct history 정기 수집 워커 실행 조건

- **동일 `RESEARCH_API_KEY`당 수집 워커 프로세스는 반드시 하나만 실행합니다.** 여러 서버나 컨테이너에서 같은 키를 공유할 때도 전체 배포 기준으로 한 개만 실행합니다.
- 배포 및 재시작 시 기존 수집 워커가 완전히 종료된 것을 확인한 뒤 새 워커를 시작합니다. 정기 워커가 실행 중인 동안에는 같은 키로 `--once` 실행이나 별도의 수동 Direct 수집 작업을 동시에 실행하지 않습니다.
- 재시작할 때는 기존 SQLite DB 경로를 재사용해 미완료 구간, 저장된 커서와 HTTP 429·503의 재시도 가능 시각이 이어지도록 합니다.

현재 중복 실행 방지는 단일 워커의 순차 처리와 배포 운영 조건을 전제로 합니다.
