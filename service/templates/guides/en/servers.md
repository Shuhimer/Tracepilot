#### Connect an MCP server

1. Enter a **display name** you will recognize in chat.
2. Use **Test connection** to verify initialization and `tools/list`, then save.
3. Enable the server in **Tool settings** and try a read-only request to verify an actual tool call.

> Enter **credentials** outside JSON. With `Authorization`, the app adds `Bearer` automatically.

#### Context7 example

Use **Streamable HTTP**, then ask “Find the Flask app.route documentation using Context7.”

On a closed network, use an internal shared connection registered by an administrator.

```json
{
  "type": "http",
  "url": "https://mcp.context7.com/mcp"
}
```
