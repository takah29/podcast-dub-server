# podcast-dub-server

英語のポッドキャストを日本語の音声に変換し、スマートフォンのポッドキャストアプリで聴くための、自宅の PC で動作する Web アプリケーションです。

- **番組の登録**: 番組名または RSS の URL で番組を登録し、変換する回を選択できます。
- **RSS による配信**: 変換した回を RSS フィードで配信します。ポッドキャストアプリに登録すると、通常の番組と同様に聴取できます。
- **番組情報の翻訳**: 番組と回のタイトル、説明を日本語に翻訳します。画面上で英語表示に切り替えられます。
- **対訳の表示**: 日本語と英語の対訳を、音声と連動して表示します。

音声の変換には [podcast-dub-engine](https://github.com/takah29/podcast-dub-engine) を使用します。変換はすべて PC 上で行い、音声を外部のサービスに送信しません。

[Docker で実行](#docker-で実行する場合)できます。Docker を使用せず、[uv で直接実行](#uv-で実行する場合)することもできます。

## 動作要件

- Linux
- NVIDIA GPU(VRAM 16GB を想定)。詳細は[エンジンの動作要件](https://github.com/takah29/podcast-dub-engine#動作要件)を参照してください
- ディスクの空き容量 約 55GB(モデルと実行環境)。変換した音声の保存には、別途1時間あたり約 30MB を使用します
- 次のいずれか
  - Docker で実行する場合: [Docker Compose v2](https://docs.docker.com/compose/) と [NVIDIA Container Toolkit](https://docs.nvidia.com/datacenter/cloud-native/container-toolkit/latest/install-guide.html)
  - uv で実行する場合: [uv](https://docs.astral.sh/uv/)、ffmpeg、C コンパイラ(変換中に PyTorch が使用)

## インストールと起動

### Docker で実行する場合

```bash
git clone https://github.com/takah29/podcast-dub-server.git
cd podcast-dub-server
cp config.example.toml config.toml              # base_url を設定(下記)
docker compose build
docker compose run --rm server dub setup        # モデル(約 37GB)を Hugging Face から取得。回線速度により 25分程度
docker compose up -d
```

起動後、ブラウザで [`base_url`](#base_url-の設定) の URL を開きます。

| 操作 | コマンド |
|---|---|
| 停止 | `docker compose stop` |
| 再開 | `docker compose up -d` |
| ログの表示 | `docker compose logs -f` |
| 音声の取り出し | `docker compose cp server:/home/app/.local/share/podcast-dub-server/media ./media` |

- モデル(`engine`)と、番組の情報と音声(`data`)は、Docker の volume に保存します。コンテナを再作成しても保持されますが、`docker compose down -v` を実行すると、変換した音声を含めてすべて削除されます。
- ポートを変更するには、`compose.yaml` の `"8710:8710"` の左側の数値と、`base_url` を変更します。`config.toml` の `port` と `data_dir` は変更しないでください。
- エンジンの設定ファイル(YAML)を使用するには、`compose.yaml` の `engine.yaml` の行を有効にします。
- コンテナの外で `dub` を同時に実行しないでください。排他制御が働かず、VRAM が不足します。

### uv で実行する場合

Ubuntu では、uv 以外に必要なものを `sudo apt install ffmpeg build-essential` で導入できます。

```bash
git clone https://github.com/takah29/podcast-dub-server.git
cd podcast-dub-server
cp config.example.toml config.toml              # base_url を設定(下記)
uv sync
uv run dub setup                                # モデル(約 37GB)を Hugging Face から取得。回線速度により 25分程度
uv run podcast-dub-server
```

起動後、ブラウザで [`base_url`](#base_url-の設定) の URL を開きます。終了するには Ctrl-C を押します。

ファイアウォール(ufw)を使用している場合は、スマートフォンからの接続を許可します。アドレスは、使用しているネットワークに合わせて変更してください。

```bash
sudo ufw allow from 192.168.1.0/24 to any port 8710 proto tcp
```

### `base_url` の設定

`config.toml` の `base_url` に、スマートフォンからアクセスできるこの PC の URL を設定します。IP アドレスは `hostname -I` で確認できます。

```toml
base_url = "http://192.168.1.10:8710"
```

IP アドレスが変わると、アプリに登録したフィードを利用できなくなります。ルーターの設定で、この PC の IP アドレスを固定してください。

### サーバーの停止中

アプリでのフィードの更新と音声のダウンロードはできません。ダウンロード済みの回は聴取できます。変換中に停止した場合は、次回の起動後に「続きから再開」を選択できます。

## 使用方法

1. 「番組」のページで、番組名または RSS の URL を入力して番組を登録します。番組名の検索には Apple の検索サービスを使用するため、入力した語が Apple に送信されます。
2. 変換する回の「変換」を押します。番組のページでは、タイトルと説明から回を検索でき、複数の回をまとめて追加することもできます。
3. 「変換開始」を押すと、1話ずつ順に変換します。所要時間の目安は、10分の回で約 10分、50分の回で 30〜40分です。「この回で止める」を押すと、処理中の回が完了した時点で停止します。
4. 変換した回は、ブラウザまたはポッドキャストアプリで聴取できます。

「対訳を読む」では、日本語と英語の対訳を表示します。行を選択すると、その位置から再生します。再生中に画面下部の再生バーの題名を選択すると、再生中の行に移動します。広告として省いた箇所は、薄い色で表示します。

### ポッドキャストアプリへの登録

Podcast Addict での手順は次のとおりです。

1. 「変換済み」のページで、全番組のフィードの URL をコピーするか、QR コードを読み取ります。番組ごとのフィードは、各番組のページで確認できます。
2. アプリの「+」から「RSS フィード」を選択し、URL を貼り付けます。

RSS の URL を登録できるほかのアプリでも利用できます。ただし、アプリの運営会社のサーバーを経由してフィードを取得するアプリでは、自宅の PC に接続できないため利用できません。

## 設定

`config.toml` で次の項目を設定できます。

| 項目 | 既定 | 内容 |
|---|---|---|
| `base_url` | (必須) | スマートフォンからアクセスできる、この PC の URL |
| `port` | `8710` | 待ち受けるポート |
| `data_dir` | `~/.local/share/podcast-dub-server` | 番組の情報と音声の保存先 |
| `refresh_interval_min` | `60` | 新着を取得する間隔(分) |
| `audio_kbps` | `64` | 日本語音声のビットレート(kbps、32〜160)。値が大きいほど音質が向上し、ファイルサイズも増加します。次回の変換から反映されます |
| `keep_workdir` | `false` | 変換の中間ファイル(1話あたり最大約 1GB)を、変換後も保持します |
| `[engine]` `command` | 同じ環境の `dub` | エンジンのコマンド |
| `[engine]` `config` | なし | エンジンの設定ファイル(YAML)のパス |

既定以外の設定ファイルを使用する場合は、`uv run podcast-dub-server --config <ファイル>` で起動します。

### 読み上げの声

既定では、エンジンに同梱された男女各4種類の声で読み上げます。声の指定や、元の音声を参照に使用する方法は、エンジンの[声の設定](https://github.com/takah29/podcast-dub-engine#声の設定)を参照してください。設定は、`[engine]` の `config` で指定する YAML に記述します。

### 変換の記録

認識結果、訳文、読み上げの検査結果、ログなど、変換の過程で生成したテキストを、`data_dir` の `media/<番組>/<回の番号>.records.tar.gz` に保存します。訳文や声に問題がある場合の調査に使用できます。回の音声を削除すると、この記録も削除されます。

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

## トラブルシューティング

- **スマートフォンからアクセスできない場合**: PC とスマートフォンが同じネットワークに接続されていること、`base_url` の IP アドレスとファイアウォールの設定が正しいことを確認してください。
- **変換に失敗した場合**: 「キュー」のページに理由が表示されます。「再試行」を押すと、完了した工程を省略して再開します。
- **「先に `dub setup` を実行してください」と表示される場合**: `docker compose run --rm server dub setup`(uv では `uv run dub setup`)を再度実行してください。
- **「他の dub の終了待ち」と表示される場合**: 同じ PC でほかの `dub` が実行中です。終了後、自動的に変換を開始します。

## 開発

```bash
uv run pytest       # テスト(エンジンの代替プログラムを使用するため、GPU は不要)
uv run ruff check . # 静的解析
uv run ty check     # 型検査
```

## ライセンス

[MIT License](LICENSE.md) で公開しています。同梱の htmx には [Zero-Clause BSD](src/podcast_dub_server/static/htmx.LICENSE.txt) が適用されます。
