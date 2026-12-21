# 외부 알림

[English](external-notifications.md) | 한국어

앱 내 알림함은 발송 프로세스가 없어도 사용할 수 있습니다. 관리자가 채널을 활성화하면 **알림 → 외부 알림**에서 채널별로 받을 항목을 선택하고 저장하세요. 선택을 해제하면 해당 항목의 미발송 건도 삭제됩니다. 이전 알림은 다시 보내지 않습니다.

| 항목 | 발송 대기 조건 |
|---|---|
| 예약 실행 실패 | 추가 재시도 없이 최종 실패한 경우입니다. 수동 실행 실패는 앱에서 확인하세요. |
| 응답 필요 | 실행 중 대화상자가 열리거나 분석이 질문으로 끝난 경우입니다. 발송 전에 답하면 보내지 않습니다. |
| 10분 이상 걸린 분석 완료 | 질문 없이 성공한 실행 중 시작부터 완료까지 10분 이상 걸린 경우입니다. 대기열에 있던 시간은 제외합니다. |

상태와 로그인이 필요한 링크만 보냅니다. 요청, 답변, 제목, 파일 내용, 오류 상세는 보내지 않습니다. 사용자가 임의로 수신처를 입력할 수 없습니다.

## 배포

1. 마이그레이션 048을 적용하세요. 웹과 발송 프로세스에 `TRACEPILOT_NOTIFICATION_CHANNELS=email,messenger`를 설정합니다. 채널 하나를 사용하려면 해당 이름만 지정하세요. 기본값은 비어 있습니다.
2. 애플리케이션 코드로 `python -m service.notification_sender`를 별도 프로세스로 실행하고 자동 재시작을 설정하세요. `DATABASE_URL`, 경로 없는 HTTPS 주소 `PUBLIC_ORIGIN`, 아래 채널별 설정을 주입하세요. 발송용 비밀정보는 발송 프로세스에만 제공합니다. PostgreSQL과 선택한 내부 전송 서비스로의 통신을 허용하세요.
3. 구독을 열기 전에 계정 매핑을 확인하세요. 매핑 또는 자격 증명이 바뀌면 발송 프로세스를 재시작하세요. 발송 중지는 프로세스를 멈추고 웹에서 채널 설정을 제거하면 됩니다. 구독 기록은 유지됩니다. 채널을 영구 폐기하려면 해당 구독을 삭제합니다. 예를 들어 `DELETE FROM notification_subscription WHERE channel='email';`은 이메일 구독과 대기 중인 이메일을 모두 삭제합니다.

### 이메일

| 발송 프로세스 설정 | 값 |
|---|---|
| `TRACEPILOT_SMTP_HOST`, `TRACEPILOT_SMTP_PORT` | SMTP 서버 호스트명과 포트(기본 587). 인증서를 검증하는 STARTTLS가 필수입니다. 사내 CA는 시스템 신뢰 저장소에 추가하세요. |
| `TRACEPILOT_SMTP_FROM` | 표시 이름을 제외한 발신 주소 하나 |
| `TRACEPILOT_SMTP_USER`, `TRACEPILOT_SMTP_PASSWORD` | 인증이 필요하면 둘 다 설정합니다. |
| `TRACEPILOT_SMTP_RECIPIENTS` | 관리자가 제공하는 계정 매핑입니다. 예시는 `{"alice":"alice@example.org"}`입니다. 매핑에 없는 계정으로는 발송할 수 없습니다. |

### 사내 메신저

발송 프로세스에 `TRACEPILOT_MESSENGER_PROVIDER=company.alerts:create`를 설정합니다. 사내 모듈은 발송 이미지에 설치하거나 Python 경로에 마운트하세요. 팩토리 함수는 아래 인터페이스의 객체를 반환합니다.

```python
class Messenger:
    def send(self, *, owner_id, event_id, event, url):
        recipient = directory.resolve(owner_id)
        return client.send_direct(recipient, text=f"{event} {url}", idempotency_key=event_id)

def create():
    return Messenger()
```

조직도 조회와 메신저 클라이언트는 사내 모듈에서 구현하세요. 이벤트 종류는 `failed`, `question`, `completed`입니다. 실패 시 False를 반환하거나 예외를 발생시키세요. 요청에는 시간제한을 설정하고 이벤트 ID로 중복을 제거하세요.

## 발송 보장 범위

DB는 알림 생성과 같은 트랜잭션에서 알림·구독 채널별로 한 건씩 기록합니다. 발송 직전에 권한, 만료, 응답 여부, 구독 상태를 재확인합니다. 전송 중인 요청은 회수할 수 없습니다. 작업을 2분간 선점하며 지수적으로 대기 시간을 늘려 최대 8번 시도합니다. 발송 프로세스는 24시간이 지난 항목을 폐기하고 최종 실패 시 오류 본문을 제외한 이벤트 ID를 로그에 남깁니다. 전송 직후 프로세스가 중단되면 중복 수신할 수 있습니다. SMTP는 같은 Message-ID를 사용하지만 중복 제거를 보장하지 않습니다.

격리된 테스트용 PostgreSQL 서버를 `DATABASE_SERVER`에 지정하고 `python scripts/run-tests.py external_notifications notifications`로 검증합니다. 이 테스트는 모의 전송을 사용합니다. 전체 적용 전에 테스트 계정으로 사내 SMTP와 메신저 발송을 확인하세요.
