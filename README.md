# podcast-dub-server

英語のポッドキャストを日本語の音声に変換して、スマホのポッドキャストアプリで聴くためのサーバーです。自宅の PC で動かします。

- 番組を名前か RSS の URL で追加し、聴きたい回を選んで変換します。
- 変換した回は RSS で配信します。ポッドキャストアプリに登録すると、普通の番組と同じように聴けます。
- 番組のタイトルと説明も日本語になります。画面では英語と切り替えられます。
- 変換は [podcast-dub-engine](https://github.com/takah29/podcast-dub-engine) が行います。すべて手元の PC で処理し、音声を外部のサービスに送りません。

> [!IMPORTANT]
> - **信頼できる LAN の中だけで使ってください。** ログインがなく、同じ LAN の誰でも操作できます。インターネットに公開しないでください。
> - **他人の声を複製する機能を含みます。** 変換した音声の公開や配布、本人になりすます使い方はしないでください。使うモデルのライセンスと利用条件にも従ってください。

## 必要なもの

- Linux と NVIDIA GPU(VRAM 16GB を想定)。詳しくは[エンジンの説明](https://github.com/takah29/podcast-dub-engine#必要なもの)を見てください。
- [uv](https://docs.astral.sh/uv/)、git、ffmpeg、C コンパイラ(Ubuntu なら `sudo apt install git ffmpeg build-essential`)。C コンパイラは、変換中に PyTorch が使います。Docker で動かすなら、代わりに [Docker](#docker-で動かす) の節のもの
- ディスクの空き 50GB ほど(モデルとその実行環境)。変換した音声は、1時間で約 30MB です。

## 導入

```bash
git clone https://github.com/takah29/podcast-dub-server.git
cd podcast-dub-server
uv sync
uv run dub setup          # モデルの取得(約 33GB)。回線によりますが、25分ほど
cp config.example.toml config.toml
```

`config.toml` の `base_url` を、スマホから見えるこの PC の URL に書き換えます。IP アドレスは `hostname -I` で分かります。

```toml
base_url = "http://192.168.1.10:8710"
```

> [!NOTE]
> ルーターの設定で、この PC の IP アドレスを固定しておいてください。変わると、アプリに登録したフィードが使えなくなります。

ファイアウォール(ufw)を使っている場合は、LAN からの接続だけを許可します。アドレスは自分の LAN に合わせてください。

```bash
sudo ufw allow from 192.168.1.0/24 to any port 8710 proto tcp
```

## 起動と終了

```bash
uv run podcast-dub-server
```

ブラウザで `base_url` の URL を開きます。終わるときは Ctrl-C を押します。変換の途中で終えても、次に起動したときに「続きから再開」できます。

サーバーを止めている間は、アプリでのフィードの更新とダウンロードが失敗します。ダウンロード済みの回は聴けます。起動した後に、アプリで更新してください。

## Docker で動かす

uv の代わりに Docker でも動かせます。画面と使い方は同じです。

Docker Compose v2 と、[NVIDIA Container Toolkit](https://docs.nvidia.com/datacenter/cloud-native/container-toolkit/latest/install-guide.html) が必要です。Python や ffmpeg を PC に入れる必要はありません。

```bash
git clone https://github.com/takah29/podcast-dub-server.git
cd podcast-dub-server
cp config.example.toml config.toml              # base_url を、スマホから見えるこの PC の URL に書き換える
docker compose build
docker compose run --rm server dub setup        # モデルの取得(約 33GB)。回線によりますが、25分ほど
docker compose up -d
```

止めるときは `docker compose stop`、もう一度動かすときは `docker compose up -d` です。変換の途中で止めても、「続きから再開」できます。ログは `docker compose logs -f` で見られます。

> [!WARNING]
> **Docker で公開したポートは、ufw の制限を受けません。** ufw で閉じていても、この PC に届く相手なら誰でも開けます。信頼できる LAN の中だけで使い、ルーターでこのポートをインターネットに転送しないでください。

- **PC の側で `dub` を同時に動かさないでください。** コンテナの中と外では、GPU を使う処理を1つに限る仕組みが働かず、VRAM が足りなくなります。
- モデル(`engine`)と、番組の情報と音声(`data`)は、Docker の volume に置きます。コンテナを作り直しても残ります。`docker compose down -v` は、変換した音声も含めてすべて消します。
- 音声を取り出すには、`docker compose cp server:/home/app/.local/share/podcast-dub-server/media ./media` を実行します。
- ポートを変えるには、`compose.yaml` の `"8710:8710"` の左の数字と、`base_url` を変えます。`config.toml` の `port` と `data_dir` は変えないでください。
- エンジンの設定(YAML)を使うには、`compose.yaml` の `engine.yaml` の行を有効にします。

更新するときは、次のようにします。

```bash
git pull
docker compose build
docker compose run --rm server dub setup
docker compose up -d
```

## 使い方

1. 「番組」で、番組名か RSS の URL を入れて追加します。番組名の検索には Apple の検索サービスを使い、入れた言葉が Apple に送られます。
2. 聴きたい回の「変換」を押します。番組のページでは、タイトルと説明から回を検索できます。複数の回を選んで、まとめて入れることもできます。
3. 上の「変換開始」を押します。1話ずつ順に変換します。10分の回で15〜25分ほどかかります。「この回で止める」を押すと、いまの回が終わったところで止まります。
4. 変換した回は、画面でもアプリでも聴けます。画面の「対訳を読む」では、日本語と英語を並べて読め、行を押すとそこから再生します。日本語版の再生中は、画面下の再生バーの題名を押すと、対訳の再生中の行へ移ります。広告として省いた文は、薄い色で表示します。画面で聴くときは、同じブラウザなら前回の続きから始まります。

### Podcast Addict への登録

1. 「変換済み」のページで、全番組のフィードの URL をコピーするか、QR コードを読み取ります。番組ごとのフィードは、それぞれの番組のページにあります。
2. アプリの「+」から「RSS フィード」を選び、URL を貼り付けます。

RSS の URL を登録できるアプリなら、ほかのものでも使えます。ただし、アプリの運営会社のサーバーがフィードを取りに行く方式のものでは、自宅の PC に届かないので使えません。

## 設定

`config.toml` に書きます。

| 項目 | 既定 | 内容 |
|---|---|---|
| `base_url` | (必須) | スマホから見える、この PC の URL |
| `port` | `8710` | 待ち受けるポート |
| `data_dir` | `~/.local/share/podcast-dub-server` | 番組の情報と音声の置き場所 |
| `refresh_interval_min` | `60` | 新着を取得する間隔(分) |
| `audio_kbps` | `64` | 日本語版の音声のビットレート(kbps、32〜160)。大きいほど音質が良く、ファイルも大きくなります。次に変換する回から効きます |
| `keep_workdir` | `false` | 変換の途中のファイル(1話で最大 1GB ほど)を、変換後も残す |
| `[engine]` `command` | 同じ環境の `dub` | エンジンのコマンド |
| `[engine]` `config` | なし | エンジンの設定(YAML)。声や読み上げのモデルを変えられます |

読み上げの声などの設定は、[エンジンの説明](https://github.com/takah29/podcast-dub-engine#声の設定)を見てください。

変換の途中のテキスト(英語の聞き取り、訳、読み上げの検査、ログ)は、`data_dir` の `media/<番組>/<回の番号>.records.tar.gz` に圧縮して残します。訳や声がおかしいときに、原因を調べるためのものです。回の音声を消すと、一緒に消えます。

別の設定ファイルを使うときは、`uv run podcast-dub-server --config <ファイル>` で起動します。

## 更新

```bash
git pull
uv sync
uv run dub setup
```

## うまくいかないとき

- **スマホから開けない**: PC とスマホが同じ LAN にあるか、`base_url` の IP アドレスとファイアウォールの設定が正しいかを確かめてください。
- **変換が失敗した**: 「キュー」のページに理由が出ます。「再試行」で、終わった工程を飛ばして続きから始めます。
- **「先に `dub setup` を実行してください」と出る**: `uv run dub setup`(Docker なら `docker compose run --rm server dub setup`)をもう一度実行してください。
- **「他の dub の終了待ち」と出る**: 同じ PC で別の `dub` が動いています。終わると自動で始まります。

## 開発

```bash
uv run pytest       # GPU は要りません。偽のエンジンを使います
uv run ruff check .
uv run ty check
```

## ライセンス

[MIT](LICENSE.md)。同梱の htmx は [Zero-Clause BSD](src/podcast_dub_server/static/htmx.LICENSE.txt) です。
