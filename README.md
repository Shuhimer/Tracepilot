# TracePilot

개인 공간의 폴더를 탐색해 파일을 업로드·다운로드하고 공간 단위로 분석 대화를 시작한다. 새 요청마다 30일 보관 기간이 갱신되며 같은 세션을 열어 후속 질문을 보낼 수 있다. 결과는 사용자 ID를 지정해 고정 URL로 공유하고 버전을 복원하거나 게시를 취소할 수 있다.

## GitHub 다운로드 후 시작

기존 Kubernetes 클러스터와 MinIO를 사용하는 설치는 [처음 설치 및 검증](docs/install-minio.md)을 따른다. 설정 파일 하나로 이미지 빌드·푸시, Kubernetes 배포, 파일 업로드·다운로드 검증을 실행한다.

## 수동 배포

PostgreSQL 전용 DB, TLS Ingress, NetworkPolicy를 적용하는 CNI, 샌드박스 RuntimeClass가 필요하다. ReadWriteOncePod 지원 CSI StorageClass는 PVC 방식에서만 필요하다. 다음 이미지를 빌드해 클러스터에서 접근 가능한 레지스트리에 올린다.

    docker build --target web -t REGISTRY/analysis-web:VERSION .
    docker build --target worker -t REGISTRY/analysis-worker:VERSION .

deploy/platform.yaml을 적용한다. analysis 네임스페이스의 Secret analysis-config에 다음 환경 변수를 설정한다. 실제 키는 저장소 밖에서 공급한다.

| 변수 | 값 |
|---|---|
| DATABASE_URL | PostgreSQL 접속 URL |
| USERS_JSON | 사용자 ID에서 Werkzeug scrypt 비밀번호 해시로의 JSON 매핑 |
| ADMIN_USERS_JSON | 전체 저장공간 관리자 ID의 JSON 배열. 예: `["operator"]`. USERS_JSON에 등록된 ID만 지정하며 기본값은 빈 배열이다. Secret 변경 후 web과 controller를 재시작한다. |
| PUBLIC_ORIGIN | 서비스 HTTPS origin. 끝에 슬래시 제외 |
| MODEL_URL, MODEL_KEY, MODEL_ID | 서버 관리 OpenAI Chat Completions 호환 엔드포인트의 전체 URL, API 키, 모델 이름 |
| WORKER_SECRET | 무작위 32바이트 이상 서명 비밀 |
| INTERNAL_URL | http://web.analysis.svc.cluster.local:8080 |
| WORKER_IMAGE | 배포한 worker 이미지 이름 |
| RUNTIME_CLASS, STORAGE_CLASS | 샌드박스 런타임 이름. STORAGE_CLASS는 PVC 방식에서만 지정 |
| MAX_JOBS | 전체 동시 실행 상한. 기본 8 |

비밀번호 해시는 로컬에서 입력을 숨겨 생성할 수 있다.

    python -c 'from getpass import getpass; from werkzeug.security import generate_password_hash; print(generate_password_hash(getpass()))'

deploy/service.yaml의 analysis-web:release를 배포한 web 이미지로 교체하고 적용한다. web의 initContainer가 스키마를 적용한다. 기존에 001 SQL을 수동 적용한 DB는 스키마를 확인한 뒤 schema_migrations에 해당 파일명을 기록하거나 빈 DB에서 시작한다. DNS 정책은 kube-dns 레이블을 사용하는 클러스터 기준이다. TLS Ingress를 web:8080에 연결하고 /internal/ 경로는 외부에서 차단한다. 브라우저는 HTTPS Basic 인증으로 로그인한다.

## 저장 및 운영

운영자는 아래 두 방식 중 하나를 설정한다. 각 저장공간 ID가 개인 파일의 독립된 루트이며 소유권은 웹 API에서 확인한다. SQL에는 파일 목록과 버전 포인터, 30일 대화 기록을 저장한다.

- **S3**: analysis-config에 S3_BUCKET과 AWS 리전 및 접근 권한을 설정한다. S3 호환 서버에는 S3_ENDPOINT도 지정한다. 샌드박스는 전용 emptyDir에서 작업하며 S3 자격 증명은 받지 않는다.
- **StorageClass**: deploy/blob-pvc.yaml에서 웹 파일 저장소의 클래스를 선택해 적용한 후 `kubectl patch deployment web -n analysis --patch-file deploy/blob-pvc-patch.yaml`을 실행한다. 웹은 BLOB_ROOT에 마운트한 PVC에 객체를 저장한다. 분석 Job에는 기존 설계대로 공간별 RWOP PVC를 하나씩 연결한다. 개발 환경에서는 BLOB_ROOT를 영속 로컬 디렉터리로 지정할 수 있다.

