# TracePilot

[English](README.md) | 한국어 · [설치 가이드](docs/install-minio.ko.md) · [사용자 가이드](docs/user-guide.ko.md) · [사내 인증·조직도 연결](docs/site-integration.ko.md) · [로드맵](docs/roadmap.ko.md)

화면은 일본어도 지원하며 브라우저 언어를 감지하고 언어 선택기를 제공합니다.

TracePilot은 팀이 웹에서 코딩 에이전트와 함께 파일을 분석하고 결과를 공유하는 자체 호스팅 워크스페이스입니다. 파일이나 폴더를 올리고 대화에서 분석을 요청하면 Kubernetes Job에서 pi와 Python이 작업합니다. 대화 옆에서 차트와 문서를 검토하고 완성된 보고서를 지정한 사용자에게 게시할 수 있습니다.

| 하고 싶은 일 | 시작할 곳 |
|---|---|
| GitHub에서 받은 소스를 Kubernetes에 설치하고 로그인까지 확인하기 | [설치·운영 가이드](docs/install-minio.ko.md) |
| 파일 업로드부터 첫 분석, 미리보기, 보고서 공유까지 따라 하기 | [사용자 가이드](docs/user-guide.ko.md) |
| 서비스 기능을 수정하고 관련 검사를 선택하기 | [개발 지침과 역할별 하네스](AGENTS.md) |

![TracePilot의 대화와 보고서 미리보기](captures/workspace-overview.png)

## 대화에서 실행과 결과 확인하기

