# 분석 작업공간

다중 사용자 CSV 분석 웹 서비스. 개인 저장공간에 UTF-8 CSV를 업로드하고 자연어로 분석한다. 새 요청마다 30일 보관 기간이 갱신되며 같은 세션을 열어 후속 질문을 보낼 수 있다. 결과는 사용자 ID를 지정해 고정 URL로 공유하고 버전을 복원하거나 게시를 취소할 수 있다.

## 배포

PostgreSQL 전용 DB, TLS Ingress, NetworkPolicy를 적용하는 CNI, ReadWriteOncePod 지원 CSI StorageClass 및 샌드박스 RuntimeClass가 필요하다. 다음 이미지를 빌드해 클러스터에서 접근 가능한 레지스트리에 올린다.

    docker build --target web -t REGISTRY/analysis-web:VERSION .
    docker build --target worker -t REGISTRY/analysis-worker:VERSION .

deploy/platform.yaml을 적용한다. analysis 네임스페이스의 Secret analysis-config에 다음 환경 변수를 설정한다. 실제 키는 저장소 밖에서 공급한다.

| 변수 | 값 |
|---|---|
| DATABASE_URL | PostgreSQL 접속 URL |
| USERS_JSON | 사용자 ID에서 Werkzeug scrypt 비밀번호 해시로의 JSON 매핑 |
| PUBLIC_ORIGIN | 서비스 HTTPS origin. 끝에 슬래시 제외 |
| MODEL_URL, MODEL_KEY, MODEL_ID | 서버 관리 OpenAI Chat Completions 호환 엔드포인트의 전체 URL, API 키, 모델 이름 |
| WORKER_SECRET | 무작위 32바이트 이상 서명 비밀 |
| INTERNAL_URL | http://web.analysis.svc.cluster.local:8080 |
| WORKER_IMAGE | 배포한 worker 이미지 이름 |
| STORAGE_CLASS, RUNTIME_CLASS | 클러스터에서 검증한 클래스 이름 |
| MAX_JOBS | 전체 동시 실행 상한. 기본 8 |

비밀번호 해시는 로컬에서 입력을 숨겨 생성할 수 있다.

    python -c 'from getpass import getpass; from werkzeug.security import generate_password_hash; print(generate_password_hash(getpass()))'

deploy/service.yaml의 analysis-web:release를 배포한 web 이미지로 교체하고 적용한다. web의 initContainer가 스키마를 적용한다. 기존에 001 SQL을 수동 적용한 DB는 스키마를 확인한 뒤 schema_migrations에 해당 파일명을 기록하거나 빈 DB에서 시작한다. DNS 정책은 kube-dns 레이블을 사용하는 클러스터 기준이다. TLS Ingress를 web:8080에 연결하고 /internal/ 경로는 외부에서 차단한다. 브라우저는 HTTPS Basic 인증으로 로그인한다.

## 저장 및 운영

초기 버전은 요청 본문 8 MiB 이내의 CSV와 완료된 대화 JSONL을 PostgreSQL에 저장한다. 분석 시 입력을 개인 볼륨에 준비하며 세션별 디렉터리에서 Python과 Pi CLI를 실행한다. 볼륨은 첫 분석 시 생성한다. 컨트롤러가 종료된 Job을 확인한 뒤 대화 체크포인트를 확정한다. 세션 만료 시 DB에서 대화와 실행 로그를 삭제한다. 개인 볼륨의 분석 파일, 업로드 데이터, 독립적으로 게시한 결과는 유지한다. 볼륨의 파일 변경은 마지막 성공 시점으로 자동 롤백되지 않는다.

게시 뷰어는 서비스 템플릿으로 집계 표와 숫자 열 차트, 필터, 정렬을 제공한다. 읽기 권한은 소유자와 명시된 사용자에게만 부여한다. 각 게시 작업은 공유 대상 목록을 대체한다. 외부 사용자가 제공한 서버 코드를 웹 앱으로 호스팅하지 않는다.

## 통합 테스트

전용 빈 PostgreSQL DB에서 실행한다. 테스트 데이터는 테스트 DB에 남는다. Python 3.12, Node 22.19 이상, pi CLI 1.6.1과 python 명령이 PATH에 있어야 한다.

    pip install -r requirements.txt
    npm install -g --ignore-scripts @earendil-works/pi-coding-agent@1.6.1
    python -m service.migrate
    PYTHONPATH=. python tests/smoke.py

테스트는 로컬 모델 응답을 제공하되 실제 Pi CLI가 CSV를 읽는 Python 도구를 호출한다. 두 번째 요청에서 첫 요청 복원, 소유자 인증, 비공개 게시 및 만료 후 게시 URL 유지를 확인한다. Kubernetes Job 완료 이벤트는 대체 구현을 사용한다. 실제 클러스터에서는 두 동시 요청의 PVC 독점 연결과 네트워크 차단, 강제 종료 후 복구 및 실제 모델 응답을 별도로 점검한다.

## 재배포 및 장애 검증

platform.yaml을 적용한 테스트 클러스터에서 KUBE_CONTEXT, STORAGE_CLASS, RUNTIME_CLASS를 지정한 후 저장소 루트에서 `sh scripts/check-cluster.sh`를 실행한다. 컨트롤러 권한 확인에는 서비스 계정 impersonation 권한이 필요하다. 서버 측 dry-run은 매니페스트 수용 여부를 검사한다. 실제 RWOP 마운트, 네트워크 격리 및 모델 응답은 샌드박스 Job을 실행해 확인해야 한다.

로컬 전용 테스트 DB에서 `python -m service.migrate`를 두 번 실행한 뒤 `PYTHONPATH=. python tests/recovery.py`로 컨트롤러의 장애 처리를 점검한다. 생성 거부는 해당 실행만 실패 처리한다. 실행 중이던 Job의 UID를 기록하며, 그 Job이 사라졌다면 이전 대화 체크포인트를 유지한다. 완료 Job의 TTL 설정 요청은 DB에 기록되어 컨트롤러 재시작 후에도 재시도된다.