작업 시작 시 공간 전체를 읽고 변경 파일만 스테이징한다. Job 성공 시 파일 목록과 대화 체크포인트를 같은 트랜잭션에서 갱신한다. 실행 중인 공간에 대한 웹 업로드는 충돌 방지를 위해 409를 반환한다. 업로드와 워커의 결과 파일은 각각 파일당 1 GiB까지 지원한다. 구버전 CSV는 ‘가져온 파일’에 표시되며 구버전 세션은 이전 입력 이름 input.csv도 계속 사용할 수 있다. 기존 샌드박스 PVC에만 남아 있던 임의의 파일은 운영자가 별도로 가져와야 한다. 파일 교체 시 사용하지 않게 된 객체는 별도 정리 정책이 필요하다.

게시 뷰어는 서비스 템플릿으로 집계 표와 숫자 열 차트, 필터, 정렬을 제공한다. 읽기 권한은 소유자와 명시된 사용자에게만 부여한다. 각 게시 작업은 공유 대상 목록을 대체한다. 외부 사용자가 제공한 서버 코드를 웹 앱으로 호스팅하지 않는다.

## 파일 분석

워크스페이스에 파일을 올리고 채팅에서 `@"월별 자료/매출 집계.xls" 시트별 매출 합계를 계산해 줘`처럼 요청한다. 분석 워커는 파일 원본을 받아 Python으로 읽고 집계한다. 구형 Excel BIFF는 xlrd, XLSX와 XLSM은 openpyxl을 사용한다. 각 시트의 명시된 표, 병합 셀, 값이 모여 있는 영역과 예시 값을 먼저 확인해 분석 범위를 정한다. 시트 안에서 제목·메모·요약표가 섞여 있으면 영역 후보의 의미를 확인한 후 집계한다. 워커는 파일 이름, 바이트 서명, 인코딩과 데이터 샘플을 조사해 읽는 방법을 선택한다. Parquet·Arrow에는 PyArrow, JSON·JSON Lines에는 Python 표준 라이브러리 등을 사용할 수 있다. 도구 호출이 실패하면 Pi가 오류 출력을 받아 다른 방법을 시도할 수 있다. 채팅에서 해당 단계의 **도구 오류**를 펼쳐 확인할 수 있다. 작업 전체가 종료된 경우에는 실행 상태 옆에 워커나 모델 서버가 보고한 실패 원인이 표시된다. 암호화·손상된 파일이나 전용 디코더가 필요한 파일은 분석이 제한된다.

모델이 비전 입력을 지원하면 모델 연결의 **이미지 입력 지원**을 켜고 연결 테스트를 실행한다. 설치 시 지정한 기본 모델에는 `MODEL_IMAGE_INPUT=true`, `MODELS_JSON`의 개별 모델에는 `"image_input": true`를 설정한다. 예를 들어 `@"차트 이미지.png" 추세를 설명해 줘`라고 요청하면 선택한 모델에 이미지가 전달된다. 직접 참조할 수 있는 형식은 PNG, JPEG, GIF, WebP다.

폴더 전체는 채팅에서 `@"지역 자료/" 하위 지점별 매출을 집계해 HTML 보고서로 만들어 줘`처럼 지정한다. 워커는 원본 상대경로와 폴더 구조를 유지한다. 브라우저의 폴더 선택은 파일이 있는 경로를 전달하며, 빈 폴더도 포함하려면 폴더 드래그 앤 드롭을 사용한다. 워크스페이스 전체가 워커에 준비되므로 대량 파일은 전송 시간과 작업 저장공간의 영향을 받는다.

HTML을 요청하면 일반 HTML 파일로 저장할 수 있다. 선택 가능한 기본 템플릿은 제목·요약·여러 섹션·표·출처를 갖춘 독립 문서를 만든다. 새로 생성하거나 수정한 UTF-8 HTML은 500,000바이트까지 작업 미리보기에 표시된다(실행당 미리보기 최대 16개). 미리보기는 정적 본문과 표를 표시하며, HTML 다운로드는 원본 파일을 제공한다. 워크스페이스에는 성공한 작업의 산출물이 저장된다.

## 통합 테스트

전용 빈 PostgreSQL DB에서 실행한다. 테스트 데이터는 테스트 DB에 남는다. Python 3.12, Node 22.19 이상, pi CLI 1.6.1과 python 명령이 PATH에 있어야 한다.

    pip install -r requirements.txt pandas pyarrow xlrd openpyxl xlwt
    npm install -g --ignore-scripts @earendil-works/pi-coding-agent@1.6.1
    python -m service.migrate
    PYTHONPATH=. python tests/smoke.py

