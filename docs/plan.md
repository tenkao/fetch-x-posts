### 1. ドキュメント概要

- **プロジェクト名**: fetch-x-posts
- **目的**: 指定したJST日時範囲とハッシュタグに一致するX（旧Twitter）のポストを取得し、Webアプリで扱いやすいJSON形式で保存する。
- **実装方針**: Python単一スクリプト `fetch_x_posts.py` として実装する。API呼び出し部分とローカルでテストできる処理は関数分割する。

### 2. 前提

- 取得には xAI Grok API の `x_search` ツールを使う。
- APIキーはコードに直書きせず、環境変数 `XAI_API_KEY` から読む。
- ユーザーはJSTで日時を指定する。
- スクリプト側でJSTをUTCへ変換し、日時範囲は `x_search(from_date=..., to_date=...)` のツール引数に渡す。
- 実API呼び出しは、ユーザーが明示的に依頼した場合のみ行う。
- API仕様やレスポンス形状は変更される可能性があるため、API呼び出し部分とレスポンス抽出部分は分離する。

### 3. 機能要件

- 指定ハッシュタグを含むポストを取得する。
- 指定開始日時から指定終了日時までの範囲を対象にする。
- 検索モードは `Latest` または `Top` を指定できる。
- 検索クエリには日時演算子を含めず、ハッシュタグとページング用の追加条件のみを含める。
- 必要に応じて `max_id:` を使い、古い投稿へページングする。
- Post IDを基準に重複排除する。
- 取得済みデータを一時ファイルへ定期保存する。
- 一時ファイルが存在する場合は、そこから再開できる。
- APIエラーや一時的な通信失敗に対してリトライする。
- 最終結果をJSONファイルに保存する。
- 実APIに依存しない処理はテスト可能にする。

### 4. CLI仕様

実装するスクリプト名は `fetch_x_posts.py` とする。

基本実行例:

```bash
XAI_API_KEY="..." python3 fetch_x_posts.py \
  --hashtag "#some_hash_tag" \
  --start-jst "2026-06-06 16:30" \
  --end-jst "2026-06-06 21:00"
```

CLI引数:

- `--hashtag`: 必須。`#` の有無はどちらでも受け付け、内部では `#` 付きに正規化する。
- `--start-jst`: 必須。JSTの開始日時。例: `2026-06-06 16:30`
- `--end-jst`: 必須。JSTの終了日時。例: `2026-06-06 21:00`
- `--output`: 任意。指定した場合、そのパスに最終JSONを保存する。省略時は自動生成する。
- `--temp`: 任意。指定した場合、そのパスを一時保存に使う。省略時は最終JSONファイル名から自動生成する。
- `--limit`: 任意。デフォルト `100`。
- `--model`: 任意。デフォルト `grok-4.3`。
- `--search-mode`: 任意。`Latest` または `Top`。デフォルト `Latest`。
- `--sleep`: 任意。デフォルト `1.5` 秒。
- `--max-retries`: 任意。デフォルト `5`。
- `--save-every`: 任意。デフォルト `100`。
- `--no-resume`: 任意。一時ファイルが存在しても再開せず新規取得する。
- `--debug-response`: 任意。最初のAPIレスポンスを指定パスへJSON保存し、レスポンス形状の調査に使う。
  - `citations` がJSON文字列で返った場合は、JSON配列として保存する。

### 5. 日時仕様

- 入力はJSTとして扱う。
- `YYYY-MM-DD HH:MM` と `YYYY-MM-DD HH:MM:SS` を受け付ける。
- `YYYY-MM-DDTHH:MM` と `YYYY-MM-DDTHH:MM:SS` も受け付ける。
- `start-jst` は `end-jst` より前でなければならない。
- `x_search` に渡す日時はUTCの `datetime` として扱う。
- 一時ファイルやログで使うUTC検索文字列表現は `YYYY-MM-DD_HH:MM:SS_UTC` 形式にする。

