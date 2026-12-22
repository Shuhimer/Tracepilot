#### Connect an MCP server

1. Enter a **display name** you will recognize in chat.
2. Use **Test connection** to verify initialization and `tools/list`, then save.
3. Enable the server in **Tool settings** and try a read-only request to verify an actual tool call.

Use **HTTPS** when possible. HTTP traffic is unencrypted. Personal connections to private addresses or HTTP endpoints with credentials require an administrator to approve the origin. You can also use a shared connection.

> Enter **credentials** outside JSON. With `Authorization`, the app adds `Bearer` automatically.

#### Tool permissions

A successful test saves the server's tool list. Choose **Allow**, **Ask first** or **Block** for each tool. A read-only label sent by the server is only a hint. New or changed tools ask until you save the list again.

For servers that require sign-in, choose **OAuth**. Each person signs in with their own account, and calls use only that account's access.

#### Context7 example

Use **Streamable HTTP**, then ask “Find the Flask app.route documentation using Context7.”

```json
{
  "type": "http",
  "url": "https://mcp.context7.com/mcp"
}
```
