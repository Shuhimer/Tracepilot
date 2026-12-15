#### A2A エージェントの接続

1. **表示名**と A2A v0.3 の **JSON-RPC エンドポイント**を入力します。エージェントカードの URL は使えません。
2. 認証キーは JSON の外で入力します。`Authorization` では `Bearer` が自動で付きます。
3. **接続テスト**に成功したら保存します。

> **実際にリクエストが送信されます。** 固定機能を指定するとテストで実行されるため、読み取り専用の機能を選んでください。

#### Immersive Commons の例

**単一応答**で登録し、チャットで `@` を入力してエージェントを選び、発表一覧を依頼します。

閉域網では管理者が登録した内部の共有接続を使ってください。

```json
{
  "type": "jsonrpc",
  "url": "https://www.immersivecommons.com/api/a2a",
  "capability": "ic_presentations_list"
}
```