테스트는 로컬 모델 응답을 제공하되 실제 Pi CLI가 CSV·XLS·XLSX를 읽는 Python 도구를 호출한다. 두 번째 요청에서 첫 요청 복원, 소유자 인증, 비공개 게시 및 만료 후 게시 URL 유지를 확인한다. Kubernetes Job 완료 이벤트는 대체 구현을 사용한다. 실제 클러스터에서는 두 동시 요청의 PVC 독점 연결과 네트워크 차단, 강제 종료 후 복구 및 실제 모델 응답을 별도로 점검한다.

## 재배포 및 장애 검증

platform.yaml을 적용한 테스트 클러스터에서 KUBE_CONTEXT, RUNTIME_CLASS 및 저장 방식에 따라 S3_BUCKET 또는 STORAGE_CLASS를 지정한 후 저장소 루트에서 `sh scripts/check-cluster.sh`를 실행한다. 컨트롤러 권한 확인에는 서비스 계정 impersonation 권한이 필요하다. 서버 측 dry-run은 매니페스트 수용 여부를 검사한다. 실제 RWOP 마운트, 네트워크 격리 및 모델 응답은 샌드박스 Job을 실행해 확인해야 한다.

로컬 전용 테스트 DB에서 `python -m service.migrate`를 두 번 실행한 뒤 `PYTHONPATH=. python tests/recovery.py`로 컨트롤러의 장애 처리를 점검한다. 생성 거부는 해당 실행만 실패 처리한다. 실행 중이던 Job의 UID를 기록하며, 그 Job이 사라졌다면 이전 대화 체크포인트를 유지한다. 완료 Job의 TTL 설정 요청은 DB에 기록되어 컨트롤러 재시작 후에도 재시도된다.

## 화면과 파일 탐색

화면 테마는 시스템 설정을 따르며 상단에서 라이트 또는 다크를 선택할 수 있다. 선택은 현재 브라우저에 저장된다. 탐색기는 한 번 클릭해 선택하고 더블클릭 또는 Enter로 연다. 우클릭 메뉴, F2 이름 변경, Delete 삭제 확인, 같은 공간 안의 복사·잘라내기·붙여넣기를 지원한다. 파일을 목록에 끌어 놓은 후 업로드하면 현재 폴더에 저장된다. 여러 파일은 브라우저가 묶음을 나누며 큰 파일은 개별 요청으로 전송한다.

채팅에서 에이전트는 실행별 WORKSPACE_RESPONSE 경로에 선택 질문과 이미지 경로를 JSON으로 기록할 수 있다. 사용자는 선택지와 직접 입력을 함께 제출할 수 있고 답변은 같은 대화의 다음 요청이 된다. 대화 이미지는 PNG, JPEG, GIF, WebP를 지원하며 실행 당시 객체를 참조한다. 객체 정리 시 보존 중인 대화의 이미지 참조도 고려해야 한다.

## 대화의 모델, 확장 패키지와 MCP

입력창 상단에서 모델과 추론 수준을 선택한다. **세부 설정** 팝업에서 등록된 MCP와 A2A의 사용 여부를 변경한다. 선택값은 대화에 저장하며 각 요청은 제출 시점의 설정을 사용한다. 기존 MODEL_ID, MODEL_URL, MODEL_KEY는 기본 모델이다. 아래 값은 analysis-config에 넣을 선택 설정 예시다.

| 변수 | 예시 |
|---|---|
| MODELS_JSON | `{"fast":{"label":"빠른 모델","id":"provider-model-id","url":"https://model.example/v1/chat/completions","key_env":"FAST_MODEL_KEY"}}` |
| PI_PACKAGES_JSON | `{"charts":{"label":"차트 도구","path":"/opt/tracepilot/node_modules/@example/pi-charts"}}` |
| MCP_SERVERS_JSON | `{"reference":{"label":"로컬 자료 검색","config":{"command":"/opt/tools/reference","args":[],"exposure":"direct"}}}` |

모델은 OpenAI Chat Completions 호환 URL을 사용한다. 패키지는 worker 이미지를 빌드할 때 `--build-arg 'PI_NPM_PACKAGES=["@example/pi-charts@1.0.0"]'`로 설치한다. 배포 후 사용자가 선택한 패키지만 실행에 로드한다. 카탈로그 경로가 worker 이미지에 포함된 .tgz이면 사용자가 선택한 대화의 실행 디렉터리에 npm으로 설치한다. 이 방식은 오프라인이므로 의존성을 함께 번들한다. npm 설치 스크립트는 실행되지 않는다. MCP는 워커의 stdio 명령, Streamable HTTP 서버 및 구형 HTTP+SSE 서버를 사용한다. HTTP 구성 예시는 `{"docs":{"label":"내부 검색","config":{"type":"http","url":"https://docs.internal/mcp","exposure":"direct"},"key_env":"MCP_DOCS_TOKEN"}}`이다. 공용 카탈로그에는 모든 서비스 사용자가 이용할 수 있는 도구를 등록한다.

