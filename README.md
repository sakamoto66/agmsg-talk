# agmsg-talk

ゲームパッドやキーボードへの音声入力をwhisperで文字起こしし、[agmsg](https://github.com/fujibee/agmsg)経由でAIエージェント(Claude/Cody等)へ送信するWindows専用ツール。

> **前提**: このツールはagmsgでのマルチエージェント運用が既にある人向けのアクセサリです。
> agmsg未導入の場合は先にagmsgをセットアップしてください。

## クイックスタート

前提:

- Windows 10/11
- [Git for Windows](https://gitforwindows.org/)(Git Bashとcurlが同梱される)
- [Python](https://www.python.org/downloads/windows/) 3.10以降(インストール時に「Add python.exe to PATH」にチェック)
- agmsgセットアップ済み

Git Bashで以下を実行する(Python仮想環境の構築、whisper.cpp(CPU版)と文字起こしモデルのダウンロード、`config.yaml`の生成までを自動で行う):

```bash
curl -fsSL https://raw.githubusercontent.com/sakamoto66/agmsg-talk/main/install.sh | bash
```

完了後:

1. `~/agmsg-talk/config.yaml`を開き、`agmsg.team`/`agmsg.agent_map`を自分のagmsgチーム・エージェント名に書き換える
2. `cd ~/agmsg-talk && ./run.sh` で起動する

既定の入力方式はキーボードフック(テンキーのnumpad1/numpad2キーを押している間録音)。専用ハードウェア無しでこれだけで使い始められる。HIDゲームパッドを使いたい場合は[オプション](#オプション-ゲームパッドを使う場合)を参照。

既定はコンソールログ出力のみで動作する。フルスクリーンTUIを使いたい場合は`./run.sh --tui`で起動する([TUI](#tui)を参照)。

再実行すると`git pull`でアップデートされる(`config.yaml`は上書きされない)。

## 手動セットアップ(開発者向け)

```bash
pip install -r requirements.txt
python main.py --config config.yaml
```

`config.yaml`は`config.example.yaml`をコピーして作成する。whisper.cppバイナリ・モデルは各自用意し、`whisper.cli_path`/`server_path`/`model_path`に設定すること。

## whisperバックエンド

`config.yaml`の`whisper.backend`で文字起こし方式を選べる。

- `server` (推奨): 起動時にwhisper-server.exeを1度だけ起動してモデルをロードしたまま常駐させ、以降はHTTP経由で文字起こしする。呼び出しごとのモデルロードがなく高速。`whisper.server_path`/`server_host`/`server_port`を設定すること。
- `cli`: 呼び出しごとにwhisper-cli.exeを起動する。シンプルだが毎回モデルをロードし直すため遅い。

## TUI

`main.py`は既定ではコンソールログ出力のみで動作する。prompt_toolkitベースの
フルスクリーンTUIを使うには`--tui`を付けて起動する。

```bash
python main.py --config config.yaml --tui
```

- 上部: ステータス欄(起動中/ゲームパッド待受中 など現在の状態を表示)
- 中央: ログ欄/会話欄(`Ctrl+T`で切替。会話欄はagmsgの送受信本文のみを
  「→ 宛先: 本文」「← 送信元: 本文」の形で表示する)
- 下部: 入力欄(キーボードから直接テキストを打ち込める)

キー操作:

- 入力欄にテキストを入力して`Enter`: 現在選択中の送信先へagmsg送信する
- `Tab`: 送信先(`agmsg.agent_map`)を切り替える。入力欄タイトルに現在の送信先が表示される
- `Ctrl+T`: ログ表示⇔会話表示を切り替える
- `Ctrl+B`: VOICEVOX読み上げのON/OFFを切り替える(`voicevox.enabled`がfalseの場合は無効)
- `Ctrl-C` / `Ctrl-Q`: 終了

## agmsgエージェントとしての受信

`agmsg.team`/`agmsg.from_agent`が設定されていれば、`main.py`起動中は自分自身
(`from_agent`)宛のagmsgメッセージを`agmsg.poll_interval`秒間隔でポーリングし、
届いたメッセージをログ欄に`[受信 <送信元>] <本文>`の形式で表示する。他のagmsg
エージェント(claude/codyなど)から話しかけられた内容をTUI上で確認できる。

## オプション: ゲームパッドを使う場合

USB/BLE接続のHIDゲームパッドのボタンで録音のstart/stopを行える。BLE接続の場合は事前に
Windowsの「Bluetoothデバイスの追加」でペアリングしておくこと(通常のゲームコントローラーと
同じ扱い)。`config.yaml`の`gamepad.button_map`でボタンのビット位置(0始まり)と送信先
エージェントを対応付ける(既定は空でこの機能自体を使わない)。キーボードフックと同時に
有効にしておいても競合しない。

## オプション: VOICEVOXでの読み上げ

`config.yaml`の`voicevox.enabled`をtrueにすると、agmsgで受信したメッセージをVOICEVOX COREで
読み上げる(TUI利用時は`Ctrl+B`でON/OFF切替可)。install.shはこの機能を自動セットアップしない。

1. [VOICEVOX CORE公式ガイド](https://github.com/VOICEVOX/voicevox_core/blob/main/docs/guide/user/usage.md)
   に従い`download.exe`を取得し、`voicevox_core`一式をダウンロードする(CUDA版を使う場合は
   `./download --devices cuda`)
2. `config.yaml`の`voicevox.core_dir`にダウンロード先を、`style_id`/`vvm_file`に使いたい話者を設定する
3. CUDA版でcuDNNが`zlibwapi.dll`を要求してクラッシュする場合は、`voicevox_core/additional_libraries/`に
   `zlibwapi.dll`を追加で配置する
