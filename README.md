## M5Stick-S3 のビルドツールをインストール

```bash
pip install platformio
```
## M5Stick-S3 にファームウェアを書き込む

```bash
cd m5stick
pio run -t upload
```

esp-sr依存を削除した後の初回ビルドでは、`m5stick/.pio`と`m5stick/managed_components`を削除してからクリーンビルドすること。

## アーキテクチャ

M5Stick-S3は録音を行わない。ボタン押下でエージェント選択とともに録音開始通知を、離すと録音終了通知をBLEで送るだけのコントローラ。実際の音声録音・文字起こし・agmsg送信はすべてPC側 (`pc/main.py`) が担う。

```bash
cd pc
pip install -r requirements.txt
python main.py --config config.yaml
```

## whisperバックエンド

`config.yaml`の`whisper.backend`で文字起こし方式を選べる。

- `server` (推奨): 起動時にwhisper-server.exeを1度だけ起動してモデルをロードしたまま常駐させ、以降はHTTP経由で文字起こしする。呼び出しごとのモデルロードがなく高速。`whisper.server_path`/`server_host`/`server_port`を設定すること。
- `cli`: 呼び出しごとにwhisper-cli.exeを起動する。シンプルだが毎回モデルをロードし直すため遅い。