- **기억** — 내 기억에 짧은 메모를 저장하면 이후 실행이 그 내용을 알고 시작합니다. 개인 메모는 내 모든 대화에, 워크스페이스 메모는 그 워크스페이스의 모든 대화에 적용되고 편집자와 함께 관리합니다. 어시스턴트에게 기억해 달라고 하면 답변 아래에 메모를 제안하며, 직접 승인해야 저장됩니다. 모든 실행의 프롬프트에 들어가므로 범위마다 4,000자까지 저장할 수 있습니다.
- **실행 상태** — 대화를 다시 열면 대기, 환경 준비, 실행, 사용자 응답 대기, 결과 저장 상태를 확인할 수 있습니다. 실패한 요청은 입력창으로 가져와 수정한 뒤 다시 보낼 수 있습니다.
- **결과 파일** — 답변 아래에서 생성된 파일을 미리보거나 다운로드할 수 있습니다. 실행 상세에는 모델, 추론 수준, 워커에 전달된 입력 파일 버전이 표시됩니다. 이후 다른 사람이 결과 파일을 교체하면 이전 답변에 변경 사실이 표시됩니다. [실행 상태와 결과 파일](docs/user-guide.ko.md#실행-상태와-결과-파일)

Ctrl/Cmd + Shift + P로 권한에 맞는 명령을 찾고 Ctrl/Cmd + K로 지난 분석을 검색하세요. 채팅에서 계획만 작성하거나, 바로 실행하거나, 삭제 전에 검토할 수 있습니다. 대화 하나에 여러 예약을 등록하고 성공한 분석으로 게시 보고서를 갱신할 수 있습니다.

[계정 관리](docs/account-lifecycle.ko.md) · [실행 모드](docs/execution-modes.ko.md) · [워크플로](docs/workflows.ko.md) · [API와 웹훅](docs/integration-api.ko.md) · [워커 입력](docs/runtime-inputs.ko.md) · [프로젝트 도구](docs/project-tools.ko.md) · [조직 한도](docs/organization-quotas.ko.md)

[예약과 결과 비교](docs/workflows.ko.md) · [지침·스킬·Git](docs/project-tools.ko.md) · [외부 알림](docs/external-notifications.ko.md)

## 동작 구조

```mermaid
flowchart LR
    Browser["브라우저"] <-->|HTTPS| Web["웹 서비스"]
    Web <-->|대화, 큐, 메타데이터| DB[("PostgreSQL")]
    Web <-->|파일 객체| Storage[("S3 호환 버킷 또는 PVC")]
    Web <-->|모델 API| Model["모델 엔드포인트"]
    Web <-->|원격 도구| Tools["MCP 및 A2A"]
    Controller["컨트롤러"] <-->|작업 관리| DB
    Controller -->|Kubernetes Job 생성| Worker["격리 워커 · pi와 Python"]
    Worker <-->|실행별 내부 API| Web
```

1. 웹 서비스가 사용자를 인증하고 워크스페이스 권한을 확인합니다. 분석 요청은 PostgreSQL 큐에 들어갑니다.
2. 컨트롤러가 실행별 Kubernetes Job을 생성합니다. 같은 워크스페이스의 요청은 순차 실행되고, 여러 워크스페이스는 설정된 동시 실행 한도 내에서 함께 처리됩니다.
3. 워커가 파일을 로컬 작업 경로에 준비하고 이전 대화 기록을 복원합니다. pi가 분석하며 진행 상황과 모델 요청, 결과를 실행별 자격 증명으로 내부 웹 API에 전달합니다. 웹 서비스는 선택한 모델에 연결합니다.
4. 성공한 실행의 변경 파일과 대화 기록이 반영됩니다. 새 분석 요청은 세션 만료를 30일 연장합니다. 만료 7일 전부터는 대화에 삭제 예정일이 표시되며, 새 요청 없이도 30일 더 보관할 수 있습니다. 이전 질문을 고치려면 "새 분기에서 질문 수정"을 누르세요. 그 턴 직전에서 대화가 분기되고 질문이 입력창에 다시 채워집니다. 완료된 턴에서 대화를 분기하면 원래 턴으로 돌아가는 링크가 남고, 원래 대화에는 분기 목록이 표시됩니다. 다음 실행에는 대화가 마지막으로 본 뒤 추가·변경·삭제된 워크스페이스 파일 목록이 전달되며, 분기 시점 이후의 변경도 포함됩니다. 워크스페이스 파일과 게시된 보고서는 세션과 별도로 보관됩니다.

배포에는 PostgreSQL, 파일 저장소(S3 호환 버킷 또는 PVC), 도구 호출을 지원하는 모델 엔드포인트, 웹·워커 이미지, 격리 작업을 실행할 Kubernetes 환경이 필요합니다. S3 경로는 설치 도구로 구성하며 PVC 경로의 수동 배포 절차는 설치 가이드에 있습니다.

S3 호환 저장소에서는 웹 서비스가 파일 객체를 관리하고 워커는 임시 작업 공간을 사용합니다. PVC 수동 배포에서는 웹 저장 볼륨과 워크스페이스별 런타임 PVC를 사용합니다. 워크스페이스 소유자와 프로젝트 관리자는 구성원 권한을 관리하며, 통합 관리자와 통합 뷰어는 별도로 설정합니다. [권한 안내](docs/user-guide.ko.md#파일과-권한)

## 배포 후 검증

다음 명령은 배포된 모델과 실제 분석 Job으로 예제 매출 데이터를 처리합니다.

```sh
python3 scripts/launch.py verify --run-analysis
```

생성된 보고서를 다시 내려받아 월별 금액과 총액 4,300,000원을 검증합니다. 성공하면 검증용 워크스페이스를 삭제하고, 실패하면 원인을 확인할 수 있도록 남겨 둡니다. 관리자는 **시스템 설정**에서 워커 기동 상태와 최근 실행의 단계별 소요 시간을 확인할 수 있습니다.

[모니터링](docs/monitoring.ko.md) · [예상 비용](docs/costs.ko.md) · [검증과 복구](docs/verification.ko.md)

## 저장소 안내

| 경로 | 내용 |
|---|---|
| [service/](service/) | 웹 API와 UI, 컨트롤러, 분석 워커, 모델·MCP·A2A 연결 |
| [db/](db/README.ko.md) | 번호순 스키마 마이그레이션과 작업 큐 검증 |
| [deploy/](deploy/) · [scripts/launch.py](scripts/launch.py) | Kubernetes 매니페스트, 설정 예시, 설치 및 파일 왕복 검수 |
| [examples/sales/](examples/sales/) | 첫 분석에 사용할 CSV와 표준 라이브러리로 월별 보고서를 생성하는 예제 |
| [tests/](tests/) | 기능, 권한, 복구, 브라우저, 대용량 파일, 외부 연동 회귀 검사 |
| [.codex/](.codex/) · [scripts/dev_harness.py](scripts/dev_harness.py) | 개발 작업 역할·모델 배정과 단일 역할 실행 도구 |

## 개발 환경에서 확인하기

[TracePilot checks](.github/workflows/checks.yml)는 `main` 푸시와 `main` 대상 PR에서 JavaScript, 별도 PostgreSQL의 워크스페이스 흐름, Chromium 다운로드·대기열 알림을 검사합니다. 배포 인증 정보는 사용하지 않습니다. 실패 시 병합을 막으려면 GitHub 저장소 규칙에서 이 검사를 필수로 지정하세요. 운영 반영 전에는 위의 스테이징 검증으로 실제 Kubernetes·저장소·모델 동작을 확인하세요.

저장소 루트에서 Python 3.11 이상으로 하네스 설정과 차트·보고서 계산을 확인할 수 있습니다.

```sh
python tests/dev_harness.py
PYTHONPATH=. python tests/charts.py
PYTHONPATH=. python tests/review.py
```

종단 간 검사는 전용 PostgreSQL, 웹 의존성, 실제 pi CLI와 분석용 Python 패키지가 필요합니다. 테스트 준비는 [설치 가이드](docs/install-minio.ko.md), 변경 범위별 검사 선택은 [개발 지침](AGENTS.md)을 참고하세요. 워커에 포함된 pi의 라이선스 고지는 [licenses/pi.txt](licenses/pi.txt)에 있습니다.
