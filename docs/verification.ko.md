# 검사와 업그레이드 리허설

[English](verification.md) | 한국어

## 검사 선택

- [TracePilot Checks](../.github/workflows/checks.yml)는 `main` 푸시와 해당 브랜치 대상 PR에서 실행됩니다. 필수 상태 검사는 **TracePilot checks**입니다. 빠른 검사와 PostgreSQL 테스트는 로컬에서 테스트용 서비스를 실행합니다. 의존성 설치 시 패키지 공급처에 접속해야 합니다. Connections 작업은 러너의 루프백 장치에 사설 테스트 주소를 할당하고, Chromium과 버전을 고정한 Pi CLI로 연결 초안 검토를 검증합니다.
- [Extended TracePilot checks](../.github/workflows/extended.yml)는 매일 UTC 02:27 또는 **Actions → Run workflow**에서 실행됩니다. 1 GiB 파일 업로드, 초과 거부, 출력 체크섬 검증에는 임시 공간 6 GiB 이상이 필요합니다. 공개 Context7, Immersive Commons, PyPI, npm 검사를 추가하려면 수동 실행 시 **public_checks**를 선택하거나 예약 실행용 Actions 저장소 변수 `TRACEPILOT_PUBLIC_CHECKS=true`를 설정하세요. 폐쇄망에서는 끄세요. 외부 서비스의 가용성과 데이터에 따라 결과가 달라질 수 있습니다.
- 테스트 스크립트는 한 묶음에만 추가합니다. `requirements-dev.txt`를 설치한 후 `python scripts/check-ci.py`를 실행해 누락, 중복, 파일명 오류를 확인하세요.

로컬에서는 [테스트 준비 사항](../AGENTS.md)을 확인하고 `DATABASE_SERVER`에 DB 생성 권한이 있는 전용 PostgreSQL 테스트 서버 DSN을 지정하세요. 실행기가 테스트마다 별도 DB를 생성하고 마이그레이션한 뒤 삭제합니다. 배포 시크릿과 운영 저장소 설정이 없는 격리 환경에서 실행하세요. `personal_http`에는 장치에 할당된 RFC1918 주소를 `TEST_PRIVATE_IP`로 설정하고 해당 주소를 프록시 대상에서 제외합니다.

```sh
python scripts/run-tests.py roadmap_upgrade recovery cancel_run
python scripts/run-tests.py registry_integration runtime_pip
```

공개 서비스에 접속할 때만 `python scripts/run-tests.py --allow-public public_mcp public_a2a live_registries`를 실행하세요. 사내 미러는 [설치 가이드](install-minio.ko.md)의 개별 주소 옵션을 사용합니다.

## 생성한 데이터로 복구 자동 검사

`DATABASE_SERVER`에 격리된 PostgreSQL 테스트 서버를 지정합니다. 테스트 역할에는 `CREATEDB` 권한이 필요하고 작은 데이터베이스 3개를 만들 공간이 있어야 합니다. 저장소 루트에서 실행하세요.

```sh
python scripts/rehearse-upgrade.py
```

실제 원본 DB나 파일 경로를 입력받지 않습니다. 새 036 스키마에 예제 실행, 모델 사용 기록, 뷰어와 로컬 파일을 만듭니다. 접속을 닫은 테스트 DB를 PostgreSQL의 `CREATE DATABASE ... TEMPLATE`으로 복제하고 임시 파일도 따로 복사합니다. 원본 테스트 DB에 최신 번호까지 마이그레이션을 한 트랜잭션으로 적용한 다음, 릴리스의 마이그레이션 명령을 다시 실행해 적용 이력을 확인합니다. 집계를 검증하고 새 DB와 파일 트리에 이전 버전을 복구합니다. 업그레이드와 복구 직후 실행 기록, 조회 권한, 파일 크기 및 SHA-256 체크섬을 각각 대조합니다. 종료 시 직접 만든 DB 3개와 임시 파일은 정리합니다.

