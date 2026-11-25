# 분석 작업 큐

빈 PostgreSQL 데이터베이스에 아래 순서로 적용한다. 테스트 데이터는 롤백된다.

    psql -v ON_ERROR_STOP=1 -f db/001_analysis.sql
    psql -v ON_ERROR_STOP=1 -f db/tests/session.sql

개인 저장공간과 세션을 등록하고, 인증된 서버가 submit_analysis로 분석 요청을 제출한다. 같은 세션에서 같은 요청 키와 본문을 재전송하면 기존 실행 ID를 반환한다. claim_analysis는 실행 가능한 요청 하나를 running으로 전환한다. 컨트롤러는 트랜잭션 커밋 후 해당 실행 ID로 Job을 생성해야 한다. Pod 종료와 볼륨 분리를 확인할 때까지 running 상태를 유지한다.

이번 변경은 데이터 모델과 큐에 해당한다. 인증 API, 볼륨 프로비저닝, Kubernetes 컨트롤러, 원본 대화 저장·복구, 만료 데이터 정리 및 웹 UI는 후속 구현 범위다.
