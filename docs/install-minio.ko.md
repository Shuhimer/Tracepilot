# TracePilot 설치와 운영

[English](install-minio.md) | 한국어

사내 패키지 저장소를 사용하는 이미지 빌드는 [폐쇄망 이미지 빌드 가이드](offline-build.md)를 참고한다.

이 안내는 저장소 루트에서 실행한다. 기존 Kubernetes, PostgreSQL 및 HTTPS Ingress가 필요하다. PostgreSQL은 사용자 공간의 파일 목록과 대화·작업 상태를 저장하고, 파일 본문은 MinIO 또는 PVC에 저장한다. 설치 방법은 다음 중 하나를 선택한다.

- **MinIO**: `scripts/launch.py`로 설정 검증, 이미지 빌드, 배포 및 검수를 돕는다. 비공개 S3 호환 버킷이 필요하다.
- **PVC**: Kubernetes 리소스를 직접 적용한다. 웹 파일 저장용 PVC와 분석 작업용 ReadWriteOncePod 지원 CSI StorageClass가 필요하다. 설치 도구의 `deploy`는 MinIO 필수 설정을 요구하므로 PVC 설치에 사용하지 않는다.

## 공통 준비

| 항목 | 준비할 내용 |
|---|---|
| 설치 환경 | 소스 체크아웃 또는 압축 해제본, 대상 context에 접근 가능한 kubectl. 도구 사용 시 scrypt 지원 Python 3.9 이상, 이미지 빌드 시 Docker와 레지스트리 로그인 |
| 데이터베이스 | 전용 PostgreSQL DB와 웹·컨트롤러에서 접근 가능한 URL. DB 사용자는 스키마 마이그레이션에 필요한 테이블·함수·인덱스 생성 및 변경 권한 필요. URL의 비밀번호 특수 문자는 URL 인코딩 |
| 모델 | 웹에서 접근 가능한 OpenAI Chat Completions 호환 전체 URL, 모델 ID와 API 키 |
| 클러스터 | Kubernetes 1.29 이상, 명시적인 kubeconfig context, 설치된 샌드박스 RuntimeClass, NetworkPolicy를 집행하는 CNI. [platform.yaml](../deploy/platform.yaml)의 DNS 정책은 kube-system의 `k8s-app=kube-dns`를 사용하므로 다른 구성은 수정 |
| 외부 접속 | 전용 DNS 호스트, HTTPS IngressClass, `analysis` 네임스페이스의 인증서 TLS Secret. 필요하면 네임스페이스를 미리 생성. 기존 라우팅도 `/internal/`을 외부에 노출하지 않아야 함 |
| 이미지 | 노드 아키텍처에 맞는 web·worker 이미지와 버전 태그. `analysis`와 `analysis-runs` 양쪽에서 이미지를 가져올 수 있는 레지스트리 권한 |

배포 계정에는 네임스페이스, RBAC, 쿼터, NetworkPolicy, Secret, Deployment, Service, Ingress 등의 조회·생성·갱신 권한이 필요하다. 기본 브라우저 로그인은 HTTPS Basic 인증이다. 사내 SSO, 조직도 검색 및 PostgreSQL 연결 설정은 [사내 연동 가이드](site-integration.ko.md)를 참고한다. 설정 파일과 Kubernetes Secret에는 비밀이 들어가므로 접근을 제한하고 저장소에 커밋하지 않는다.

## MinIO 설치 도구

미리 비공개 버킷과 서비스 계정을 만든다. 웹에 `spaces/*` 객체의 GetObject·PutObject·AbortMultipartUpload 권한이 필요하다. 관리자가 워크스페이스를 삭제하거나 소유자가 미참조 파일을 정리하려면 해당 접두사의 ListBucket과 객체의 DeleteObject 권한도 부여한다. 버킷 버전 관리가 켜져 있으면 이전 객체 버전의 실제 정리는 버킷 수명 주기 정책을 따른다.

PVC 방식 런타임에서 마이그레이션 022로 업그레이드할 때는 `deploy/platform.yaml`의 run-manager Role도 다시 적용한다. 삭제한 공간의 전용 PVC를 정리하려면 컨트롤러에 실행 네임스페이스의 PVC delete 권한이 필요하다. 실제 볼륨 회수는 StorageClass의 reclaim policy를 따른다.

```sh
python3 scripts/launch.py init
```

기본 Basic 인증으로 설치할 때는 제공자 입력란을 비워 두고 첫 관리자 ID와 비밀번호를 입력한다. 그러면 도구가 scrypt 해시와 워커 서명 키를 생성해 `tracepilot.local.json`에 기록한다. 새 파일의 권한은 0600이며 기존 파일은 덮어쓰지 않는다. 다른 경로를 쓰려면 모든 명령에 `--config /path/to/config.json`을 지정한다. 전체 구조와 기본값은 [설정 예시](../deploy/minio.example.json)를 참조한다.

| 설정 | 입력 내용 |
|---|---|
| `context`, `ingress_class`, `tls_secret` | 대상 Kubernetes context, IngressClass, `analysis`의 TLS Secret 이름 |
| `web_image`, `env.WORKER_IMAGE` | 배포할 web·worker 이미지의 레지스트리 주소와 태그 |
| `env.DATABASE_URL` | PostgreSQL 접속 URL |
| `env.S3_ENDPOINT`, `env.S3_BUCKET` | MinIO S3 API endpoint와 버킷 이름 |
| `env.AWS_ACCESS_KEY_ID`, `env.AWS_SECRET_ACCESS_KEY`, `env.AWS_DEFAULT_REGION` | 서비스 계정 자격 증명과 버킷 리전 |
| `env.MODEL_URL`, `env.MODEL_ID`, `env.MODEL_KEY` | 모델 API 전체 URL, 모델 ID와 키 |
| `env.PUBLIC_ORIGIN`, `env.RUNTIME_CLASS` | 경로와 끝 슬래시가 없는 서비스 HTTPS origin, 샌드박스 RuntimeClass |
| `env.INTERNAL_URL`, `env.MAX_JOBS` | 내부 웹 Service URL과 동시 실행 상한. 기본값을 클러스터 DNS와 용량에 맞게 조정. 프로젝트 역할을 선택한 실행은 메모리 한도 1GiB와 CPU 요청 50m이 더 필요하므로 모든 슬롯에서 역할을 쓴다면 `analysis-capacity` 할당량도 확인 |
| `env.USERS_JSON`, `env.ADMIN_USERS_JSON`, `env.WORKER_SECRET` | `init`이 생성한 사용자 해시·관리자 목록·서명 키. 추가 계정은 아래 사용자 관리 절차 참고 |

`env` 값은 모두 문자열이다. 다음 명령을 순서대로 실행한다.

```sh
python3 scripts/launch.py check
python3 scripts/launch.py build
python3 scripts/launch.py deploy
python3 scripts/launch.py status
```