JSON 결과에 스냅샷 시간, SQL 파일별 시간, 커밋까지 걸린 전체 시간과 검증을 포함한 복구 시간을 표시합니다. 별도 연결이 약 10ms마다 마이그레이션의 관계 잠금과 차단 프로세스를 확인합니다. 차단 표본은 업그레이드 연결이 다른 프로세스를 기다렸음을 뜻합니다. 짧은 대기는 기록에서 빠질 수 있습니다. 유휴 테스트 스키마에서 차단이 없어도 운영 중 사용자 대기가 없다고 판단할 수 없습니다. 같은 클러스터에서 생성한 사본은 복구 동작을 검증하는 용도입니다. 실제 점검 시간은 아래의 아카이브 및 스토리지 리허설로 측정하세요.

## 릴리스 리허설

1. 배포된 이미지 다이제스트, 환경 설정, 시크릿 참조, 스키마 및 PostgreSQL 버전을 기록하세요. 신규 요청과 예약 실행을 중단하고 진행 중인 작업을 마친 뒤 쓰기 및 발송 프로세스를 정지합니다. DB와 저장소를 동일 시점으로 백업하고 버킷 또는 PVC 스냅샷 ID를 기록합니다. 암호화 키는 별도로 보관하세요.
2. 별도 저장소를 연결하고 실사용자에게 발송할 수 없는 **격리된 쓰기 가능 스테이징 환경**에 복원합니다. 빈 DB와 버전에 맞는 PostgreSQL 도구를 사용하세요. 아래 예시는 libpq 서비스와 인증 파일을 사용합니다. 백업 파일은 접근이 제한된 위치에 둡니다.
3. 복원한 DB에서 릴리스 마이그레이션을 진행합니다. CI는 데이터가 있는 035 스키마부터 파일별 소요 시간을 출력하고 044에서 예약을 만든 후 최신 버전까지 올려 사용량 집계와 삭제 동작을 확인합니다. 실제 규모의 백필과 잠금 영향은 복원한 DB에서 측정하세요. 마이그레이션 트랜잭션은 커밋까지 잠금을 유지합니다.

```sh
umask 077
pg_dump -Fc -d service=backup_source -f tracepilot.dump
pg_restore --exit-on-error --no-owner --no-acl -d service=empty_rehearsal tracepilot.dump
export DATABASE_URL='service=empty_rehearsal application_name=tracepilot_rehearsal'
time python -m service.migrate
python -m service.migrate
psql "$DATABASE_URL" -v ON_ERROR_STOP=1 -c 'SELECT name FROM schema_migrations ORDER BY name DESC LIMIT 1'
```

마이그레이션 중 두 번째 스테이징 연결에서 잠금 대기를 확인하고 점검 시간과 비교합니다. `usage_totals`는 집계 데이터를 담는 테이블이고 `usage_daily`는 조회 뷰입니다.

```sql
SELECT pid, clock_timestamp() - xact_start AS elapsed, wait_event_type, wait_event,
       pg_blocking_pids(pid) AS blockers
FROM pg_stat_activity
WHERE application_name = 'tracepilot_rehearsal' AND state = 'active';
```

4. 복원 환경에서 권한, 표본 파일 체크섬, 일별 사용량 합계, 예약 보고서 갱신과 재시작 복구를 확인합니다. 발송기를 가동하기 전에 미발송 내역을 대조하세요. 전용 계정으로 [설치 후 검증](install-minio.ko.md)을 진행합니다.
5. 실패하면 쓰기 중단을 유지하고 깨끗한 환경에 동일 시점의 DB·저장소·시크릿·기존 이미지 세트를 함께 복원합니다. DB만 복원하면 파일 참조가 어긋날 수 있습니다. 트래픽 전환 전에 접근 권한, 파일 무결성과 진행 중이던 작업을 확인하세요. 복구 시간과 최종 복구 가능한 기록 시점을 남깁니다.
