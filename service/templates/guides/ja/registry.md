#### パッケージレジストリの設定

1. PyPI または npm を選び、そのパッケージマネージャーで未使用の別名を入力します。半角英数字で始め、半角英数字と `.`, `_`, `-` のみで 64 文字以内にします。
2. URL だけでも登録できます。設定を直接入力する場合やファイルから読み込む場合は、以下の例を参考にしてください。例の URL をミラーのベース URL に置き換えます。PyPI では Simple API のパス（通常は `/simple/`）を使います。

HTTPS を推奨します。HTTP は通信が暗号化されず、転送中に改ざんされるおそれがあります。信頼できる内部ミラーでのみ使用してください。

**PyPI · HTTPS · `pip.conf`**

```ini
[global]
index-url = https://pypi.org/simple/
```

**PyPI · HTTP · `pip.conf`**

```ini
[global]
index-url = http://packages.internal:8081/pypi/simple/
trusted-host = packages.internal:8081
```

**npm · HTTPS · `.npmrc`**

```ini
registry=https://registry.npmjs.org/
strict-ssl=true
```

**npm · HTTP · `.npmrc`**

```ini
registry=http://packages.internal:8081/npm/
```

HTTP の PyPI では `trusted-host` は任意です。インデックスのホスト名だけを指定するか、一致するポート番号も含めます。ポート番号や設定自体を省略しても、上の例ではワーカーは `packages.internal:8081` だけを信頼します。HTTPS では `trusted-host` を省きます。

#### 対応する設定

- 印字可能な ASCII 文字と LF または CRLF の改行で 8 KiB 以内に収めます。各キーは 1 回だけ指定し、字下げ、コメント、認証情報、トークンは省きます。URL はクエリとフラグメントを含めず、2,048 文字以内にします。
- `pip.conf` には `[global]` と `index-url` が必要です。`timeout`（1–600 秒）、`retries`（0–10）、`disable-pip-version-check`（`true` または `false`）も指定できます。
- `.npmrc` には `registry` が必要です。`strict-ssl=true`、`audit` と `fund`（`true` または `false`）、`fetch-timeout`（1–600000 ミリ秒）、`fetch-retries`（0–10）も指定できます。

#### 接続テストと保存、動作確認

1. `requests` や `lodash` などミラーにあるパッケージ名をバージョンや URL なしで入力し、接続をテストします。既定のワーカーはランタイムジョブと同じ設定を使い、既定のパッケージ用 ConfigMap と共有キャッシュは使いません。
2. 全段階で成功すると**保存**が有効になります。テスト開始から10分以内に保存してください。入力を変更した場合や期限が切れた場合は再度テストします。
3. ランタイムプロファイルの PyPI または npm で別名を選びます。プロファイルから追加した場合は自動で選択されます。プロファイルを保存し、**パッケージレジストリの診断**でそのプロファイルを選び、同じパッケージをテストします。もう一方のパッケージ欄は空にします。

#### 段階別のトラブルシューティング

- **待機中またはランタイム環境** — ワーカーの空き容量、コントローラー、Job、ワーカーイメージ、テストの制限時間を確認します。
- **パッケージメタデータ（HTTP GET）** — 404 ならベースパスとパッケージ名、401、403、407 ならゲートウェイのアクセス権を確認します。
- **インストール** — pip にはワーカーの Python バージョンとプラットフォームに対応する wheel が必要です。pip の登録テストでは依存パッケージのインストールを省きます。npm ではアーカイブと依存パッケージを確認します。
- **取得時やインストール時のネットワーク・TLS エラー** — ワーカーの DNS と、ランタイムの NetworkPolicy がレジストリとダウンロード先の実際の TCP ポートへの送信を許可しているか確認します。証明書のホスト名と証明書チェーンも確認します。プライベート CA は運用担当者にランタイム CA バンドル（`RUNTIME_CA_CONFIG_MAP`）への追加を依頼します。
