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

## Collaboration Rules

### Pull Request

모든 기능 개발 및 수정은 별도 branch에서 진행한 뒤 Pull Request를 통해 `main`에 반영합니다.

기본 흐름:

```text
branch 생성
→ 작업 및 commit
→ Pull Request 생성
→ 관련 담당자 Reviewer 지정
→ 최소 1명 승인
→ Squash Merge
```

`main`에는 직접 push하지 않습니다.

### Reviewer Selection

PR 작성자는 **변경 내용과 가장 직접적으로 연결된 담당자**를 Reviewer로 지정합니다.

| 작업 영역 | 기본 Reviewer |
|---|---|
| Android Core / BLE / GPS | Android UI 또는 Backend 담당 |
| Android Game UI / UX | Android Core 담당 |
| Backend / API / Game State | Android Core 또는 Data/Admin 담당 |
| Sensor Data / Analysis | Backend 담당 |
| Admin Web | Backend 또는 UI/UX 담당 |
| Requirements | PM + 관련 기능 담당자 |
| Architecture | PM 또는 Backend 담당 |
| API Specification | Android Core 또는 PM |
| UI/UX Specification | Android Core 또는 PM |

Reviewer는 단순 코드 스타일보다 **자신의 영역과 연결되는 인터페이스가 깨지지 않는지**를 우선 확인합니다.

예:

- Android → Backend Request/Response 변경  
  → Backend 또는 Android Core 담당 검토
- Backend DB 구조가 Analysis 결과 저장 방식에 영향  
  → Data/Analysis 담당 검토
- Android Core 상태가 UI 화면 전환에 영향  
  → Android UI 담당 검토

### PM Review Required

다음 변경은 일반 기능 PR과 달리 PM에게 반드시 공유합니다.

- Proposal의 기능 범위 변경
- 역할 간 책임 이동
- API Request/Response 계약의 큰 변경
- 공통 상태 또는 용어 정의 변경
- 미션 완료·보상·쿨타임 등 핵심 프로젝트 규칙 변경
- 확정된 기술 스택 변경
- 외부 답변 대기(TBD)를 팀 임의로 확정하려는 경우

각 담당 영역 내부의 구현 세부사항은 담당자가 자율적으로 결정합니다.

예를 들어 다음 사항은 특별한 이유가 없다면 PM 승인을 요구하지 않습니다.

- 클래스/함수 구조
- 내부 변수명
- 화면 내부 구현 방식
- Backend 모듈 내부 분리
- 테스트 코드 구성
- 일반적인 버그 수정

### Cross-area Changes

하나의 PR이 두 개 이상의 담당 영역에 직접 영향을 주는 경우에는 관련 담당자와 먼저 협의합니다.

필요하다면 Reviewer를 2명 이상 지정할 수 있지만, 모든 PR에 여러 명의 승인을 의무화하지는 않습니다.

프로젝트 진행 속도를 위해 **최소 승인 수는 1명**으로 유지합니다.
