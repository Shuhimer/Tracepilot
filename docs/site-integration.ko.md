# 사내 환경 연결

[English](site-integration.md) · [설치 가이드](install-minio.ko.md)

공개 TracePilot 릴리스, 사내 Python 패키지, 배포 설정을 각각 관리합니다. 웹 프로세스가 시작할 때 설정에 지정한 팩토리를 불러옵니다. 컨트롤러와 마이그레이션은 PostgreSQL에 직접 연결하고, 분석 워커는 실행별 자격 증명으로 내부 API에 접근합니다.

| 항목 | 기본 구성 | 사내 연결 |
|---|---|---|
| PostgreSQL | `env.DATABASE_URL` | 접속 URL에 libpq 옵션을 지정하거나, 기존 Kubernetes Secret의 이름과 키를 `database_secret`에 지정합니다. |
| 로그인 | HTTPS Basic, `USERS_JSON`의 비밀번호 해시 | `env.TRACEPILOT_IDENTITY_PROVIDER`에 사내 인증 팩토리를 지정합니다. |
| 사용자 검색 | `USERS_JSON`의 ID | `env.TRACEPILOT_DIRECTORY_PROVIDER`에 조직도 팩토리를 지정합니다. |
| 통합 관리자 | `env.ADMIN_USERS_JSON` | 인증이 확인된 고정 사용자 ID 목록을 JSON 배열 문자열로 지정합니다. 빈 배열이면 관리자 권한을 가진 계정이 없습니다. |
| 통합 뷰어 | `env.VIEWER_USERS_JSON` | 모든 워크스페이스를 읽기만 할 수 있는 사용자 ID의 선택적 JSON 배열입니다. 관리자로 지정된 ID는 관리자 권한을 유지합니다. |

두 팩토리는 독립적으로 선택합니다. 외부 로그인만 구성하고 로컬 사용자도 등록하지 않으면 사용자는 로그인할 수 있고 공유 대상 검색 결과는 비어 있습니다. 부서 필터로 사람을 찾은 다음 개별 계정에 권한을 부여합니다.

## 사내 패키지 작성

사내 저장소에 인자 없는 팩토리 두 개를 만듭니다. 예를 들어 `company_tracepilot.providers:identity`는 사내 인증 SDK를 감싼 객체를, `company_tracepilot.providers:directory`는 조직도 클라이언트를 반환합니다. 웹 프로세스의 요청 스레드들이 같은 객체를 사용하므로 요청별 사용자 상태는 객체에 저장하지 않습니다. 여러 웹 복제본 간에도 로그인 상태를 검증할 수 있게 구성합니다.

| 메서드 | 구현할 동작 |
|---|---|
| `authenticate(request)` | Flask 요청의 세션이나 토큰을 검증한 뒤 고정 사용자 ID 문자열을 반환합니다. 인증되지 않은 경우 `None`을 반환합니다. |
| `challenge(request)` | 선택 사항입니다. 미인증 요청에 대해 `/auth/login` 리디렉션 등 Flask 응답을 반환합니다. 생략하면 외부 인증의 기본 응답은 HTTP 401입니다. |
| `login(request)`, `callback(request)` | 선택 사항입니다. GET `/auth/login`, GET `/auth/callback`을 처리하고 Flask 응답을 반환합니다. 사내 패키지가 로그인 요청 생성, 콜백 검증, 세션 발급을 담당합니다. |
| `search(requester_id, query, department)` | 요청자가 볼 수 있는 사용자 최대 100명과 부서 목록을 `DirectoryResult(users, departments)`로 반환합니다. 항목 형식은 `DirectoryUser(id, name, department)`와 `DirectoryDepartment(id, name)`입니다. 세 타입 모두 `service.site_identity`에서 가져옵니다. 부서 필터가 없으면 `None`입니다. |
| `lookup(requester_id, user_id)` | 요청자가 공유 대상으로 선택할 수 있는 활성 계정이면 해당 `DirectoryUser`를, 그 외에는 `None`을 반환합니다. 검색과 같은 공개 범위를 적용합니다. |

기존 Basic 계정을 전환할 때는 인증과 조직도에서 모두 기존 소유자 ID를 그대로 반환해야 합니다. 워크스페이스, 대화, 공유 권한, 보고서는 해당 ID에 연결됩니다. OIDC는 사내 인증 라이브러리로 서명, 발급자, 대상, 만료, state, nonce를 검증합니다. 게이트웨이에서 사용자 정보를 전달하는 구성이라면 내부 Service 호출에서도 게이트웨이 자격 증명을 검증해야 합니다.

퇴사자 로그인 차단은 사내 인증에서 처리합니다. 조직도에서 검색 대상이 제외된 후에도 기존 공유 권한은 유지됩니다. 소유자는 구성원 목록에서 권한을 회수하거나, 보고서의 독자를 선택 해제한 뒤 다시 게시할 수 있습니다.

## 폐쇄망 배포 및 업그레이드

1. 반입할 공개 릴리스로 표준 웹 이미지를 빌드합니다. 사내 저장소에서 이 이미지를 기반으로 사내 패키지와 의존성 wheel을 `pip install --no-index`로 설치한 뒤 실행 사용자를 `10001`로 복구합니다. [Dockerfile 예시](site-integration.md#build-and-configure)
2. 사내 웹 이미지와 표준 워커 이미지를 내부 레지스트리에 준비합니다. `python3 scripts/launch.py init`으로 설정을 생성하고 팩토리와 관리자 ID를 지정합니다. 아래 내용은 전체 설정에 병합할 예시입니다.
3. `database_secret`을 사용하면 `env.DATABASE_URL` 항목은 삭제합니다. `analysis` 네임스페이스에 기존 Secret과 키가 있어야 하며 값에는 PostgreSQL 접속 URL 전체가 들어갑니다. DB TLS 검증을 위해 URL에 `sslmode=verify-full`과 필요한 `sslrootcert` 경로를 지정할 수 있습니다. 인증서 경로는 웹·마이그레이션·컨트롤러에서 모두 읽을 수 있게 사내 배포 설정으로 마운트합니다.
4. `python3 scripts/launch.py check`와 `deploy`를 차례로 실행합니다. 이미지를 준비했으면 `build` 단계는 생략합니다. 이 단계는 설정한 태그로 공개 이미지를 다시 빌드하고 푸시합니다.
5. 단기 세션의 Cookie 헤더 값은 `TRACEPILOT_VERIFY_COOKIE`, 또는 Bearer 토큰 값은 `TRACEPILOT_VERIFY_BEARER`로 검증 프로세스에 전달합니다. `python3 scripts/launch.py verify`로 공간 생성과 파일 업로드·다운로드를 확인합니다. `--run-analysis`를 추가하면 모델과 워커 실행까지 점검합니다.

```json
{
  "web_image": "registry.internal/tracepilot-web:site-1",
  "database_secret": {"name": "internal-postgres", "key": "connection-url"},
  "env": {
    "TRACEPILOT_IDENTITY_PROVIDER": "company_tracepilot.providers:identity",
    "TRACEPILOT_DIRECTORY_PROVIDER": "company_tracepilot.providers:directory",
    "ADMIN_USERS_JSON": "[\"employee-1001\"]"
  }
}
```

같은 Secret의 DB 자격 증명을 교체한 뒤에는 웹과 컨트롤러를 롤링 재시작해 새 값을 읽게 합니다. 공개 버전을 올릴 때는 사내 웹 이미지의 기반 버전을 갱신하고 대표 계정으로 로그인과 공유 권한을 확인한 뒤 배포합니다. 이전 이미지와 호환되는 데이터베이스 백업을 함께 보관하세요.