`check`는 설정 형식만 오프라인으로 검사하며 접속이나 권한은 확인하지 않는다. `build`는 두 Docker 이미지를 빌드해 지정 레지스트리에 push한다. 이미 준비된 이미지라면 `build`를 생략한다. `deploy`는 RuntimeClass와 IngressClass를 확인하고 플랫폼 리소스, `analysis-config` Secret, 서비스와 TLS Ingress를 적용한 후 rollout을 기다린다. 설정 변경 후 다시 실행하면 Secret 변경에 맞춰 Pod가 갱신된다. Ingress는 공개 UI 경로만 연결하며 워커의 `/internal/` 요청은 내부 Service를 사용한다.

### pi 버전 선택

설치 도구와 Docker 직접 빌드의 기본 pi 버전은 `1.10.0`입니다. 최상위 설정 `pi_version`에 다른 정확한 버전을 지정하거나, 설치 도구가 빌드할 때마다 최신 npm 릴리스를 조회하도록 `"latest"`를 명시할 수 있습니다. 기존 설정에서 `"latest"`를 명시했다면 그대로 동작하고, 생략한 경우에는 고정 버전을 사용합니다. 워커 빌드 중 `pi --version`을 실행해 실제 설치 버전을 기록합니다. Docker 직접 빌드에서는 `--build-arg PI_VERSION=<버전>`으로 바꿀 수 있습니다. 최신판을 다시 가져오려면 `PI_VERSION=latest`와 새 `PI_CACHE_BUST=<릴리스-ID>` 빌드 인자를 함께 전달하세요. 스테이징에서 실제 Kubernetes Job·저장소·모델로 `verify --run-analysis`를 통과한 이미지 다이제스트를 재빌드 없이 운영에 배포하세요. 폐쇄망 작업은 반입한 이미지 안의 pi를 사용하며, 이전 이미지를 재배포해 롤백할 수 있습니다.

## PVC 수동 설치

다음 순서를 사용하고 각 `kubectl`에 대상 `--context`를 지정한다.

1. web·worker 이미지를 각각 Dockerfile의 `web`, `worker` 대상으로 빌드해 클러스터에서 접근 가능한 레지스트리에 올린다. [platform.yaml](../deploy/platform.yaml)을 적용하고 TLS Secret을 준비한다.
2. `analysis`에 `analysis-config` Secret을 안전한 방법으로 생성한다. 기본 Basic 인증 배포에서는 공통 변수 `DATABASE_URL`, `USERS_JSON`, `ADMIN_USERS_JSON`, `PUBLIC_ORIGIN`, `MODEL_URL`, `MODEL_KEY`, `MODEL_ID`, `WORKER_SECRET`, `INTERNAL_URL`, `WORKER_IMAGE`, `RUNTIME_CLASS`와 PVC용 `STORAGE_CLASS`를 설정한다. `MAX_JOBS`는 선택 사항이다. `S3_BUCKET`과 S3 자격 증명은 넣지 않는다. 첫 관리자 해시와 서명 키는 위의 init으로 생성할 수 있다. 파일이나 명령 이력에 평문 비밀번호를 남기지 않는다.
3. [service.yaml](../deploy/service.yaml)의 web 이미지 세 곳을 같은 준비된 태그로 바꾼 사본을 적용한다. web의 migrate initContainer가 DB 마이그레이션을 실행한다.
4. [blob-pvc.yaml](../deploy/blob-pvc.yaml)의 용량과 StorageClass를 확인하고 적용한 다음 [blob-pvc-patch.yaml](../deploy/blob-pvc-patch.yaml)을 web Deployment에 적용한다. 예를 들어 `kubectl --context <context> -n analysis patch deployment web --patch-file deploy/blob-pvc-patch.yaml`을 사용한다. 웹 PVC는 RWO이고, 별도의 분석 작업 PVC에는 RWOP 지원이 필요하다. 이 패치는 단일 web 복제본과 Recreate 전략을 사용한다.
5. TLS Ingress를 직접 구성하여 공개 UI 경로를 web:8080으로 연결하고 `/internal/`은 외부에 노출하지 않는다. 설치 도구가 생성하는 공개 경로는 [launch.py](../scripts/launch.py)의 `ingress`를 참조한다. web과 controller의 rollout, PVC 바인딩 및 HTTPS 접속을 확인한다.

PVC 구성에서는 `launch.py deploy`를 나중에 실행하지 않는다. 이 도구는 MinIO 설정을 검증하고 서비스 매니페스트를 다시 적용한다. 설정과 배포 변경은 수동 매니페스트에 유지하고 Pod를 갱신한다. PVC 설치의 파일 왕복은 브라우저에서 저장공간 생성 후 파일을 업로드하고 다운로드해 확인한다.

## 검수와 업그레이드

운영 복제본에서 먼저 적용 시간을 확인하세요. 049는 이력 인덱스를 만들고 051은 조직 월 경계 집계 데이터를 채웁니다. 인덱스 생성과 집계 중 쓰기가 지연될 수 있습니다. 045 이후의 개인 토큰, 모니터링, 외부 알림과 Git 미러는 선택 기능입니다. 외부 알림 발송 프로세스와 웹훅 발송 프로세스는 따로 운영하세요.

[모니터링](monitoring.ko.md) · [예상 비용](costs.ko.md) · [조직 정책](organization-quotas.ko.md) · [API와 웹훅](integration-api.ko.md) · [검증과 복구](verification.ko.md)

[예약과 결과 비교](workflows.ko.md) · [지침·스킬·Git](project-tools.ko.md) · [외부 알림](external-notifications.ko.md)

**038–059 업그레이드**. DB와 파일을 함께 백업하세요. 기존 컨트롤러의 신규 실행을 멈추고 웹 초기화 컨테이너가 059까지 적용했는지 확인한 후 같은 버전의 컨트롤러와 워커를 사용하세요. MinIO 설치는 `python3 scripts/launch.py deploy`로 Ingress를 갱신합니다. 수동 설치에서는 기존 경로에 `/jobs`, `/notifications`, `/schedules`를 추가하고 `/internal`은 외부에 공개하지 마세요.

**078 업그레이드**. 마이그레이션 적용 후 웹, 컨트롤러와 프로필별 커스텀 워커 이미지를 함께 갱신하세요. 구버전 워커는 안전·차단 정책이 적용된 작업을 받을 수 없습니다. 기존 프로필과 프로필 없는 실행은 표준 모드로 유지됩니다.

**077 업그레이드**. 마이그레이션을 먼저 적용하세요. 이전 웹 버전은 파일 내용을 확인하지 않고 업로드를 재개할 수 있습니다. 업로드 요청을 잠시 중지하고 모든 웹 복제본을 교체한 다음 다시 열어 주세요. 기존 파일에는 영향이 없습니다. 이전에 중단된 업로드를 다시 선택하면 처음부터 전송합니다.

