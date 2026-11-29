# Android UI 팀 전달 사항 (2026-11-29)

기존 `android/README.md`와 `docs/ANDROID_UI_INTEGRATION.md` / `docs/ANDROID_UI_QA.md`를 현재 개발 기준으로 사용하세요.

- Java/XML 기반 8개 주요 화면 + UI 상태별 대기/보상/오류 시연
- `UiSessionPolicy` 안전한 UI 상태·취소 경계, 독립 Java 테스트 포함
- `UiIntegrationContract`에서 요청 이벤트와 Core/Backend 화면 입력값만 분리
- `main` 수정하지 않고 `feature/android-ui` 브랜치에서 PR
- 코드/리소스 수정을 다른 담당에게 강요하지 않음
- Gradle 8.9/JDK 21로 APK 빌드·Lint, Pixel 8 에뮬레이터 설치·주요 흐름 검증 완료
