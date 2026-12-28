# 導入と運用

Docker で実行する場合の導入手順は、[README](../README.md#クイックスタート) を参照してください。ここでは、uv で実行する手順と、ネットワークの設定、導入後の運用について説明します。

## uv で実行する

[uv](https://docs.astral.sh/uv/)、ffmpeg、C コンパイラ(変換中に PyTorch が使用)が必要です。Ubuntu では、uv 以外を次のコマンドで導入できます。

```bash
sudo apt install ffmpeg build-essential
```

[README](../README.md#クイックスタート) と同じ手順で `config.toml` を用意し、次のコマンドで起動します。

```bash
uv sync
uv run dub setup
uv run podcast-dub-server
```

終了するには Ctrl-C を押します。`config.toml` 以外の設定ファイルを使用する場合は、`uv run podcast-dub-server --config <ファイル>` で起動します。

## ネットワークの設定

IP アドレスが変わると、アプリに登録したフィードを利用できなくなります。ルーターの設定で、この PC の IP アドレスを固定してください。

uv で実行し、ファイアウォール(ufw)を使用している場合は、スマートフォンからの接続を許可します。アドレスは、使用しているネットワークに合わせて変更してください。

```bash
sudo ufw allow from 192.168.1.0/24 to any port 8710 proto tcp
```

ポートを変更する場合は、`base_url` のポートに加えて、Docker では `compose.yaml` の `"8710:8710"` の左側の数値を、uv では `config.toml` の `port` を変更します。

## 停止と再開

| 操作 | Docker | uv |
|---|---|---|
| 停止 | `docker compose stop` | Ctrl-C |
| 再開 | `docker compose up -d` | `uv run podcast-dub-server` |
| ログの表示 | `docker compose logs -f` | 端末に表示 |

停止中は、アプリでのフィードの更新と音声のダウンロードはできません。ダウンロード済みの回は聴けます。変換中に停止した場合は、次回の起動後に「続きから再開」を選択できます。

## 更新

Docker で実行している場合:

```bash
git pull
docker compose build
docker compose run --rm server dub setup
docker compose up -d
```

uv で実行している場合:

```bash
git pull
uv sync
uv run dub setup
uv run podcast-dub-server
```

## データの保存先

Docker では、モデルと実行環境を `engine`、番組の情報と音声を `data` という volume に保存します。コンテナを再作成しても保持されますが、`docker compose down -v` を実行すると、変換した音声を含めてすべて削除されます。音声は、次のコマンドで取り出せます。

```bash
docker compose cp server:/home/app/.local/share/podcast-dub-server/media ./media
```

uv では、番組の情報と音声を [`data_dir`](configuration.md#configtoml-の項目) に保存します。

認識結果、訳文、読み上げの検査結果、ログなど、変換の過程で生成したテキストは、`media/<番組>/<回の番号>.records.tar.gz` に保存します。訳文や声に問題がある場合の調査に使用できます。回の音声を削除すると、この記録も削除されます。

## トラブルシューティング

- **スマートフォンからアクセスできない場合**: PC とスマートフォンが同じネットワークに接続されていること、`base_url` の IP アドレスとファイアウォールの設定が正しいことを確認してください。
- **変換に失敗した場合**: 「キュー」のページに理由が表示されます。「再試行」を押すと、完了した工程を省略して再開します。
- **「先に `dub setup` を実行してください」と表示される場合**: `docker compose run --rm server dub setup`(uv では `uv run dub setup`)を再度実行してください。
- **「他の dub の終了待ち」と表示される場合**: 同じ PC でほかの `dub` が実行中です。終了後、自動的に変換を開始します。

## 制限事項

- **同時に変換できる回**: 1話のみです。変換中は、番組情報の翻訳も停止します。
- **エンジンの併用**: Docker で実行している場合は、コンテナの外で `dub` を同時に実行しないでください。排他制御が働かず、VRAM が不足します。
- **訳文と読み上げ**: 誤訳や読み誤りが残ることがあります。詳細は、エンジンの[制限事項](https://github.com/takah29/podcast-dub-engine/blob/main/docs/cli.md#制限事項)を参照してください。

## 開発

```bash
uv run pytest       # テスト(エンジンの代替プログラムを使用するため、GPU は不要)
uv run ruff check . # 静的解析
uv run ty check     # 型検査
```
