# TracePilot

[English](README.md) | 한국어

화면은 일본어도 지원하며 브라우저 언어를 감지하고 언어 선택기를 제공합니다.

TracePilot은 팀이 웹에서 파일을 분석하고 결과를 공유하는 워크스페이스입니다. 파일이나 폴더를 올리고 대화에서 분석을 요청하면 Kubernetes 작업이 파일을 읽고 코드를 실행합니다. 대화 옆에서 차트와 문서를 검토하고, 완성된 표·차트 보고서는 지정한 사용자에게 게시할 수 있습니다.

| 하고 싶은 일 | 시작할 곳 |
|---|---|
| GitHub에서 받은 소스를 Kubernetes에 설치하고 로그인까지 확인하기 | [설치·운영 가이드](docs/install-minio.ko.md) |
| 파일 업로드부터 첫 분석, 미리보기, 보고서 공유까지 따라 하기 | [사용자 가이드](docs/user-guide.ko.md) |
| 서비스 기능을 수정하고 관련 검사를 선택하기 | [개발 지침과 역할별 하네스](AGENTS.md) |

![라이트 테마에서 여러 대화와 공유 미리보기를 함께 사용하는 화면](captures/responsive-audit/06-group-tabs-light.png)

## 동작 구조

1. 웹 서비스가 사용자를 인증하고 워크스페이스 권한을 확인합니다. 분석 요청은 PostgreSQL 큐에 들어갑니다.
2. 컨트롤러가 실행별 Kubernetes Job을 생성합니다. 같은 워크스페이스의 요청은 순차 실행되고, 여러 워크스페이스는 설정된 동시 실행 한도 내에서 함께 처리됩니다.
3. 워커가 파일을 로컬 작업 경로에 준비하고 이전 대화 기록을 복원합니다. pi가 모델과 설정된 도구를 사용해 분석하며, 웹 화면에서 진행 상황과 산출물을 확인할 수 있습니다.
4. 성공한 실행의 변경 파일과 대화 기록이 반영됩니다. 새 분석 요청은 세션 만료를 30일 연장합니다. 워크스페이스 파일과 게시된 보고서는 세션과 별도로 보관됩니다.

배포에는 PostgreSQL, 파일 저장소(S3 호환 버킷 또는 PVC), 도구 호출을 지원하는 모델 엔드포인트, 웹·워커 이미지, 격리 작업을 실행할 Kubernetes 환경이 필요합니다. S3 경로는 설치 도구로 구성하며 PVC 경로의 수동 배포 절차는 설치 가이드에 있습니다.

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

저장소 루트에서 Python 3.11 이상으로 하네스 설정과 차트·보고서 계산을 확인할 수 있습니다.

```sh
python tests/dev_harness.py
PYTHONPATH=. python tests/charts.py
PYTHONPATH=. python tests/review.py
```

종단 간 검사는 전용 PostgreSQL, 웹 의존성, 실제 pi CLI와 분석용 Python 패키지가 필요합니다. 테스트 준비는 [설치 가이드](docs/install-minio.ko.md), 변경 범위별 검사 선택은 [개발 지침](AGENTS.md)을 참고하세요. 워커에 포함된 pi의 라이선스 고지는 [licenses/pi.txt](licenses/pi.txt)에 있습니다.
