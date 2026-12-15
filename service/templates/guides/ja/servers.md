#### MCP サーバーの接続

1. チャットで識別しやすい**表示名**を入力します。
2. **接続テスト**で初期化と `tools/list` の応答を確認し、保存します。
3. **ツール設定**でサーバーを有効にし、読み取り専用のリクエストでツールの動作を確認します。

> **認証キー**は JSON の外で入力します。`Authorization` では `Bearer` が自動で付きます。

#### Context7 の例

**Streamable HTTP** で接続し、「Context7 で Flask の app.route のドキュメントを探して」と依頼します。

閉域網では管理者が登録した内部の共有接続を使ってください。

```json
{
  "type": "http",
  "url": "https://mcp.context7.com/mcp"
}
```
