# SenseLoop Backend
## 백엔드 로컬 실행

Python 3.11 이상이 필요합니다. 프로젝트 루트에서 아래 명령을 실행합니다.

```powershell
cd backend
python -m pip install -r requirements.txt
python -m uvicorn main:app
```

서버를 켜둔 상태에서 다른 PowerShell 창을 열고 상태를 확인합니다.

```powershell
Invoke-RestMethod http://127.0.0.1:8000/health | ConvertTo-Json -Compress
```

예상 응답은 `{"status":"ok"}`입니다.
