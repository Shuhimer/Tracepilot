#### MCP 서버 연결

1. 대화에서 알아보기 쉬운 **표시 이름**을 입력하세요.
2. **연결 테스트**로 초기화와 `tools/list` 응답을 확인한 뒤 저장하세요.
3. 대화의 **도구 설정**에서 서버를 켜고 읽기 전용 요청으로 실제 호출을 확인하세요.

> **인증키**는 JSON과 별도로 입력하세요. `Authorization`을 선택하면 `Bearer`가 자동으로 붙습니다.

#### Context7 예시

**Streamable HTTP**로 연결한 뒤 “Context7으로 Flask의 app.route 문서를 찾아줘”라고 요청하세요.

폐쇄망에서는 공개 예시 대신 관리자가 등록한 내부 공용 연결을 사용하세요.

```json
{
  "type": "http",
  "url": "https://mcp.context7.com/mcp"
}
```
