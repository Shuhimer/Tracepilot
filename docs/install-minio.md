# GitHub 소스로 TracePilot 설치

GitHub의 **Code → Download ZIP**으로 받은 파일을 풀거나 저장소를 clone한다. 아래 명령은 저장소 루트에서 실행한다. 기본 설치 대상은 기존 Kubernetes 클러스터, PostgreSQL 데이터베이스 하나, MinIO 버킷 하나다. PostgreSQL은 저장공간·파일 소유권 정보, 대화 기록과 작업 대기열, 게시 보고서를 관리하고 MinIO는 업로드 파일과 생성 파일을 저장한다. 웹 로그인 계정은 Kubernetes Secret으로 공급한다. 작업마다 격리된 Job이 임시 공간에 파일을 받아 처리한다. MinIO 방식에는 개인별 PVC나 Redis가 필요하지 않다.

## 설치 전에 준비할 값

| 항목 | 준비할 내용 |
|---|---|
| 설치 컴퓨터 | Python 3.9 이상(scrypt 지원), Docker와 로그인된 이미지 레지스트리, 대상 클러스터에 연결되는 kubectl. 이미지를 별도로 공급하면 Docker 단계 생략 가능 |
| PostgreSQL | 전용 데이터베이스와 접속 URL. 웹·컨트롤러에서 접근 가능해야 하며 배포 계정의 DB 사용자는 테이블·함수·인덱스를 만들고 수정할 수 있어야 한다. 웹 시작 시 마이그레이션을 적용한다. |
| MinIO | 미리 만든 비공개 버킷, S3 API endpoint, 리전, 서비스용 access key와 secret key. 웹에서 버킷의 spaces/* 객체에 GetObject와 PutObject 권한이 필요하다. |
| 모델 | 웹에서 접근 가능한 OpenAI Chat Completions 호환 전체 URL, API key, 모델 ID |
| Kubernetes | 명시적인 kubeconfig context, 노드에 설치된 샌드박스 RuntimeClass, NetworkPolicy를 집행하는 CNI. 기본 DNS 정책은 kube-system의 k8s-app=kube-dns를 사용한다. 다른 DNS 구성이면 deploy/platform.yaml의 DNS 규칙을 맞춘다. |
| 외부 접속 | 서비스 전용 DNS 호스트와 HTTPS IngressClass, 해당 호스트 인증서가 들어 있는 analysis 네임스페이스의 TLS Secret. 필요하면 플랫폼 담당자가 analysis 네임스페이스를 먼저 만든다. 기존 와일드카드 라우팅이 내부 API를 노출하지 않는지 확인한다. |
| 이미지 | 노드 아키텍처에 맞는 web·worker 이미지 주소와 버전 태그. 클러스터 노드가 analysis와 analysis-runs 모두에서 pull 가능하게 레지스트리 권한을 준비한다. |

## 설정 파일 한 번 작성

    python3 scripts/launch.py init

첫 관리자 ID와 비밀번호를 입력한다. 도구가 비밀번호 해시와 워커 서명 키를 생성해 tracepilot.local.json에 기록한다. 파일은 새로 생성할 때 소유자 읽기·쓰기 권한으로 열며 기존 파일을 덮어쓰지 않는다. 운영 비밀로 보관한다. 저장소 밖에 둘 때는 모든 명령에 같은 `--config /path/to/config.json`을 추가한다.

생성된 파일에서 아래 값을 채운다. 전체 구조는 [설정 예시](../deploy/minio.example.json)에 있다.

| 설정 키 | 입력 예시 |
|---|---|
| context, ingress_class, tls_secret | prod-cluster, nginx, tracepilot-tls |
| web_image, env.WORKER_IMAGE | registry.company.net/analysis/web:v1, registry.company.net/analysis/worker:v1 |
| env.DATABASE_URL | postgresql://tracepilot:PASSWORD@postgres.db.svc:5432/tracepilot (비밀번호의 특수 문자는 URL 인코딩) |
| env.S3_ENDPOINT, env.S3_BUCKET | https://minio.company.net, tracepilot |
| env.AWS_ACCESS_KEY_ID, env.AWS_SECRET_ACCESS_KEY, env.AWS_DEFAULT_REGION | MinIO 서비스 계정 값과 버킷 리전 |
| env.MODEL_URL, env.MODEL_ID, env.MODEL_KEY | https://model.company.net/v1/chat/completions, 제공 모델의 ID와 키 |
| env.PUBLIC_ORIGIN, env.RUNTIME_CLASS | https://analysis.company.net, 설치된 샌드박스 RuntimeClass 이름 |
| env.INTERNAL_URL, env.MAX_JOBS | 기본 클러스터 DNS 주소와 동시 실행 상한 8. 클러스터 도메인·용량에 맞게 수정 |

env 안의 값은 문자열이다. 사용자 추가와 선택 모델·패키지·MCP 설정은 [README](../README.md)를 참고한다. 선택 패키지를 포함하는 커스텀 워커 이미지는 README의 Docker build 인자를 적용해 별도로 빌드한다.

## 빌드하고 배포하기

    python3 scripts/launch.py check
    python3 scripts/launch.py build
    python3 scripts/launch.py deploy

check는 오프라인 설정 검사다. build는 두 이미지를 빌드하고 지정 레지스트리에 push한다. 준비된 이미지가 있으면 deploy로 바로 진행한다. deploy는 context에서 런타임과 IngressClass를 확인하고 네임스페이스·RBAC·쿼터·NetworkPolicy, 앱 Secret, 웹·컨트롤러·Service, TLS Ingress를 적용한다. 외부에는 UI 경로만 라우팅하며 워커가 호출하는 /internal/은 내부 Service를 사용한다. deploy 계정에는 해당 리소스의 조회·생성·갱신 권한이 필요하다. 설정 수정 후 같은 파일로 deploy를 다시 실행하면 변경된 Secret을 사용하는 Pod도 갱신된다. 업그레이드에는 새 이미지 태그를 사용하고 DB 마이그레이션 전에 백업한다.

## 설치 검수

    python3 scripts/launch.py status
    python3 scripts/launch.py verify

status는 두 Deployment의 rollout과 Ingress 상태를 확인한다. verify는 공개 HTTPS 주소에 실제 사용자로 접속해 검증용 저장공간을 만들고, 동봉한 sales.csv를 업로드한 뒤 다운로드해 바이트를 비교한다. 매번 새 공간을 생성하며 출력된 URL에서 분석 검수를 이어갈 수 있다.

1. 해당 URL에서 sales.csv를 선택하고 **선택 파일로 대화**를 누른다.
2. “월별 매출을 합산해 표와 선 차트가 있는 보고서를 만들어 줘”를 전송한다. 대기 → 분석 → 결과가 표시되면 모델 연결, 컨트롤러, 샌드박스 Job, 결과 반영까지 동작한 것이다.
3. 새로고침 후 같은 대화에서 후속 질문을 보내고 보고서를 게시해 다시 연다. 운영 전 실제 모델을 사용한 이 단계에는 모델 사용료가 발생할 수 있다.

## 분석 에이전트 실행 하네스

| 단계 | 동작과 확인 위치 |
|---|---|
| 요청 접수 | 웹이 사용자와 저장공간 소유권을 확인하고 요청을 PostgreSQL에 기록한다. 컨트롤러가 동시 실행 상한 안에서 실행을 할당한다. |
| 샌드박스 준비 | 컨트롤러가 실행 ID별 Kubernetes Job을 생성한다. 워커는 실행 전용 토큰으로 내부 웹 API에서 입력 파일과 이전 대화 체크포인트를 받는다. 모델 키와 MinIO 키는 웹에 둔다. |
| 모델·도구 실행 | 워커가 임시 작업 디렉터리에 파일을 복원하고 Pi를 JSON 출력 모드로 실행한다. 모델 요청은 내부 웹 프록시로 전달되며 선택 모델·허용된 패키지·MCP가 요청별 설정으로 적용된다. |
| 웹 표시 | 텍스트와 도구 이벤트는 대화에 표시된다. 작업 중 변경된 Markdown·이미지·report.json은 미리보기로 전달된다. 선택 질문과 이미지는 WORKSPACE_RESPONSE JSON 규약을 사용한다. |
| 완료와 재개 | 워커가 파일 변경과 결과를 스테이징하고 컨트롤러가 Job 성공을 확인한 뒤 대화 체크포인트를 반영한다. 다음 요청은 새 Job에서 이어진다. 실패·만료·정리 동작은 [통합·복구 테스트](../README.md#통합-테스트)를 참고한다. |

구현 진입점은 [웹 API](../service/app.py), [Job 컨트롤러](../service/controller.py), [Pi 워커와 산출물 규약](../service/worker.py)이다.

## 문제가 발생하면

| 증상 | 확인할 곳 |
|---|---|
| web rollout 실패 | kubectl -n analysis logs deployment/web -c migrate 로 DB 접속·DDL 권한 확인 |
| ImagePullBackOff | Pod 이벤트에서 이미지 태그, 레지스트리 권한, 노드 아키텍처 확인 |
| HTTPS 접속·POST 실패 | DNS·인증서·Ingress host, 브라우저 origin과 PUBLIC_ORIGIN 일치 여부 확인 |
| 파일 업로드 실패 | web 로그, MinIO API endpoint와 버킷 리전·쓰기 권한 확인. Ingress 본문 크기 제한도 업로드 경로에서 최소 1025 MiB로 설정한다(파일 1 GiB와 multipart 부가 정보). |
| 요청이 대기 중이거나 분석 실패 | controller 로그와 analysis-runs의 Job·Pod 이벤트에서 런타임, 용량, 이미지 및 DNS 확인. 모델 응답 오류는 웹에서 모델 URL 및 키 확인 |

진단용 kubectl 명령에도 설정 파일의 context를 `--context`로 지정한다. PostgreSQL과 버킷을 함께 백업해야 파일 목록과 실제 파일을 함께 복원할 수 있다.

## 공용 기본값과 개인 연결

관리자는 좌측 **공용 연결 관리**에서 모델, stdio·Streamable HTTP MCP 서버, A2A 에이전트를 등록·수정·삭제한다. 기본 모델은 한 개를 지정할 수 있다. 새 대화에서는 등록된 공용·개인 MCP와 A2A가 모두 활성화된다. 등록한 기본 모델이 없으면 설치 시 MODEL_ID 설정을 사용한다. 설치 환경 변수로 공급한 카탈로그는 배포 설정에서 관리한다.

사용자는 **내 연결**에서 같은 종류의 연결을 개인 계정에 등록한다. 프롬프트 입력창 상단에서 모델과 추론 수준을 직접 선택한다. 새 대화는 공용 기본값을 사용하며, 모델을 변경하거나 추론 수준 옆의 **세부 설정**에서 MCP·A2A를 개별 해제할 수 있다. 메시지를 보내면 선택값이 해당 요청과 대화에 저장된다. 추론 수준은 모델 기본값 또는 낮음·중간·높음이며, 명시한 값은 Chat Completions의 reasoning_effort로 전달한다. 지원 범위는 모델 제공자에 따라 다르다. 각 요청은 제출 당시 선택한 DB 연결 설정을 유지한다.

개인 모델과 A2A는 공개 HTTPS 엔드포인트를 사용한다. 공용 연결에는 관리자가 클러스터 내부 모델 게이트웨이 등의 주소를 지정할 수 있다. MCP 명령은 해당 워커 이미지에 설치되어야 한다. 개인 stdio MCP 토큰은 선택한 사용자의 워커에서 MCP_TOKEN으로 제공한다.

웹 UI에서 입력한 토큰은 DB에 암호화해 저장한다. 최초 등록 전에 안정적인 CONNECTION_SECRET을 analysis-config의 env에 지정할 수 있으며 생략하면 WORKER_SECRET을 사용한다. DB 백업과 함께 해당 키를 보관한다. 키를 변경하려면 기존 연결의 토큰 재등록과 대기 중인 요청 처리를 먼저 계획한다. 설치를 업그레이드할 때 새 이미지와 함께 Ingress의 /settings 경로도 반영해야 한다.

대화 제목은 첫 요청에서 인사말과 요청 표현을 줄이고 핵심 문장을 추출해 생성한다. 채팅 상단의 **제목 수정**으로 바꾸면 대화 목록과 브라우저 탭에도 반영된다.

### 연결 등록 및 테스트

사용자는 **내 연결**, 관리자는 **공용 연결 관리**에서 **연결 추가**를 선택합니다. 팝업에서 모델, MCP 서버 또는 A2A 에이전트 정보를 입력하고 연결 테스트에 성공하면 등록할 수 있습니다. 주소, 모델 ID, 실행 명령, 인수 또는 인증 정보가 바뀌면 다시 테스트합니다. 테스트 결과는 요청한 계정과 개인·공용 범위에 묶이며 10분 동안 한 번 사용할 수 있습니다.

모델 테스트는 짧은 채팅 요청을, A2A 테스트는 실제 메시지를 보냅니다. 제공자의 과금이나 에이전트 동작이 발생할 수 있습니다. stdio MCP 테스트는 워커 이미지에 설치된 명령을 임시 Kubernetes Job에서 시작해 초기화와 도구 목록 조회를 확인합니다. 이 Job에는 사용자 저장공간을 마운트하지 않습니다. 배포 시 DB 마이그레이션 011을 적용하고 웹, 컨트롤러와 워커 이미지를 함께 업데이트하세요.

### 폐쇄망 분석 워커 배포

인터넷에 접근할 수 있는 빌드 환경 또는 내부 패키지 미러에서 대상 노드 아키텍처용 web·worker 이미지를 준비한다. 두 이미지를 폐쇄망 레지스트리에 반입하고 설치 설정의 `web_image`와 `env.WORKER_IMAGE`를 해당 태그로 지정한다. `env.MODEL_URL`은 웹 서비스에서 접근할 수 있고 도구 호출을 지원하는 내부 모델 서버의 Chat Completions 주소로 설정한다. 설치 시 `build`를 생략하고 `check`와 `deploy`를 실행한다.

워커 이미지는 파일 서명을 확인하는 `file`, pandas, PyArrow, Excel 리더, Pillow, XML·YAML·PDF·Word·PowerPoint 리더와 Python 표준 라이브러리를 포함한다. Pi는 원본 파일을 열고 로컬에서 Python을 실행하며 오류 출력을 다음 모델 호출에 전달한다. 형식 판별과 분석에는 인터넷 검색이 필요하지 않다. PDF에서 추출할 텍스트가 없거나 전용 포맷이 암호화된 경우 등은 사용할 수 있는 도구와 파일 내용에 따라 분석 범위가 달라진다.

사내 전용 포맷용 리더는 워커 이미지에 추가해 배포할 수 있다. 기본 워커 이미지를 기반으로 `USER root`를 지정하고, 준비된 wheel과 의존성을 복사한 뒤 `python -m pip install --no-index --find-links=/wheels 패키지명`을 실행한다. 마지막에 `USER 10001`로 복귀한다. 이미지를 반입하기 전에 아래 명령으로 외부 네트워크 없이 Python과 주요 파서가 동작하는지 확인할 수 있다.

    docker run --rm --network none --entrypoint python WORKER_IMAGE -c 'from io import BytesIO; import pyarrow as pa, pyarrow.parquet as pq; stream=BytesIO(); pq.write_table(pa.table({"value":[2,3]}),stream); stream.seek(0); assert sum(pq.read_table(stream)["value"].to_pylist())==5'

### Streamable HTTP MCP 연결

**내 연결** 또는 **공용 연결 관리**에서 **연결 추가 → MCP 서버 → 전송 방식 → Streamable HTTP**를 선택한다. MCP 엔드포인트의 전체 URL과 필요한 경우 Bearer 토큰을 입력하고 테스트한다. 초기화와 도구 목록 조회에 성공한 설정만 등록할 수 있다. 대화의 **세부 설정**에서 사용할 서버를 선택한다.

폐쇄망의 내부 HTTP(S) 서버는 관리자가 공용 연결로 등록한다. 개인 연결은 공개 HTTPS 정책을 따른다. 워커는 웹 서비스의 실행별 중계 주소에 접속하며 웹 서비스가 실제 MCP 서버에 연결한다. 네트워크와 TLS 인증서 신뢰는 웹 서비스에서 MCP 서버까지 확인한다. 기존 stdio 명령과 함께 사용할 수 있다. Streamable HTTP의 JSON 및 SSE 응답을 지원하며, 구형 서버는 전송 방식에서 **HTTP + SSE**를 선택하고 GET 이벤트 스트림 주소를 입력한다. 서버가 알린 같은 출처의 POST 주소로 메시지를 전송한다. OAuth 대화형 로그인 및 토큰 자동 갱신은 지원하지 않는다.

### MCP 인증키와 JSON 편집

키가 없는 서버는 인증키 입력란을 비워 둔다. 원격 서버는 Bearer 또는 지정된 API 키 헤더를, 개인 stdio 서버는 MCP_TOKEN 환경변수를 사용한다. 공용 stdio에는 공유 키를 주입하지 않는다. 원격 서버 접속용 키는 웹 서비스에서 암호화해 저장하고 워커로 전달하지 않는다.

**JSON 보기·편집**에서 서버 한 개의 전송 설정을 편집할 수 있다. 예를 들어 구형 SSE 서버의 설정은 다음과 같다.

    {"type":"sse","url":"https://mcp.internal/sse","authHeader":"X-API-Key","exposure":"direct"}

Streamable HTTP는 type에 http 또는 streamable-http를 사용한다. stdio는 command와 문자열 배열 args를 사용한다. 인증키 값은 JSON 외부의 암호 입력란에서 입력·변경·제거한다. 변경한 설정을 테스트하고 저장한다. 구형 SSE는 연결당 웹 요청 하나를 열어 두므로 웹 서버의 동시 요청 용량에 모델 요청과 MCP POST 요청 여유를 둔다.

### A2A 연결과 JSON 편집

내 연결 또는 공용 연결 관리에서 A2A 에이전트를 추가한다. A2A v0.3 JSON-RPC 엔드포인트의 전체 URL을 입력한다. 단일 응답은 message/send, SSE 스트리밍은 message/stream을 사용한다. 스트리밍에서는 텍스트 결과 조각을 합쳐 Pi 도구에 반환한다. 인증키는 선택 사항이며 Bearer 또는 제공되는 API 키 헤더 중 하나를 선택한다. 폐쇄망 내부 주소는 관리자가 공용 연결로 등록한다.

JSON 보기·편집에서 단일 에이전트 설정을 변경할 수 있다. 기존 연결은 jsonrpc와 Authorization(Bearer)이 기본값이다. 키는 별도 입력란에서 관리한다. 테스트는 선택한 방식으로 상대 에이전트에 짧은 실제 메시지를 보내므로 호출 비용 또는 에이전트 동작이 발생할 수 있다. 연결 설정을 변경하면 다시 테스트한 후 저장한다.

    {"type":"stream","url":"https://agents.internal/rpc","authHeader":"X-API-Key"}

### 대용량 파일

파일당 1 GiB까지 업로드할 수 있다. 브라우저는 큰 파일을 단독 요청으로 보낸다. 웹은 multipart 파일을 임시 디스크에 스풀하고 PVC에 복사하거나 S3 멀티파트 업로드로 저장한다. 웹 Pod의 임시 디스크에는 동시에 전송하는 대형 파일들의 합계만큼 여유가 필요하다. 설치 도구가 생성하는 Ingress에는 ingress-nginx 본문 크기 1025m와 요청 버퍼링 비활성화 설정이 포함된다. 다른 Ingress나 앞단 프록시에서는 해당 제품의 본문 크기·시간 제한을 설정한다.

분석 Job은 공간 전체를 준비하므로 입력·중간 파일·산출물의 합이 작업 디스크 안에 들어야 한다. 기본 분석 작업 공간은 4 GiB이고 기존 워크스페이스 PVC 용량은 자동 확장되지 않는다. 워커 메모리 기본 한도는 1 GiB이므로 대형 CSV나 Parquet은 배치·행 그룹 단위로 처리한다. 큰 단일 파일의 업로드가 중단되면 해당 파일을 처음부터 다시 보낸다.

실제 경계값 회귀 검사는 전용 빈 DB에 마이그레이션을 적용한 후 저장소 루트에서 `PYTHONPATH=. python tests/large_file.py`로 실행한다. Python과 Pi CLI는 일반 통합 테스트와 같은 환경을 사용한다. 로컬 파일 저장 모드에서는 테스트용 임시 디스크 여유 공간을 6 GiB 이상 확보한다.
