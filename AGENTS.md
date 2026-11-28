# 개발 작업 배정

이 저장소의 Codex 코디네이터는 작업별로 적합한 역할을 사용한다. 모델과 추론 수준은 `.codex/agents/*.toml`을 따른다. 사용자가 특정 모델을 지정하면 그 지시를 우선한다.

| 역할 | 배정 기준 |
| --- | --- |
| research | 코드 위치 검색, 자료 조사, 요약, 기존 프런트엔드·백엔드 테스트 실행 |
| implementation | 요구 사항과 수정 범위가 명확한 기능, 버그 수정, 반복 작업 |
| planning | 제품 기획, UX 의사결정, 기능 간 계약과 작업 순서 설계 |
| algorithms | 복잡한 분석 로직, 성능 병목, 수치 정확성 구현 |
| expert | Sol 검토 후에도 정확성·동시성·아키텍처의 핵심 문제가 남거나, 여러 계층에 걸쳐 높은 복잡도가 처음부터 명확한 작업 |

기획과 복잡한 구현은 Sol로 시작한다. Astra에 넘길 때는 해결해야 할 문제, 확인한 근거, 완료 조건을 전달한다. 필요한 모델을 사용할 수 없으면 그 사실을 보고한다.

## 병렬 작업과 컨텍스트

- 독립적인 조사·구현·검증이 둘 이상이면 코디네이터가 서브 에이전트로 병렬 배정한다. 작은 변경은 직접 처리한다. 로컬 명령 하나로 확인할 수 있는 작업에는 별도 모델 호출을 쓰지 않는다.
- 각 작업에 목표, 읽을 경로와 심볼, 수정할 파일 범위, 완료 조건만 전달한다. 기본은 새 컨텍스트이며 동일한 검색 결과는 경로와 요약으로 공유한다.
- 쓰기 대상이 겹치거나 선행 결과가 필요한 작업은 순차 실행한다. 서브 에이전트는 재위임하거나 공유 체크아웃의 브랜치를 변경하지 않는다. 코디네이터가 통합·커밋을 담당한다.
- 결과는 변경 위치, 검증한 명령과 결과, 남은 문제를 중심으로 기본 5–8줄로 반환한다. 전체 로그는 실패 원인을 설명하는 데 필요한 부분만 인용한다.
- 코디네이터는 작업 간 계약과 통합 결과를 검증한다. 입력이 바뀌거나 통합 후 재검증이 필요한 경우에 같은 검사를 다시 실행한다. 토큰·키·사용자 원본 데이터는 인계문에서 제외한다.

## TracePilot 작업 경로와 검증

- 새 기능이나 버그는 사용자가 접하는 경로에서 시작한다. 웹 요청은 `service/app.py`, 채팅·탭·미리보기는 `service/templates/session.html`과 `service/static/`, 작업 실행은 `service/controller.py`와 `service/worker.py`에서 추적한다.
- DB 변경은 `db/`에 다음 순번의 마이그레이션을 추가하고 기존 세션과 파일을 읽는 경로를 확인한다. 권한·공유·정리 변경은 소유자·공유 사용자·관리자 경로와 권한 회수를 확인한다.
- 저장소 루트에서 실행한다. 하네스 자체는 Python 3.11 이상에서 `python tests/dev_harness.py`로 검증한다. 앱의 빠른 검사는 `PYTHONPATH=. python tests/charts.py`, `PYTHONPATH=. python tests/review.py`, `PYTHONPATH=. python tests/agent_mentions.py` 중 변경 범위에 해당하는 것을 사용한다.
- 종단 간 작업·권한·복구는 `tests/smoke.py`, `tests/workspace_access.py`, `tests/recovery.py`를 사용한다. 전용 테스트 PostgreSQL에 마이그레이션을 먼저 적용한다. 브라우저 입력 변경은 `tests/composer_browser.py`와 Chromium으로 확인한다. 탭 드래그 변경은 그룹 간 이동·가장자리 분할·가운데 병합·공유 미리보기·좁은 화면을 실제 브라우저에서 확인한다.
- 네트워크가 필요한 `tests/public_mcp.py`, `tests/public_a2a.py`와 대용량 디스크가 필요한 `tests/large_file.py`는 해당 기능을 검증할 때 별도로 실행한다. 검증 결과에는 실행 명령, 성공 여부와 확인하지 못한 범위를 기록한다.

## 로컬 역할 실행

신뢰하는 체크아웃에서 Codex를 시작하면 프로젝트 설정을 사용할 수 있다. 한 역할만 별도로 실행하려면 Python 3.11 이상과 해당 모델에 접근할 수 있는 인증된 Codex CLI를 사용한다.

```sh
python scripts/dev_harness.py planning --dry-run
printf '%s\n' '공유 워크스페이스 권한 회수 경로와 회귀 테스트를 찾아라.' | python scripts/dev_harness.py research
python tests/dev_harness.py
```

`--dry-run`은 모델 호출 없이 설정을 표시한다. `research`와 `planning`은 기본 읽기 전용이다. 테스트가 임시 작업 파일을 요구할 때만 단독 실행의 `research --test-workspace`를 사용한다. 개발용 역할 모델은 고객 세션에서 선택하는 pi 모델과 독립적이다.

참조한 배정 규칙: [Prism 개발 하네스](https://github.com/Shuhimer/prism/blob/ff97b4f833c6f37768eda48f2a48858879ffe86f/AGENTS.md).
