# 조직 한도

[English](organization-quotas.md) | 한국어

기본값은 조직 미설정입니다. 조직은 여러 워크스페이스에 걸친 구성원의 실행 한도를 공유합니다. 워크스페이스 접근 권한과 조직도 노출 범위는 기존 정책을 따릅니다.

## 설정 파일 준비

마이그레이션 051를 적용하고 웹 서비스의 Python 환경을 사용하세요. 사내 조직도에서 인증 시스템이 반환하는 대소문자까지 정확한 계정 ID를 가져옵니다. UTF-8 JSON 파일은 공개 저장소 밖에 두고 접근 권한을 제한하세요.

```json
{
  "organizations": [
    {
      "id": "finance",
      "members": ["alice", "bob"],
      "monthly_runs": 1200,
      "monthly_tokens": 10000000,
      "max_running": 5,
      "monthly_zone": "Asia/Seoul",
      "allowed": {
        "models": ["@default", "small"],
        "servers": ["docs"],
        "agents": [],
        "packages": [],
        "profiles": ["@legacy", "approved"]
      }
    }
  ]
}
```

조직마다 고유한 ID와 한 명 이상의 구성원, 하나 이상의 숫자 한도 또는 리소스 정책이 필요합니다. ID는 서비스 계정 형식으로 최대 512바이트입니다. 한 계정은 한 조직에만 속할 수 있습니다. 생략하거나 null로 설정한 숫자 한도는 무제한이며 0은 신규 실행을 중단합니다.

## 검증과 적용

첫 명령은 DB 접속 없이 구조와 ID 형식을 검증합니다. 실제 계정과 대조하고 기존 파일을 백업한 뒤 대상 DB의 `DATABASE_URL`을 설정하고 두 번째 명령을 실행하세요.

```sh
python scripts/sync-organizations.py /etc/tracepilot/organizations.json
python scripts/sync-organizations.py /etc/tracepilot/organizations.json --apply
```

적용 시 전체 조직 설정을 한 트랜잭션에서 교체합니다. 재시작할 필요가 없습니다. 복구하려면 이전 파일을 다시 적용하세요. 모든 조직 한도를 해제하려면 `{"organizations":[]}`를 적용하세요.

## 집계와 대기

- 개인·워크스페이스 한도를 먼저 검사합니다. 수동·예약 실행 모두 대기열에서 시작할 때 검사하며, 이미 실행 중인 작업은 계속됩니다.
- 현재 구성원의 조직 시간대 기준 당월 사용량 전체를 합산합니다. 소속을 변경하면 가입 전 사용량도 새 조직에 포함되며 원래 기록은 유지됩니다.
- 시작한 작업은 실패하거나 취소되어도 한 건으로 집계합니다. 토큰은 모델 호출 시작일 기준이며 캐시 입력은 한 번만 계산합니다. 모델이 사용량을 누락하면 실제보다 적게 기록됩니다. 실행 중 한도를 넘어갈 수 있습니다.
- 동시 실행 슬롯이 반환되거나 월이 바뀌거나 관리자가 한도를 올리면 대기 중인 유효한 요청을 다시 시작할 수 있습니다. 대화에는 다른 구성원의 이름을 노출하지 않습니다.


## 리소스 정책과 시간대

예시의 ID를 실제 환경에 맞게 바꾸세요. 생략한 분류는 기존에 사용 가능한 항목을 모두 허용하며 빈 배열은 해당 분류를 모두 차단합니다. 표시 이름 대신 연결 ID를 사용합니다. 개인·공용 연결 모두 적용됩니다. `servers`는 MCP, `agents`는 A2A, `packages`는 Pi 패키지입니다. `@default`는 환경 변수의 기본 모델이고 `@legacy`는 프로필 없는 런타임입니다. 공용 기본 모델이나 프로젝트 기본 프로필을 설정했다면 실제 ID를 포함하세요. 이 정책은 서비스에서 선택하는 리소스를 제어합니다. 사용자 코드 실행에는 샌드박스와 네트워크 정책도 유지하세요.

DB는 예약 실행을 포함한 모든 신규 실행에서 최종 설정을 확인합니다. 정책 적용 시 새로 차단된 대기 작업은 실패 처리합니다. 이미 시작한 작업은 계속됩니다. 먼저 검증 환경에서 확인하세요. 차단을 해제해도 취소·실패한 작업이 자동으로 다시 시작되지는 않습니다.

`monthly_zone` 기본값은 UTC입니다. Python과 PostgreSQL에서 지원하는 IANA 시간대를 지정하세요. 조직 한도 판정에만 적용하며 사용량 보고서와 개인·워크스페이스 한도는 UTC를 유지합니다. 월 경계의 분 단위 합계로 UTC 일별 합계를 보정합니다. 마이그레이션 051은 최근 35일간 남은 이력으로 이를 복원합니다. 업그레이드 전에 이미 삭제된 대화의 사용량은 정확한 시각을 알 수 없어 UTC 기준을 유지합니다.

## 사내 조직도 동기화

신뢰할 수 있는 사내 모듈을 Python 경로에 마운트하고 위 JSON과 같은 구조의 사전을 반환하세요. 인증 공급자의 고정 계정 ID를 사용합니다. 사용자용 조직도 검색은 요청자별 가시 범위가 있어 기본적으로 전체 조직을 열거할 수 없습니다.

```python
class PolicyFeed:
    def snapshot(self):
        return {"organizations": directory.export_complete_runtime_policies()}
```

사내 조직도 클라이언트를 연동하고 일부만 조회된 경우 예외를 발생시키세요. 먼저 검증한 뒤 두 번째 명령을 Kubernetes CronJob에서 `concurrencyPolicy: Forbid`로 주기적으로 실행하세요. 적용 작업에만 DB 인증 정보를 주입하세요.

```sh
python scripts/sync-organizations.py --provider company.policies:PolicyFeed
python scripts/sync-organizations.py --provider company.policies:PolicyFeed --apply
```

실패 시 기존 설정은 유지됩니다. 공급자가 빈 조직 목록을 반환하면 `--accept-empty`가 있어야 적용됩니다. 비어 있지 않은 불완전한 스냅샷이 적용되면 누락된 구성원의 기존 정책이 해제됩니다. 이전 설정을 백업하고 동기화 실패 알림을 구성하세요.
