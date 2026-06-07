# AGENTS.md

## プロジェクト範囲

- このリポジトリは `fetch-x-posts` 用です。指定したハッシュタグとJST日時範囲に一致するXポストを、xAI Grok API の `x_keyword_search` を使って取得するPython CLIを作ります。
- 実装要件は [docs/plan.md](docs/plan.md) を正としてください。
- 現在の [fetch_x_posts.py](fetch_x_posts.py) は試作版です。`docs/plan.md` に沿って再実装する際は、破棄または全面的に置き換えて構いません。

## 実装ルール

- APIキーや秘密情報をコードに直書きしないでください。
- xAI APIキーは `XAI_API_KEY` 環境変数から読み込んでください。
- ユーザーが明示的に依頼するまで、実APIを呼び出す実行や検証は行わないでください。
- API呼び出し部分と、ローカルでテストできるロジックは分離してください。
- 日本語ハッシュタグは、[docs/plan.md](docs/plan.md) のファイル名ルールに従って生成ファイル名に残してください。
- プロジェクトで仮想環境用コマンドを定義するまでは、例や確認コマンドでは `python3` を使ってください。

## 確認

- Pythonコードを編集した後は、最低限以下を実行してください。

```bash
python3 -m py_compile fetch_x_posts.py
```

- テストを追加した場合は、完了報告前に該当する `pytest` コマンドを実行してください。