例:

- 入力: `2026-06-06 16:30` JST
- UTC検索文字列: `2026-06-06_07:30:00_UTC`

### 6. 出力ファイル仕様

`--output` が指定された場合:

- 指定されたパスへ最終JSONを保存する。
- 相対パスは実行時のカレントディレクトリ基準で解釈する。
- 絶対パスも受け付ける。

`--output` が省略された場合:

- 実行時のカレントディレクトリに、以下の形式で保存する。

```text
x_posts_{hashtag}_{yyyymmdd}_{HHMM}.json
```

例:

```text
x_posts_some_hash_tag_20260606_1630.json
x_posts_猫の日_20260606_1630.json
```

`hashtag` 部分の正規化:

- 先頭の `#` は取り除く。
- 日本語、英数字、アンダースコアはそのまま残す。
- スペースやファイル名として扱いづらい記号は `_` に置き換える。
- 連続する `_` は1つにまとめる。
- 前後の `_` は取り除く。
- 正規化後に空文字列になった場合は `hashtag` を使う。

日時部分:

- `yyyymmdd` と `HHMM` は `--start-jst` から生成する。
- 秒が指定されていてもファイル名には含めない。

一時ファイル:

- `--temp` が指定された場合は、そのパスを使う。
- `--temp` が省略された場合は、最終JSONファイル名の `.json` を `.temp.json` に置き換える。
- 例: `x_posts_猫の日_20260606_1630.temp.json`

### 7. 検索クエリ仕様

基本形:

```text
#some_hash_tag
```

ページング時:

```text
#some_hash_tag max_id:1234567890
```

注意:

- 日時範囲はクエリ文字列の `since:` / `until:` ではなく、`x_search(from_date=..., to_date=...)` のツール引数で制約する。
- `max_id` の有効性はGrok API / `x_search` 側の挙動に依存する。
- `max_id` には、前回レスポンス内で確認できた最小のPost IDを使う。
- 同じPost IDを再取得する可能性があるため、必ず重複排除を行う。

### 8. 主要処理フロー

1. CLI引数を読み込む。
2. `XAI_API_KEY` の存在を確認する。
3. JST日時をパースし、UTC検索文字列へ変換する。
4. ハッシュタグを正規化する。
5. 出力ファイル名と一時ファイル名を決定する。
6. 一時ファイルが存在し、`--no-resume` が指定されていなければ再開データを読み込む。
7. 検索クエリを構築する。
8. `x_search` を使い、日時範囲はツール引数、ハッシュタグ、検索モード、`max_id` はプロンプトとして渡して実行する。
9. APIレスポンスからポスト配列を抽出する。
10. ポストを正規化する。
11. Post IDで重複排除し、新規ポストだけを蓄積する。
12. 次ページ用の `max_id` を更新する。
13. 各ページ処理後に一時保存する。
14. 終了条件に達するまで繰り返す。
15. 最終JSONを出力する。
16. 正常終了時は一時ファイルを削除する。

### 9. 終了条件

以下のいずれかで取得を終了する。

- APIレスポンスからポストが抽出できなかった。
- `x_search` が成功し、本文と引用情報から検索結果0件と判断できた。
- レスポンス内に新規Post IDがなかった。
- `max_id` を更新できなかった。
- リトライ上限に達した。

「新規取得件数が5件未満なら終了」のような曖昧な条件は使わない。

### 10. 一時保存・再開仕様

一時ファイルには、最低限以下を保存する。

```json
{
  "version": 1,
  "hashtag": "#some_hash_tag",
  "start_utc": "2026-06-06_07:30:00_UTC",
  "end_utc": "2026-06-06_12:00:00_UTC",
  "max_id": "1234567890",
  "seen_ids": ["123", "456"],
  "posts": [],
  "pages_completed": 1,
  "updated_at": "2026-06-07T05:12:34Z"
}
```

