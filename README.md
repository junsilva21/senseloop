# SenseLoop

**사용자 참여형 캠퍼스 센서 현장 검증 시스템**

충북대학교 컴퓨터공학과 오픈소스개발프로젝트 6조

SenseLoop는 캠퍼스 센서 데이터를 분석하여 현장 재확인이 필요한 센서를 선정하고, 게임 기반 참여를 통해 사용자의 GPS 접근과 BLE 현장 검증을 유도하는 시스템입니다. 현장 검증 결과는 다시 센서 상태 분석에 반영됩니다.

## Project Structure

```text
senseloop/
├── android/    # Android 애플리케이션
├── backend/    # SenseLoop Backend, Sensor Analysis, Admin Web
├── docs/       # Requirements, Architecture, API, UI/UX 문서
├── .gitignore
└── README.md
```

세부 폴더 구조는 각 담당자가 설계 및 구현 과정에서 확정합니다.

## Tech Stack

### Android
- Android Studio
- Java
- XML View
- Android Bluetooth LE API
- FusedLocationProviderClient
- Retrofit

### Backend
- Python
- FastAPI
- Pydantic
- SQLAlchemy
- SQLite
- APScheduler
- Uvicorn

### Admin Web
- FastAPI
- Jinja2
- Bootstrap
- Chart.js

### Infrastructure
- Oracle Cloud Infrastructure Ubuntu VM
- GitHub Monorepo
- systemd

## Development Rules

1. `main` 브랜치에 직접 push하지 않습니다.
2. 작업마다 별도의 branch를 생성합니다.
3. 작업 완료 후 Pull Request를 생성합니다.
4. 최소 1명의 팀원에게 review를 받습니다.
5. 확인 후 `main` 브랜치에 merge합니다.
6. 다른 담당 영역의 기능이나 인터페이스에 영향을 주는 변경은 사전에 공유합니다.

## Branch Naming

```text
feature/<area>-<task>
fix/<area>-<task>
docs/<document>
```

Examples:

```text
feature/android-core-ble
feature/android-ui-mission
feature/backend-mission
feature/analysis-sync
docs/requirements
fix/backend-reward-duplicate
```

## Documents

프로젝트의 기능 범위와 설계 기준은 최종 Proposal과 `docs/`에 작성되는 설계 문서를 기준으로 관리합니다.

주요 설계 문서:

- Requirements Specification
- System Architecture
- API Specification
- UI/UX Wireframe
