#### Connect an A2A agent

1. If you know the agent card URL, enter it and select **Fill in from card** to add the name, endpoint and skills. Otherwise enter a **display name** and the A2A v0.3 **JSON-RPC endpoint**.
2. Enter credentials outside JSON. With `Authorization`, the app adds `Bearer` automatically.
3. Select **Test connection**, then save after it passes.

Use **HTTPS** when possible. HTTP traffic is unencrypted. Personal connections to private addresses or HTTP endpoints with credentials require an administrator to approve the origin. You can also use a shared connection.

> **Testing sends a real request.** If you specify a fixed capability, the test runs it. Choose a read-only operation.

#### Work that continues in a chat

- Later requests in the same chat keep the agent's context.
- Long tasks are checked until they finish. If the agent asks a question, answer it in the same chat.
- Files you receive are saved under `agent-files/` in the workspace.

#### Immersive Commons example

Use **single response**, select the agent with `@` in chat and ask for the presentation list.

```json
{
  "type": "jsonrpc",
  "url": "https://www.immersivecommons.com/api/a2a",
  "capability": "ic_presentations_list"
}
```
