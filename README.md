# podcast-dub-server

英語のポッドキャストを日本語の音声に変換し、スマートフォンのポッドキャストアプリで聴くための、ローカルの PC で動作する Web アプリケーションです。

番組を登録して変換する回を選ぶと、日本語の音声を作成し、RSS フィードで配信します。番組と回のタイトル、説明も日本語に翻訳し、音声と連動する対訳を表示します。

変換には [podcast-dub-engine](https://github.com/takah29/podcast-dub-engine) を使用します。変換はすべて PC 上で行い、音声を外部のサービスに送信しません。

![変換した回の一覧](docs/images/done.png)

## 動作要件

- Linux
- NVIDIA GPU(VRAM 16GB を想定)。メインメモリなどの詳細は、[エンジンの動作要件](https://github.com/takah29/podcast-dub-engine#動作要件)を参照してください
- ディスクの空き容量 約 55GB(モデルと実行環境)。変換した音声の保存には、別途1時間あたり約 30MB を使用します
- [Docker Compose v2](https://docs.docker.com/compose/) と [NVIDIA Container Toolkit](https://docs.nvidia.com/datacenter/cloud-native/container-toolkit/latest/install-guide.html)

Docker を使用せず、[uv で直接実行](docs/setup.md#uv-で実行する)することもできます。

## クイックスタート

```bash
git clone https://github.com/takah29/podcast-dub-server.git
cd podcast-dub-server
cp config.example.toml config.toml
```

`config.toml` の `base_url` に、スマートフォンからアクセスできるこの PC の URL を設定します。IP アドレスは `hostname -I` で確認できます。

```toml
base_url = "http://192.168.1.10:8710"
```

モデルを取得して起動します。

```bash
docker compose build
docker compose run --rm server dub setup
docker compose up -d
```

初回の `dub setup` では、合計で約 37GB のモデルを Hugging Face から取得します。起動後、ブラウザで `base_url` の URL を開きます。

停止と再開には、次のコマンドを使用します。停止しても、番組の情報と変換した音声は保持されます。

```bash
docker compose stop     # 停止
docker compose up -d    # 再開
```

## 使用方法

1. 「番組」のページで、番組名または RSS の URL を入力して番組を登録します。番組名の検索には Apple の検索サービスを使用するため、入力した語が Apple に送信されます。
2. 変換する回の「変換」を押します。番組のページでは、タイトルと説明から回を検索でき、複数の回をまとめて追加することもできます。
3. 「変換開始」を押すと、1話ずつ順に変換します。処理時間の目安は、50分の回で 30〜40分です(RTX 5070 Ti)。「この回で止める」を押すと、処理中の回が完了した時点で停止します。
4. 変換した回は、ブラウザまたはポッドキャストアプリで聴けます。

ブラウザでは、再生の速度を 0.5〜2.0 倍の範囲で 0.1 倍ずつ変更できます。「対訳を読む」では、日本語と英語の対訳を表示します。行を選択すると、その位置から再生します。広告として省いた箇所は、薄い色で表示します。日本語版の音声は、変換した回の「⋯」のメニューからダウンロードできます。

![日本語と英語の対訳](docs/images/transcript.png)

### ポッドキャストアプリへの登録

RSS の URL を登録できるアプリで利用できます。ただし、アプリの運営会社のサーバーを経由してフィードを取得するアプリでは、ローカルの PC に接続できないため利用できません。

1. 「変換済み」のページで、全番組のフィードの URL をコピーするか、QR コードを読み取ります。番組ごとのフィードは、各番組のページで確認できます。
2. アプリで、RSS の URL から番組を追加する画面を開き、URL を貼り付けます。

詳細は、次のドキュメントを参照してください。

- [導入と運用](docs/setup.md): uv での実行、ネットワークの設定、停止と更新、データの保存先、トラブルシューティング、制限事項
- [設定の説明](docs/configuration.md): `config.toml` の項目と、エンジンの設定の指定方法

## 声の設定

既定では、エンジンに同梱された男女各4種類の声で読み上げます。声を指定したり、元の音声を参照して元の話者に近い声で読み上げたりすることもできます。設定の内容と使用の条件は、エンジンの[声の設定](https://github.com/takah29/podcast-dub-engine#声の設定)を、指定方法は[設定の説明](docs/configuration.md#エンジンの設定)を参照してください。
