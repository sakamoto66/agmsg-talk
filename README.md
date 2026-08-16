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

## TUI

`main.py`はデフォルトでprompt_toolkitベースのフルスクリーンTUIを起動する。

- 上部: BLE接続状況などのステータス欄
- 中央: ログ欄（BLE接続状況・文字起こし結果・agmsg送信結果を時系列表示）
- 下部: 入力欄（キーボードから直接テキストを打ち込める）

キー操作:

- `Alt+1` (推奨) / `F1`: 入力欄の内容を`agmsg.agent_map`の`1`番エージェント（M5Stick BtnA相当）へ送信
- `Alt+2` (推奨) / `F2`: 入力欄の内容を`agmsg.agent_map`の`2`番エージェント（M5Stick BtnB相当）へ送信
- `Ctrl-C` / `Ctrl-Q`: 終了

VSCodeの統合ターミナルではF1(コマンドパレット起動)などのキーがターミナルに届く前に
VSCode側へ横取りされることがある。その場合は`Alt+1`/`Alt+2`を使うこと（cmd.exeや
Windows Terminalなど、他のホストで直接実行している場合はF1/F2でも問題なく動く）。

TUIを使わずコンソールログのみで動かしたい場合（デバッグ時など）は`--no-tui`を付ける。

```bash
python main.py --config config.yaml --no-tui
```

## agmsgエージェントとしての受信

`agmsg.team`/`agmsg.from_agent`が設定されていれば、`main.py`起動中は自分自身
（`from_agent`）宛のagmsgメッセージを`agmsg.poll_interval`秒間隔でポーリングし、
届いたメッセージをログ欄に`[受信 <送信元>] <本文>`の形式で表示する。他のagmsg
エージェント（claude/codyなど）から話しかけられた内容をTUI上で確認できる。