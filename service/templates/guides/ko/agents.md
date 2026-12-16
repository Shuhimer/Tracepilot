#### A2A 에이전트 연결

1. **표시 이름**과 A2A v0.3 **JSON-RPC 요청 주소**를 입력하세요. 에이전트 카드 주소는 사용할 수 없습니다.
2. 인증키는 JSON과 별도로 입력하세요. `Authorization`에는 `Bearer`가 자동으로 붙습니다.
3. **연결 테스트**에 성공하면 저장하세요.

**HTTPS**를 권장합니다. HTTP는 통신 내용을 암호화하지 않습니다. 개인 연결에서 사설망 주소를 사용하거나 HTTP로 인증키를 보내려면 관리자가 해당 주소를 허용해야 합니다. 공용 연결도 사용할 수 있습니다.

> **실제 요청이 전송됩니다.** 고정 기능을 지정하면 테스트 중에도 실행되므로 조회용 기능을 선택하세요.

#### Immersive Commons 예시

**단일 응답**으로 등록한 뒤 대화에서 `@`로 에이전트를 선택하고 발표 목록을 요청하세요.

```json
{
  "type": "jsonrpc",
  "url": "https://www.immersivecommons.com/api/a2a",
  "capability": "ic_presentations_list"
}
```
