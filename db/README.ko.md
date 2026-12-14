# PostgreSQL 스키마

[English](README.md) | 한국어

웹 Deployment의 initContainer가 저장소의 [마이그레이션 실행기](../service/migrate.py)를 호출합니다. 실행기는 이 디렉터리의 번호가 붙은 SQL을 이름순으로 적용하고 적용한 파일명을 `schema_migrations`에 기록합니다. 스키마 변경 시에는 다음 번호의 SQL 파일을 추가합니다.

전용 빈 테스트 DB의 `DATABASE_URL`을 설정하고 웹 의존성을 설치한 뒤, 저장소 루트에서 다음을 실행합니다.

```sh
python -m service.migrate
psql "$DATABASE_URL" -v ON_ERROR_STOP=1 -f db/tests/session.sql
```

[큐 검사](tests/session.sql)는 요청 키 중복 처리, 동일 저장공간에서의 동시 실행 제한, 권한과 만료를 확인하고 테스트 트랜잭션을 롤백합니다. 운영 설치와 업그레이드 절차는 [설치 가이드](../docs/install-minio.ko.md)에 있습니다.

마이그레이션 030은 런타임 프로파일과 워크스페이스별 사용 권한을 추가하고 작업 제출 시 리소스 설정을 저장합니다. 032는 최근 런타임 측정값과 수집 상태를 저장합니다. Metrics Server 연동을 사용하지 않아도 새 컨트롤러를 시작하기 전에 두 마이그레이션을 적용하세요.
