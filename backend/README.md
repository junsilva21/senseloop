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