**076까지 업그레이드**. 069는 큰 파일 업로드용 테이블을, 070과 071은 품질 비교의 반복 정보와 신고에 공유한 파일을, 072는 Git 제안의 GitHub 풀 리퀘스트 정보를, 073과 074는 워크스페이스의 Git 연결 정보를, 075와 076은 관리자가 관리하는 내부망 Git 서버 목록과 서버 지문을 추가합니다. [저장소 연결](project-tools.ko.md#저장소-연결-켜기)은 설정하기 전까지 꺼져 있습니다. Git 발송 프로세스를 쓰고 있다면 웹과 함께 올리세요. 먼저 버킷에 AbortMultipartUpload 권한을 부여하세요. 같은 절차로 웹, 컨트롤러, 워커를 함께 올리세요. 068은 Git 제안의 파일 목록을 새 테이블로 옮기므로, 배포하는 동안 이전 웹의 변경 제안 화면은 잠시 오류가 날 수 있습니다. API를 켰다면 새 권한은 새로 발급한 토큰에만 적용됩니다.

**웹 복제본**. 설정 파일 최상위에 `"web_replicas": 2`를 추가하고 `python3 scripts/launch.py deploy`를 실행하세요(기본 1, 최대 20). 2 이상이면 노드 점검 중에도 웹이 남도록 PodDisruptionBudget을 함께 적용합니다. 배포할 때는 새 Pod가 준비된 뒤 이전 Pod가 멈추고, 처리 중인 요청은 60초까지 마칩니다. 브라우저 업로드는 새 Pod에서 이어지고, 파일 하나의 다운로드는 끊겨도 이어 받을 수 있습니다. 더 오래 걸리는 ZIP 다운로드와 API 업로드는 처음부터 다시 해야 합니다. 파일을 ReadWriteOnce PVC에 두면 복제본을 1로 유지하세요. [service.yaml](../deploy/service.yaml)의 CPU와 메모리는 시작값이므로 실제 부하에 맞추세요.

**스트림 서버(선택)**. 많은 프로그램이 API로 실행 상태를 받는다면 설정 파일 최상위에 `"event_streams": 300`을 추가하고 다시 배포한다. 값은 동시에 열 수 있는 스트림 수(최대 1000)이며, API와 개인 토큰을 켜야 한다. [streams.yaml](../deploy/streams.yaml)을 적용하고 `/api/v1/streams`를 연결하므로 스트림이 웹 스레드를 차지하지 않는다. 모든 스트림은 2초마다 한 번의 상태 조회를 함께 쓴다. 시험에서 스트림 1,000개는 메모리를 약 120 MiB 사용했다. 교체 배포 중에는 열린 스트림이 끝나고 클라이언트가 다시 연결한다. 제거하려면 설정을 지우고 다시 배포한 뒤 `kubectl -n analysis delete deployment,service streams`를 실행한다. 별도 프록시를 쓰면 `/api/v1/streams`를 `streams` 서비스로 보내고, 응답 버퍼링을 끄고, 데이터가 없는 시간을 60초 이상 허용한다.

새 한도와 권한 기록 자동 삭제는 기본적으로 꺼져 있습니다. [조직 한도](organization-quotas.ko.md)는 별도 동기화합니다. [API와 웹훅](integration-api.ko.md)은 선택 기능입니다. API를 사용할 때만 웹 환경의 `TRACEPILOT_INTEGRATION_API=true`와 Ingress의 `/api/v1`을 함께 설정하세요. 웹훅은 별도 발송 프로세스가 필요합니다.

계정 상태 연동, API 쓰기, 대용량 입력 지연 전송, Git 변경 제안은 개별적으로 켜야 합니다. 기본값으로 먼저 배포한 뒤 아래 가이드에 따라 필요한 항목만 활성화하세요.

[계정 관리](account-lifecycle.ko.md) · [실행 모드](execution-modes.ko.md) · [워크플로](workflows.ko.md) · [API와 웹훅](integration-api.ko.md) · [워커 입력](runtime-inputs.ko.md) · [프로젝트 도구](project-tools.ko.md)


MinIO 설치에서는 `python3 scripts/launch.py verify`가 공개 HTTPS 주소에서 실제 사용자 인증 후 새 저장공간을 만들고 동봉된 `sales.csv`를 업로드·다운로드하여 바이트를 비교한다. 매번 새 공간이 생성된다. 출력된 주소 또는 PVC 설치에서 만든 공간에서 파일을 선택하고 **선택 파일로 대화**를 눌러 월별 매출 표와 선 차트를 요청한다. 결과 확인 후 새로고침하여 후속 질문과 보고서 게시·열기를 확인한다. 이 단계는 실제 모델을 호출하므로 비용이 발생할 수 있다.

실제 모델과 분석 Job까지 검증하려면 `python3 scripts/launch.py verify --run-analysis`를 실행한다. 전용 임시 워크스페이스에 예제 CSV와 분석 스크립트를 올리고, 대화로 스크립트를 실행한 뒤 내려받은 report.json의 월별 금액과 총 4,300,000원을 확인한다. 성공하면 검증 공간을 삭제하고, 실패하면 원인 확인을 위해 공간을 남긴다. 실행 대기 한도는 기본 600초이며 `--run-timeout 900`처럼 조정할 수 있다.

분기 링크, 워크스페이스 변경 알림, 기억 기능은 마이그레이션 026~028을 사용한다. 워커가 실행 입력에서 기억과 변경 알림을 읽고 기억 제안을 반환하므로 동일 릴리스의 웹·워커 이미지와 함께 적용한다. 분기 복사본에 공유 미리보기 저장소가 필요한지 판단하려면 복제 DB나 사용량이 적은 시간에 읽기 전용 쿼리 `psql "$DATABASE_URL" -f scripts/branch_copy_usage.sql`을 실행한다.

권한 변경 기록은 마이그레이션 037(`workspace_audit`)을 사용합니다. 일치하는 웹 이미지와 함께 배포하세요.

워크스페이스 대화 공유는 마이그레이션 036(`analysis_session.shared_at`)을 사용합니다. 일치하는 웹 이미지와 함께 배포하세요.

프로젝트 역할(프로젝트 관리자)은 마이그레이션 029를 사용합니다. 일치하는 웹 이미지와 함께 배포하세요.

실행 시간과 파일 버전 기능은 마이그레이션 024~025와 동일 릴리스의 웹·컨트롤러·워커 이미지를 적용해야 한다. 기동 진단에 필요한 실행 네임스페이스의 Pod 목록 조회 권한은 `deploy/platform.yaml`의 컨트롤러 Role을 다시 적용해 반영한다. **시스템 설정**에서 기동 상태와 최근 실행의 단계별 중앙값을 확인할 수 있다.

업그레이드 전 PostgreSQL과 파일 저장소를 함께 백업하고 복원 절차를 확인한다. 웹 initContainer는 DB advisory lock을 잡고 아직 적용되지 않은 `db/`의 번호별 SQL을 `schema_migrations`에 기록하며 적용한다. 기존에 001 SQL을 수동 적용한 DB는 스키마를 확인한 뒤 해당 파일명을 기록하거나 빈 DB에서 시작한다. 새 web·worker 이미지 태그를 함께 배포하고 마이그레이션과 rollout, 파일 왕복 및 분석을 확인한다. PVC 설치에서는 수동 매니페스트와 PVC 패치를 유지한다. 연결 토큰을 복원하려면 `CONNECTION_SECRET`을 사용했다면 그 키도 안전하게 보관한다. 생략 시 `WORKER_SECRET`을 사용하므로 해당 키를 보관한다.

## 문제가 발생하면

| 증상 | 확인할 곳 |
|---|---|
| web rollout 실패 | kubectl -n analysis logs deployment/web -c migrate 로 DB 접속·DDL 권한 확인 |
| ImagePullBackOff | Pod 이벤트에서 이미지 태그, 레지스트리 권한, 노드 아키텍처 확인 |
| HTTPS 접속·POST 실패 | DNS·인증서·Ingress host, 브라우저 origin과 PUBLIC_ORIGIN 일치 여부 확인 |
| 파일 업로드 실패 | web 로그, MinIO API endpoint와 버킷 리전·쓰기 권한 확인. Ingress 본문 크기 제한도 업로드 경로에서 최소 1025 MiB로 설정한다(파일 1 GiB와 multipart 부가 정보). |
| 요청이 대기 중이거나 분석 실패 | controller 로그와 analysis-runs의 Job·Pod 이벤트에서 런타임, 용량, 이미지 및 DNS 확인. 모델 응답 오류는 웹에서 모델 URL 및 키 확인 |

진단용 kubectl 명령에도 설정 파일의 context를 `--context`로 지정한다. PostgreSQL과 버킷을 함께 백업해야 파일 목록과 실제 파일을 함께 복원할 수 있다.

## 폐쇄망 분석 워커 배포

인터넷에 접근할 수 있는 빌드 환경 또는 내부 패키지 미러에서 대상 노드 아키텍처용 web·worker 이미지를 준비한다. 두 이미지를 폐쇄망 레지스트리에 반입하고 설치 설정의 `web_image`와 `env.WORKER_IMAGE`를 해당 태그로 지정한다. `env.MODEL_URL`은 웹 서비스에서 접근할 수 있고 도구 호출을 지원하는 내부 모델 서버의 Chat Completions 주소로 설정한다. 설치 시 `build`를 생략하고 `check`와 `deploy`를 실행한다.

워커 이미지는 파일 서명을 확인하는 `file`, pandas, PyArrow, Excel 리더, Pillow, XML·YAML·PDF·Word·PowerPoint 리더와 Python 표준 라이브러리를 포함한다. Pi는 원본 파일을 열고 로컬에서 Python을 실행하며 오류 출력을 다음 모델 호출에 전달한다. 형식 판별과 분석에는 인터넷 검색이 필요하지 않다. PDF에서 추출할 텍스트가 없거나 전용 포맷이 암호화된 경우 등은 사용할 수 있는 도구와 파일 내용에 따라 분석 범위가 달라진다.

사내 전용 포맷용 리더는 워커 이미지에 추가해 배포할 수 있다. 기본 워커 이미지를 기반으로 `USER root`를 지정하고, 준비된 wheel과 의존성을 복사한 뒤 `python -m pip install --no-index --find-links=/wheels 패키지명`을 실행한다. 마지막에 `USER 10001`로 복귀한다. 이미지를 반입하기 전에 아래 명령으로 외부 네트워크 없이 Python과 주요 파서가 동작하는지 확인할 수 있다.

    docker run --rm --network none --entrypoint python WORKER_IMAGE -c 'from io import BytesIO; import pyarrow as pa, pyarrow.parquet as pq; stream=BytesIO(); pq.write_table(pa.table({"value":[2,3]}),stream); stream.seek(0); assert sum(pq.read_table(stream)["value"].to_pylist())==5'

## 내부 패키지 저장소

운영자가 [런타임 저장소 예제](../deploy/runtime-registries.example.yaml)의 주소와 IP를 환경에 맞게 수정해 `analysis-runs` 네임스페이스에 적용한다. 기본 네트워크 정책은 저장소 접근을 허용하지 않는다. 예제 정책은 기존 정책에 허용 대상을 추가하며, CNI의 정책 적용 여부와 실제 게이트웨이 주소를 확인해야 한다.

컨트롤러의 `analysis-config` Secret에 다음 선택 항목을 설정한다. MinIO 설치에서는 로컬 설정의 `env`에 문자열로 추가하고 재배포한다. 수동 설치에서는 Secret을 갱신하고 컨트롤러를 재시작한다. ConfigMap은 `analysis-runs`에 있어야 한다.

| 설정 | ConfigMap 키 | 용도 |
|---|---|---|
| `RUNTIME_PIP_CONFIG_MAP` | `pip.conf` | pip 설정 |
| `RUNTIME_NPM_CONFIG_MAP` | `npmrc` | npm 설정 |
| `RUNTIME_CA_CONFIG_MAP` | `ca-bundle.crt` | pip, Python HTTP 클라이언트, Node.js 인증서 번들 |

예를 들어 `kubectl --context <context> -n analysis-runs create configmap runtime-ca --from-file=ca-bundle.crt=/path/to/ca-bundle.crt`로 CA를 생성하고 `RUNTIME_CA_CONFIG_MAP`을 `runtime-ca`로 설정한다. 필요한 경우 공인 CA와 사내 CA를 함께 포함한다. 설정은 새 작업에 적용되고 참조한 ConfigMap이나 키가 없으면 Pod가 시작되지 않는다. MCP 테스트 작업에는 적용되지 않는다.

사용자 코드가 이 설정을 읽을 수 있으므로 공용 비밀번호나 토큰을 넣지 않는다. 읽기 전용 익명 미러나 자격 증명을 별도로 관리하는 게이트웨이를 사용한다. 사용자는 패키지 관리자 설정을 변경할 수 있으므로 허용 목적지는 네트워크 정책으로 제한한다. 이미지 빌드는 별도이며 내부 빌드 환경이나 사전 준비한 이미지를 사용한다. 배포 후 승인된 작은 패키지를 각각 설치하는 분석 작업으로 연결을 확인한다.

### 프로필별 패키지 설치 정책

**시스템 설정 → 런타임 프로필 → 추가 또는 편집 → 패키지 설치**에서 관리자가 pip와 npm을 따로 설정합니다. 저장한 정책은 새로 제출하는 작업부터 적용됩니다. 대기 중이거나 실행 중인 작업은 제출 당시 정책을 유지합니다.

| 모드 | pip | npm |
|---|---|---|
| 표준 | 기존 설정 사용 | 기존 설정 사용 |
| 안전 | wheel만 허용하고 소스 빌드와 편집 가능 설치 거부 | 설치 스크립트 생략. 명시적인 프로젝트 스크립트 실행 가능 |
| 차단 | 로컬 파일을 포함한 설치와 복원 거부 | 설치, 복원, npx 패키지 실행과 확장 패키지 압축 파일 설치 거부 |

예를 들어 분석 전용 환경은 **pip 안전 + 사내 PyPI**, **npm 차단**으로 설정하세요. 저장소의 **사용 안 함**은 인덱스와 온라인 조회만 끕니다. 로컬 패키지 설치까지 제한하려면 설치 정책에서 차단을 선택하세요. 차단된 관리자의 저장소 설정 파일은 마운트되지 않습니다. 진단에서는 해당 관리자의 패키지명 칸을 비우세요.

정책은 실행의 기본 패키지 명령과 복원 도구에 적용됩니다. 임의 코드, 별도 인터프리터, 직접 다운로드까지 통제하려면 네트워크 정책으로 외부 통신을 제한하고 승인된 이미지와 저장소만 허용하세요. 다른 프로필을 선택할 수 있는 사용자에게는 해당 프로필의 정책이 적용되므로 기본 프로필과 워크스페이스 접근 범위도 점검하세요.

### 프로필별 패키지 저장소 선택

승인한 저장소마다 실행 네임스페이스에 위 표의 키를 사용하는 ConfigMap을 만든다. 설치 설정 파일의 `env` 객체에 아래 항목을 추가한다. 수동 설치에서는 이스케이프를 해제한 JSON 문자열을 `analysis-config`의 `RUNTIME_REGISTRIES_JSON` 값으로 지정한다.

```json
{
  "RUNTIME_REGISTRIES_JSON": "{\"pip\":{\"science\":\"pip-science\",\"general\":\"pip-general\"},\"npm\":{\"frontend\":\"npm-frontend\"}}"
}
```

웹과 컨트롤러를 함께 재배포하고 **시스템 설정 → 런타임 프로필**에서 pip와 npm 저장소를 각각 선택한다. 예를 들어 pip에서 `science`를 선택하면 `pip-science`의 `pip.conf`를 연결한다. npm을 배포 기본값으로 두면 `RUNTIME_NPM_CONFIG_MAP`을 사용한다. 카탈로그를 설정하지 않아도 기존 기본값을 사용할 수 있다. 별칭은 영문자나 숫자로 시작하며 영문자, 숫자, 마침표, 밑줄, 하이픈으로 1~64자까지 지정한다.

분석과 진단 모두 Job 생성 시점에 저장한 별칭을 조회한다. 저장소를 폐기할 때는 프로필을 변경하고 대기 중인 작업이 끝난 뒤 별칭을 삭제한다. 별칭이 사라진 작업은 다른 저장소로 전환하지 않고 실패한다. CA 번들, 공용 캐시와 네트워크 정책은 모든 프로필이 공유한다. 별칭은 패키지 도구의 설정에 사용하며 목적지 접근 권한은 클러스터 정책으로 제한한다.

### 실행 중인 에이전트의 pip 및 npm 설정 확인

컨트롤러와 워커를 함께 업데이트한 후 새 작업을 시작하세요. ConfigMap을 선택하면 `/etc/tracepilot/pip.conf`가 읽기 전용으로 마운트됩니다. 관리자 화면에서 등록한 저장소는 실행별 임시 디렉터리에 전용 `pip.conf`를 만듭니다. **사용 안 함**은 `PIP_CONFIG_FILE=/dev/null`, `PIP_NO_INDEX=1`로 설정됩니다.

마운트한 파일의 옵션은 이미지나 런타임 환경변수의 같은 옵션보다 우선합니다. 파일에 `index-url`이 있으면 상속된 `PIP_EXTRA_INDEX_URL`, `PIP_NO_INDEX`, `PIP_TRUSTED_HOST`, `PIP_FIND_LINKS`도 제거됩니다. 필요한 신뢰 설정은 파일에 작성하세요. 공용 wheel 캐시가 설정되어 있으면 캐시에서 설치될 수 있습니다. 네트워크 접근 제한은 별도로 적용하세요.

새 작업의 첫 번째 **런타임 환경** 항목을 펼치면 프로필 이름과 설정 한도, Python·pip·Node.js 버전, 패키지 설정 파일, 프록시와 CA 변수의 설정 여부가 표시됩니다. 워커 로그에도 프로필 이름을 제외한 요약이 출력됩니다. **저장소 주소 일치**는 pip에서 읽은 주소와 파일의 주소가 같다는 의미입니다. 실제 연결과 설치는 패키지 저장소 진단에서 확인하세요.

npm ConfigMap의 `npmrc` 키는 `/etc/tracepilot/npmrc`에 마운트됩니다. 관리자 화면에서 등록한 설정은 `$HOME/.npmrc`에 저장되며 **사용 안 함**은 npm을 오프라인으로 실행합니다. 마운트 파일의 `registry`, `fetch-timeout`, `fetch-retries`는 같은 옵션의 환경변수보다 우선합니다. `registry`를 지정하면 상속된 `offline`과 `strict-ssl` 환경변수도 제거됩니다.

**npm · 저장소 주소 일치**는 실행 시작 시 전용 홈 디렉터리에서 npm이 읽은 주소가 파일과 같다는 뜻입니다. 주소와 인증 정보는 표시하지 않습니다. 제한 시간은 밀리초 단위입니다. 프로젝트별 `.npmrc`나 명령행 옵션에 따라 실제 작업 중의 설정은 달라질 수 있습니다.

아래 명령은 에이전트의 Bash 도구에서 실행하세요. `kubectl exec`로 연 별도 셸은 Pi 실행 시 생성된 환경변수를 상속하지 않을 수 있습니다.

```sh
printf '%s\n' "$PIP_CONFIG_FILE"
npm config get fetch-timeout fetch-retries offline
python -m pip --version
python -m pip config list | grep -E '^(global|install|:env:)\.(retries|timeout)='
```

가상환경과 파일에 지정한 옵션을 확인하세요. 인증 정보가 포함될 수 있으므로 설정 전체를 공유하지 마세요. Pi CLI와 개발 의존성을 설치하고 마이그레이션을 적용한 별도 테스트 DB에서 `PYTHONPATH=. python tests/runtime_pip.py`를 실행하면 두 경로를 검증합니다. 로컬 모의 모델과 테스트용 wheel 및 npm 저장소를 사용하며, 인덱스 환경변수를 제거한 상태에서도 재설치합니다.

### 시스템 설정에서 저장소 추가

관리자가 고유한 별칭을 지정한 뒤 저장소 주소만 붙여 넣거나 `pip.conf` 또는 `.npmrc` 내용을 입력하고 승인된 패키지 설치 테스트에 성공하면 설정을 저장할 수 있다.

저장소 등록 테스트는 런타임 작업과 같은 방식으로 생성한 설정 파일을 사용하며 기본 패키지 ConfigMap과 공용 캐시는 사용하지 않는다. 기본 워커가 HTTP GET으로 패키지 메타데이터를 조회한 뒤 패키지를 설치한다. pip는 의존성을 제외한 wheel을 설치하고 npm은 설치 스크립트를 실행하지 않는다. 프로필 진단으로 선택한 워커 이미지에서 전체 설치를 확인한다.

메타데이터 조회 제한 시간은 5초와 워커의 남은 시간의 20% 중 더 짧은 값이다. 소켓 시간 초과나 HTTP 408 또는 504는 경고로 처리하고 설치를 시도한다. pip 또는 npm이 실제로 패키지를 설치해야 저장할 수 있다.

Kubernetes Job의 기본 제한 시간은 60초이며 워커는 이 중 5초를 예비 시간으로 남긴다. 패키지 관리자의 제한 시간과 재시도 설정은 남은 실행 시간 안에서만 적용된다. 설치도 시간 초과로 실패하면 `kubectl -n analysis-runs describe job <job-name>`으로 제한 시간과 이벤트를 확인하고 Pod 시작 지연과 미러 응답 지연을 점검한다.

다른 메타데이터 조회 오류가 발생하면 저장소 주소, 패키지 이름과 네트워크 접근 권한을 확인한다. PyPI 패키지 설치에 실패하면 워커의 Python 버전과 플랫폼에 맞는 wheel이 있는지 확인한다. 두 저장소 유형 모두 런타임 NetworkPolicy가 저장소와 다운로드 서버의 실제 TCP 포트를 허용해야 한다.

```ini
[global]
index-url = https://packages.example.internal/pypi/simple/
timeout = 30
retries = 2
```

```ini
registry=https://packages.example.internal/npm/
strict-ssl=true
audit=false
fund=false
```

최대 8192자까지 ASCII 문자로 작성한다. 주석과 들여쓰기 없이 한 줄에 한 항목만 입력한다. pip는 `[global]`과 `index-url`이 필수이며 `timeout`(1~600초), `retries`(0~10), `disable-pip-version-check`(true 또는 false)를 추가할 수 있다. npm은 `registry`가 필수이며 `strict-ssl=true`, `audit`와 `fund`(true 또는 false), `fetch-timeout`(1~600000밀리초), `fetch-retries`(0~10)를 지원한다. 주소에서 인증 정보와 쿼리, 프래그먼트를 제외한다. 파일 내용은 PostgreSQL에 저장되고 워커에 노출되므로 인증은 패키지 게이트웨이에서 처리한다. 배포 설정과 관리자 등록 항목에는 서로 다른 별칭을 사용한다.

HTTPS를 권장한다. 신뢰할 수 있는 내부 저장소에서 HTTP만 지원한다면 `http://packages.internal:8081/pypi/simple/` 또는 `http://packages.internal:8081/npm/` 같은 주소를 입력한다. HTTP 다운로드는 암호화되지 않아 전송 중 변조될 수 있다.

HTTP PyPI 주소가 `http://packages.internal:8081/pypi/simple/`이면 `pip.conf`에 `trusted-host = packages.internal` 또는 `trusted-host = packages.internal:8081`을 추가할 수 있다. 호스트와 명시한 포트는 `index-url`과 일치해야 한다. 포트나 항목 전체를 생략해도 이 예시에서는 해당 호스트의 8081 포트만 신뢰한다. HTTPS에서는 `trusted-host`를 제외한다. 런타임 NetworkPolicy에 실제 목적지 IP와 TCP 포트(예시에서는 8081)를 허용한다. 패키지를 별도 서버에서 내려받는다면 해당 서버의 IP와 포트도 허용한다.

관리자가 등록한 파일 내용은 요청 제출 시점에 저장하고 워커의 임시 디렉터리에 전용 파일로 만든다. 저장소를 사용하지 않도록 선택하면 해당 패키지 관리자의 기본 저장소와 자동 캐시 사용을 해제하고 `PIP_NO_INDEX=1` 또는 `NPM_CONFIG_OFFLINE=true`를 설정한다. 사용자 코드가 설정을 바꿀 수 있으므로 네트워크 접근은 별도로 제한한다.

## 대용량 파일

파일당 1 GiB까지 업로드할 수 있다. 브라우저는 5 MiB보다 큰 파일을 5 MiB씩 나눠 보내고, 웹이 교체되거나 연결이 끊겨도 다음 부분부터 이어서 보낸다. 각 부분은 S3 멀티파트 업로드나 PVC의 `.part` 파일에, 진행 상태는 DB에 저장하므로 다른 웹 복제본에서도 이어진다. 완료되지 않은 업로드는 24시간 뒤 새 업로드가 시작될 때 정리한다. 이때 버킷의 AbortMultipartUpload 권한이 필요하며, 새 업로드가 없을 때를 대비해 미완료 멀티파트 업로드를 7일 뒤 지우는 버킷 수명 주기 규칙을 함께 권장한다.

API의 파일 업로드는 한 번의 multipart 요청으로 받는다. 웹은 multipart 파일을 임시 디스크에 스풀하고 PVC에 복사하거나 S3 멀티파트 업로드로 저장한다. 웹 Pod의 임시 디스크에는 동시에 전송하는 대형 파일들의 합계만큼 여유가 필요하다. 설치 도구가 생성하는 Ingress에는 ingress-nginx 본문 크기 1025m와 요청 버퍼링 비활성화 설정이 포함된다. 다른 Ingress나 앞단 프록시에서는 해당 제품의 본문 크기·시간 제한을 설정한다.

API 클라이언트가 기존 파일을 교체하려면 먼저 `POST /storage/{id}/files/check`에 `{"folder":"","paths":["sales.csv"]}` 형태의 JSON을 보낸다. 응답의 `conflicts` 객체에는 기존 상대 경로와 버전 토큰이 들어 있다. 사용자가 교체를 승인하면 이 객체를 JSON 문자열로 인코딩해 `POST /storage/{id}/files`의 multipart `replacements` 필드에 넣고 `folder`, `file`과 함께 전송한다. 인증된 POST 요청에는 설정된 `PUBLIC_ORIGIN`과 일치하는 `Origin` 헤더가 필요하다. 기존 파일의 토큰이 없거나 확인 후 파일이 바뀌면 HTTP 409가 반환되므로 현재 파일을 확인한 뒤 다시 시도한다. 자동 교체를 사용하던 기존 업로드 연동도 이 절차로 변경한다.

분석 Job은 공간 전체를 준비하므로 입력·중간 파일·산출물의 합이 작업 디스크 안에 들어야 한다. 기본 분석 작업 공간은 4 GiB이고 기존 워크스페이스 PVC 용량은 자동 확장되지 않는다. 워커 메모리 기본 한도는 1 GiB이므로 대형 CSV나 Parquet은 배치·행 그룹 단위로 처리한다. API로 보내던 업로드가 중단되면 해당 파일을 처음부터 다시 보낸다.

실제 경계값 회귀 검사는 전용 빈 DB에 마이그레이션을 적용한 후 저장소 루트에서 `PYTHONPATH=. python tests/large_file.py`로 실행한다.  로컬 파일 저장 모드에서는 테스트용 임시 디스크 여유 공간을 6 GiB 이상 확보한다.

## 사용자와 연결 관리

`USERS_JSON`은 사용자 ID를 Werkzeug 호환 비밀번호 해시에 매핑한 JSON 객체이고, `ADMIN_USERS_JSON`은 그중 관리자 ID의 배열이다. 추가 계정의 해시는 웹 의존성이 설치된 환경에서 다음 명령으로 생성한다.

```sh
python -c 'from getpass import getpass; from werkzeug.security import generate_password_hash; print(generate_password_hash(getpass()))'
```

설정에서 두 JSON 값을 문자열로 저장한다. MinIO 설치는 설정을 수정한 뒤 다시 배포하고, 수동 설치는 Secret을 갱신한 뒤 해당 Deployment를 재시작한다. 사용자별 연결 및 공용 모델·도구 등록 방법은 [사용자 가이드](user-guide.ko.md)에 있다.

모든 워크스페이스에 읽기 권한을 부여하려면 선택적으로 `VIEWER_USERS_JSON`에 사용자 ID의 JSON 배열을 문자열로 지정한다. 예를 들어 `["auditor"]`를 사용할 수 있다. 해당 사용자는 별도로 인증할 수 있어야 한다. 통합 관리자와 통합 뷰어는 배포 설정으로 지정하며, 워크스페이스 구성원 권한은 소유자와 프로젝트 관리자가 웹에서 관리한다. 외부 인증을 사용하면 인증 제공자가 반환하는 고정 ID를 지정한다. [인증·조직도 연동](site-integration.ko.md)

배포 기본 모델이 이미지 입력을 지원하는 경우에만 `MODEL_IMAGE_INPUT=true`를 지정한다. **시스템 설정 → 런타임 제한 → 기본 모델 이미지 입력**에서 **배포 기본값**을 선택하면 이 환경 변수를 따르고 **켜기** 또는 **끄기**를 선택하면 해당 설정을 우선한다. 변경 사항은 다음 워커 요청부터 적용된다. 별도로 등록한 모델은 각 모델의 이미지 입력 설정을 유지한다.

배포에서 공용 카탈로그를 제공할 때는 [카탈로그 로더](../service/catalog.py)의 `MODELS_JSON`, `PI_PACKAGES_JSON`, `MCP_SERVERS_JSON`, `A2A_AGENTS_JSON` 형식을 따른다. 추가 pi 패키지는 워커 이미지 빌드 시 Dockerfile의 `PI_NPM_PACKAGES` 인수로 설치한다.

### 개인 MCP 및 A2A 연결

**관리자 콘솔 → 시스템 설정 → 연결 정책**(`/admin/system#connections`)에서 개인 MCP 및 A2A 엔드포인트 정책을 관리한다. 공용 연결과 모델에는 이 정책이 적용되지 않는다.

배포 기본값에서는 HTTP, 사설망, HTTP 인증 정보 전송을 허용하는 세 옵션이 모두 켜져 있고 웹 프로세스의 선택적 환경 변수 `PERSONAL_CONNECTION_ORIGINS`를 허용 목록으로 사용한다. 기본적으로 공개 HTTP 주소에는 인증 정보 없이 연결할 수 있다. 사설 IP 주소로 연결하거나 HTTP로 인증 정보를 보내려면 해당 옵션이 켜져 있어도 출처가 목록과 정확히 일치해야 한다. 옵션을 끄면 등록된 출처에도 해당 동작이 차단된다. 루프백 및 링크 로컬 주소는 계속 차단된다. HTTP에서는 전송 중에 인증 정보와 요청 데이터가 노출되므로 HTTPS를 권장한다.

콘솔에서 저장하면 정책 전체와 버전 번호가 PostgreSQL에 기록된다. 빈 목록을 저장해도 환경 변수보다 우선한다. 배포 기본값으로 초기화하면 다시 환경 변수를 사용한다. 저장과 초기화는 재시작 없이 다음 요청부터 적용되며 진행 중인 스트림은 유지된다.

출처는 `scheme://host[:port]` 형식으로 정확히 지정하고 쉼표로 구분한다. 와일드카드, 경로, 끝의 슬래시는 넣지 않는다. 등록한 출처의 모든 경로가 모든 사용자에게 허용된다. MinIO 설치 도구를 사용한다면 다음 예시처럼 설정 파일의 `env`에 항목을 추가하고 다시 배포한다.

```json
"PERSONAL_CONNECTION_ORIGINS": "https://tools.internal.example,http://10.20.30.40:8080"
```

Kubernetes에 수동으로 설치했다면 `analysis` 네임스페이스의 `analysis-config` Secret을 갱신한 뒤 `kubectl -n analysis rollout restart deployment/web`을 실행한다. Docker에서는 웹 컨테이너를 시작할 때 `--env`로 환경 변수를 전달한다.

## 개발용 검증 환경

### 패키지 저장소 검증

스크립트마다 별도의 빈 PostgreSQL 테스트 DB를 준비하세요. 활성 가상환경에 `requirements-dev.txt`를 설치하고 Playwright에서 Chromium을 실행할 수 있도록 준비하세요. 기존 Chromium을 사용하려면 `CHROMIUM_PATH`를 지정하세요. OpenSSL, Node.js, npm도 필요합니다. `DATABASE_URL`을 테스트 DB로 설정한 뒤 저장소 루트에서 실행하세요.

```sh
python -m service.migrate
PYTHONPATH=. python tests/registry_integration.py
```

이 검사는 도움말에서 네 가지 예시를 읽고 주소를 로컬 HTTP·HTTPS 미러로 바꿉니다. 패키지 조회 실패, wheel 호환성, 등록, 프로필 선택과 새 워커 환경에서의 설치를 검증합니다. Job 명령은 로컬에서 실행합니다. 배포 환경에서는 **패키지 저장소 진단**에서 저장한 프로필을 선택하고 내부 미러의 패키지를 테스트하세요. 공용 캐시를 사용하는 경우 미러 로그에서 실제 다운로드 여부도 확인하세요.

다국어 도움말의 데스크톱 및 모바일 검사는 별도의 빈 DB에 마이그레이션을 적용한 뒤 `PYTHONPATH=. python tests/registry_help.py`로 실행하세요.

### 실제 저장소 검증

별도의 빈 테스트 DB에 마이그레이션을 적용하세요. 이 검사는 Chromium으로 관리자 화면을 열고 임시 환경에서 실제 패키지를 설치한 뒤 저장과 재조회를 확인합니다. 테스트 호스트의 네트워크, 프록시, 신뢰 인증서를 사용하므로 클러스터의 통신 허용 여부는 배포 환경에서 확인해야 합니다. 접근이 허용된 환경에서 신뢰할 수 있는 패키지를 사용하세요. 주소에 인증 정보를 포함하지 마세요.

```sh
PYTHONPATH=. python tests/live_registries.py --pip-url http://packages.internal:8081/pypi/simple/ --pip-package requests
```

npm은 `--npm-url`과 `--npm-package`를 사용하세요. 지정한 저장소만 검사합니다. 공식 PyPI와 npm 두 곳을 검사하려면 새 테스트 DB에서 `PYTHONPATH=. python tests/live_registries.py --public`을 실행하세요.

### 기타 검사

Python 3.11 이상 가상환경에서 `python -m pip install -r requirements.txt`로 웹 의존성을 설치한다. 별도 테스트 PostgreSQL을 준비하고 `DATABASE_URL`을 그 DB로 지정한 뒤 [스키마 및 SQL 검사](../db/README.ko.md)를 실행한다. 권한과 복구 검사는 각각 전용 테스트 DB에서 `PYTHONPATH=. python tests/workspace_access.py`와 `PYTHONPATH=. python tests/recovery.py`로 실행한다. 전체 분석 흐름을 확인하는 `tests/smoke.py`에는 [워커 이미지](../Dockerfile)의 pi CLI와 분석 패키지도 필요하다. 브라우저와 외부 연동 검사의 실행 조건은 [개발 지침](../AGENTS.md)을 참고한다.

실행 중 입력을 지원하려면 같은 커밋에서 웹과 워커 이미지를 빌드하고 컨트롤러 재시작 전에 마이그레이션을 적용하세요. 각 워커는 로컬에서 pi RPC 프로세스를 실행하고 기존 내부 웹 API를 폴링합니다. PostgreSQL에 대기 중인 입력과 대화 체크포인트 식별자를 보관합니다. 확장 기능이 사용자 응답을 기다리는 시간도 Kubernetes 분석 Job에 설정한 제한 시간(기본 900초)에 포함됩니다.

`tests/live_rpc.py`, `tests/pi_recovery.py`, `tests/branches.py`는 각각 별도의 마이그레이션된 테스트 데이터베이스에서 실행하세요. 앞의 두 테스트는 워커 CLI, 로컬 HTTP 모델 픽스처와 루프백 소켓을 사용합니다. 의존성을 설치한 뒤에는 모델 공급자 인증 정보나 인터넷 연결 없이 검증할 수 있습니다.

대화형 확장은 pi 1.7.0으로 검증했습니다. 사용자 입력은 명령이나 도구 핸들러에서 요청하세요. 이 버전에서 최초 `session_start` 훅은 CLI가 RPC 입력을 읽기 전에 실행되므로 여기서 사용자 응답을 기다리면 진행이 막힙니다.

마이그레이션 021이 시스템 설정을 PostgreSQL에 저장할 테이블을 생성합니다. 관리자가 처음 저장하기 전에는 전체 런타임 한도로 `MAX_JOBS` 값(기본 8)을 사용합니다. 분석과 MCP stdio 테스트의 초기 제한 시간은 각각 900초와 60초입니다. 설정이 실제 배정에 반영되도록 웹과 컨트롤러를 함께 업데이트하세요.

시스템 설정의 런타임 사용 현황은 현재 실행 중인 작업과 최근 24시간 동안 완료된 작업을 제출 시점의 프로파일별로 집계합니다. 총 실행 시간에는 시작 및 종료 시각이 기록된 완료 작업만 포함됩니다. 실행 중인 CPU와 메모리 수치는 작업에 설정된 제한의 합계이며 실제 사용량이나 예약된 용량이 아닙니다. 프로파일이 없는 이전 작업은 기본 런타임으로 집계합니다. 복사된 브랜치 이력은 제외하며 서비스의 이력 보존 기간을 따릅니다. 아래의 선택적 Kubernetes Metrics Server 수집을 활성화하면 서비스에서도 실제 사용량을 확인할 수 있습니다.

Metrics Server가 설치되어 있다면 운영자는 `kubectl top pods -n analysis-runs -l app=analysis-run --containers`로 현재 사용량을 확인할 수 있습니다. 이력은 클러스터의 Prometheus에서 kubelet/cAdvisor를 수집하고 `container_cpu_usage_seconds_total`, `container_memory_working_set_bytes`를 `analysis-runs` 네임스페이스와 `analysis` 컨테이너로 필터링합니다. Pod와 Job의 연결 및 보존 기간은 클러스터 모니터링 구성에 따릅니다. TracePilot 자체 집계에는 Kubernetes 메트릭 조회 권한이 필요하지 않습니다.

서비스에서 현재 CPU와 메모리 사용량을 확인하려면 Metrics Server를 설치하고 `kubectl apply -f deploy/runtime-metrics-rbac.example.yaml`을 실행합니다. 네임스페이스 Role은 Pod 메트릭 목록 조회만 허용합니다. 기본적으로 수집을 활성화하려면 운영자 배포 설정의 `env.RUNTIME_METRICS_ENABLED`를 `true`로 지정하고 다시 배포합니다.

**시스템 설정 → 런타임 제한 → 런타임 메트릭 수집**에서 **배포 기본값**을 선택하면 `RUNTIME_METRICS_ENABLED`를 따릅니다. **켜기** 또는 **끄기**를 선택하면 재배포 없이 해당 설정을 우선합니다. 변경 사항은 약 30초 간격으로 돌아오는 다음 컨트롤러 수집 주기부터 적용됩니다.

컨트롤러는 Job UID가 일치하고 메트릭이 제공되는 실행 중인 분석 컨테이너만 집계합니다. 화면에 수집 건수와 실행 건수, 가장 오래된 샘플 시각이 표시됩니다. 샘플이 누락되면 일부 작업만 반영되며 90초가 지난 샘플은 제외합니다. 실제 수치는 최근 관측값이며 이력상 최대값이 아닙니다. API 또는 RBAC가 없어도 분석은 계속되며 모니터링은 사용 불가로 표시됩니다.

## 런타임 업그레이드

마이그레이션 030, 032, 033, 034를 먼저 적용하고 웹과 컨트롤러, 워커 이미지를 함께 업데이트하세요. Ingress에는 `/runtime-profiles` 경로가 필요합니다. 공용 캐시는 실행 네임스페이스에 운영자가 준비한 PVC 이름을 `env.RUNTIME_PACKAGE_CACHE_PVC`에 지정하면 읽기 전용으로 연결됩니다. [캐시 구조와 크기 제한](runtime-dependencies.md) 및 [승인 이미지와 환경변수 설정](offline-build.md)을 참고하세요. 프로필 진단은 캐시만으로 설치가 성공할 수 있으므로 저장소 연결을 확인할 때는 캐시에 없는 승인 패키지를 사용하세요.
