#### Connect an A2A agent

1. Enter a **display name** and the A2A v0.3 **JSON-RPC endpoint**. An agent card URL will not work.
2. Enter credentials outside JSON. With `Authorization`, the app adds `Bearer` automatically.
3. Select **Test connection**, then save after it passes.

Use **HTTPS** when possible. HTTP traffic is unencrypted. Personal connections to private addresses or HTTP endpoints with credentials require an administrator to approve the origin. You can also use a shared connection.

> **Testing sends a real request.** If you specify a fixed capability, the test runs it. Choose a read-only operation.

#### Immersive Commons example

Use **single response**, select the agent with `@` in chat and ask for the presentation list.

```json
{
  "type": "jsonrpc",
  "url": "https://www.immersivecommons.com/api/a2a",
  "capability": "ic_presentations_list"
}
```