작업 미리보기는 도구 실행이 끝날 때 변경된 report.json, UTF-8 Markdown과 이미지를 감지한다. 초안은 실행당 최대 16개, Markdown은 파일당 128 KB, 보고서는 500 KB, 이미지는 2 MiB까지 표시한다. 완료된 이미지 결과에는 기존 파일 크기 제한을 적용한다.

## 차트 템플릿

Prism(data-viz-service)의 대표 차트와 컬럼 매핑을 참고한다. report.json에 선택 속성 `"chart":{"type":"line","x":"월","y":"매출"}`을 넣으면 초안·검토·게시 화면이 같은 템플릿으로 기존 rows를 그린다. 막대(bar), 선(line), 산점도(scatter), 히스토그램(histogram), 상자그림(box), 원형(pie), 도넛(donut)을 지원한다. histogram은 y만, box는 y와 선택적인 그룹 x를 사용한다. 수치 열은 JSON 숫자로 제공한다. 막대 입력은 범주별로 미리 집계하고 선은 원하는 순서로 정렬한다. 잘못된 매핑은 표와 함께 이유를 표시한다. chart가 없는 기존 보고서는 기존 자동 표시 방식을 사용한다.

## 채팅 중심 워크스페이스

첫 화면에서 질문을 보내거나 파일을 추가할 수 있다. 연결한 공간이 없으면 첫 요청 또는 업로드 시 사용자 전용 ‘개인 대화 파일’ 공간을 만든다. 좌측 상단에서 다른 워크스페이스를 선택하면 해당 공간의 새 대화를 열며 기존 대화는 좌측 이력에서 다시 이어간다.

- 채팅의 **파일 추가**와 탐색기에서 파일·폴더를 여러 번 선택해 한 번에 업로드한다. 파일과 폴더를 함께 끌어 놓을 수도 있다. 폴더 상대경로를 유지하며 큰 묶음은 여러 요청으로 나누어 전송한다. 파일 하나의 최대 크기는 1 GiB(1,073,741,824바이트)다.
- 메시지에 **@**와 파일명 일부를 입력하면 현재 공간의 하위 폴더까지 검색한다. **/** 메뉴에는 차트, 보고서, 파일 찾기가 있다. 방향키와 Enter로 선택할 수 있다.
- 채팅은 Markdown과 워크스페이스 이미지를 표시한다. 차트·보고서를 요청하면 워커가 결과 파일을 작성하고 오른쪽 미리보기가 열린다. 파일 없이 답변만 온 경우에도 지원되는 보고서 JSON이나 Markdown 표를 복원하며, 서술형 결과는 Markdown으로 연다.

### A2A 에이전트 연결

설치 설정 파일의 env에 다음 문자열을 추가해 에이전트 여러 개를 등록한다. 각 url은 A2A 0.3 JSON-RPC 엔드포인트이며 key_env는 선택적인 인증키 환경 변수 이름이다. auth_header의 기본값은 Authorization(Bearer)이고, transport의 기본값은 jsonrpc다.

    "A2A_AGENTS_JSON": "{\"research\":{\"label\":\"자료 조사\",\"url\":\"https://research.example/a2a\",\"key_env\":\"RESEARCH_TOKEN\"},\"review\":{\"label\":\"보고서 검토\",\"url\":\"https://review.example/rpc\"}}",
    "RESEARCH_TOKEN": "실제 접근 토큰"

새 대화에서는 사용 가능한 MCP·A2A 연결이 모두 선택된다. 추론 수준 옆의 ‘세부 설정’에서 개별 연결을 해제할 수 있다. 요청마다 주 모델은 하나이며, 선택된 A2A 상대에게 모델이 a2a_message 도구로 텍스트를 보낼 수 있다. 웹 프록시가 실행별 선택 목록을 확인하고 선택한 방식으로 message/send 또는 message/stream을 호출한다. 상대에게 보낸 텍스트는 해당 서비스로 전달된다. 단일 응답의 텍스트와 Task 산출물을 읽거나 SSE 상태·산출물 이벤트를 수집해 Pi에 반환한다. 장기 작업의 후속 폴링은 지원하지 않는다. 모델 프록시와 A2A 호출은 실행당 40회 한도를 공유한다.