再開時の検証:

- 一時ファイル内の `hashtag`, `start_utc`, `end_utc` が今回の指定と一致する場合のみ再開する。
- 一致しない場合はエラーにし、ユーザーに `--no-resume` または別の `--temp` を使うよう促す。
- 壊れた一時ファイルは自動で上書きしない。エラーとして停止する。

### 11. 出力JSON仕様

最終出力は以下の形に正規化する。

```json
{
  "query": "#some_hash_tag",
  "hashtag": "#some_hash_tag",
  "start_jst": "2026-06-06T16:30:00+09:00",
  "end_jst": "2026-06-06T21:00:00+09:00",
  "start_utc": "2026-06-06T07:30:00+00:00",
  "end_utc": "2026-06-06T12:00:00+00:00",
  "total": 312,
  "fetched_at": "2026-06-07T05:12:34Z",
  "posts": [
    {
      "id": "20632294...",
      "timestamp": "2026-06-06T11:59:57Z",
      "author_name": "ユーザー名",
      "username": "handle",
      "content": "本文...",
      "like_count": 42,
      "repost_count": 0,
      "reply_count": 0,
      "quote_count": 0,
      "media_urls": ["https://..."],
      "url": "https://x.com/handle/status/20632294...",
      "raw": {}
    }
  ]
}
```

### 12. APIレスポンス抽出仕様

`xai-sdk` のレスポンス形状が変わる可能性を考慮し、投稿抽出は `extract_posts(response)` に分離する。

抽出候補:

- `response.tool_calls`
- `response.choices[*].message.tool_calls`
- tool call内の `function.result`
- JSON文字列として返ってくる `function.arguments` または類似フィールド
- `posts`, `data`, `results` のようなキー

### 13. エラー処理・リトライ

- API呼び出しで例外が発生した場合、最大 `--max-retries` 回までリトライする。
- リトライ間隔は指数バックオフを使う。
- リトライ中も一時ファイルは保持する。
- リトライ上限に達した場合:
  - 取得済みデータを一時ファイルに保存する。
  - 最終JSONは正常完了扱いでは出力しない。
  - 終了コードは非ゼロにする。

### 14. テスト方針

実APIを呼ばずに、最低限以下をテストする。

- JST日時パース。
- JSTからUTCへの変換。
- ハッシュタグ正規化。
- 出力ファイル名生成。
- 一時ファイル名生成。
- 検索クエリ生成。
- 投稿ID抽出。
- 投稿正規化。
- レスポンス抽出関数の代表パターン。
- 一時ファイルの条件不一致検出。

### 15. 使用方法

依存関係:

```bash
pip install xai-sdk
```

実行:

```bash
XAI_API_KEY="..." python3 fetch_x_posts.py \
  --hashtag "#猫の日" \
  --start-jst "2026-06-06 16:30" \
  --end-jst "2026-06-06 21:00"
```

保存先を明示する場合:

```bash
XAI_API_KEY="..." python3 fetch_x_posts.py \
  --hashtag "#猫の日" \
  --start-jst "2026-06-06 16:30" \
  --end-jst "2026-06-06 21:00" \
  --output /Users/tenkao/Desktop/x_posts_猫の日_20260606_1630.json
```

APIレスポンス形状を確認する場合:

```bash
XAI_API_KEY="..." python3 fetch_x_posts.py \
  --hashtag "#猫の日" \
  --start-jst "2026-06-06 16:30" \
  --end-jst "2026-06-06 21:00" \
  --debug-response debug_response.json
```

Top検索で試す場合:

```bash
XAI_API_KEY="..." python3 fetch_x_posts.py \
  --hashtag "#学マス2nd_HIF_DAY1" \
  --start-jst "2026-06-06 16:50" \
  --end-jst "2026-06-06 21:00" \
  --search-mode Top \
  --debug-response debug_response_gakumas_top.json
```
