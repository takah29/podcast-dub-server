# 設定の説明

サーバーの設定は `config.toml` に、変換の設定はエンジンの設定ファイル(YAML)に記載します。`base_url` 以外は、通常は既定のまま使用できます。変更した後は、サーバーを再起動してください。

## `config.toml` の項目

| 項目 | 既定 | 内容 |
|---|---|---|
| `base_url` | (必須) | スマートフォンからアクセスできる、この PC の URL |
| `port` | `8710` | 待ち受けるポート。Docker では変更しないでください([変更方法](setup.md#ネットワークの設定)) |
| `data_dir` | `~/.local/share/podcast-dub-server` | 番組の情報と音声の保存先。Docker では変更しないでください |
| `refresh_interval_min` | `60` | 新着を取得する間隔(分) |
| `audio_kbps` | `64` | 日本語音声のビットレート(kbps、32〜160)。値が大きいほど音質が向上し、ファイルサイズも増加します。次回の変換から反映されます |
| `keep_workdir` | `false` | 変換の中間ファイル(1話あたり最大約 1GB)を、変換後も保持します |
| `[engine]` `command` | 同じ環境の `dub` | エンジンのコマンド |
| `[engine]` `config` | なし | エンジンの設定ファイルのパス |

存在しない項目を記載した場合は、起動時にエラーになります。

## エンジンの設定

読み上げの声や速度、広告を省くかどうかなどは、エンジンの設定ファイルで変更します。変更する項目だけを記載してください。次の例では、広告も翻訳して読み上げます。

```yaml
stages:
  translate:
    params:
      skip_ads: false
```

このファイルを `engine.yaml` として保存し、`config.toml` でパスを指定します。

- **Docker**: `config = "/app/engine.yaml"` と記載し、`compose.yaml` の `engine.yaml` の行を有効にします。
- **uv**: ファイルのパスを記載します。

```toml
[engine]
config = "/app/engine.yaml"
```

設定は、すべての番組に適用されます。設定できる項目は、エンジンの[設定の説明](https://github.com/takah29/podcast-dub-engine/blob/main/docs/configuration.md)を参照してください。
