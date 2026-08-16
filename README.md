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

Git Bashで以下を実行する(Python仮想環境の構築、`config.yaml`の生成までを自動で行う):

```bash
curl -fsSL https://raw.githubusercontent.com/sakamoto66/agmsg-talk/main/install.sh | bash
```

完了後:

1. `~/agmsg-talk/config.yaml`を開き、`agmsg.team`/`agmsg.agents`を自分のagmsgチーム・エージェント名に書き換える
2. 文字起こし先を`whisper`セクションに設定する([whisper設定](#whisper設定)を参照。既定はOpenAI公式APIで、`~/agmsg-talk/.env`に`OPENAI_API_KEY`の設定が必要)
3. `cd ~/agmsg-talk && ./run.sh` で起動する

既定の入力方式はキーボードフック(テンキーのnumpad1/numpad2キーを押している間録音)。専用ハードウェア無しでこれだけで使い始められる。HIDゲームパッドを使いたい場合は[オプション](#オプション-ゲームパッドを使う場合)を参照。

既定はコンソールログ出力のみで動作する。フルスクリーンTUIを使いたい場合は`./run.sh --tui`で起動する([TUI](#tui)を参照)。

再実行すると`git pull`でアップデートされる(`config.yaml`は上書きされない)。

## 手動セットアップ(開発者向け)

```bash
pip install -r requirements.txt
python main.py --config config.yaml
```

`config.yaml`は`config.example.yaml`をコピーして作成する。文字起こし先(OpenAI公式API/OpenAI互換API/whisper.cpp server)は各自用意し、`whisper`セクションに設定すること。

## 環境変数(.env)によるAPIキー等の設定

`config.yaml`内の任意の文字列値は`${VAR_NAME}`または`${VAR_NAME:-default}`の形式で環境変数を参照できる(未設定かつdefaultも無い場合は起動時にエラーになる)。`.env.example`をコピーして`.env`を作成すると、プロジェクトルート直下の`.env`が自動で読み込まれる(既存の環境変数は上書きしない)。APIキーなどの秘匿情報を`config.yaml`に直書きしたくない場合に使う。

```bash
cp .env.example .env
# .envを開いてOPENAI_API_KEY=sk-...を設定する
```

```yaml
whisper:
  apikey: "${OPENAI_API_KEY}"
```

## whisper設定

本ツールはwhisper文字起こしサーバ自体の起動/停止は行わず、既に起動済みのAPI/サーバにPCM音声を送るクライアントとして動作する。`whisper.api_style`で接続方式を選べる:

- `"openai"` (既定): OpenAI公式API、またはOpenAI互換APIを`openai`ライブラリ経由で叩く。
- `"whispercpp"`: 別途起動したwhisper.cpp server(examples/server)のネイティブHTTPエンドポイント(`/inference`)を直に叩く。ローカルで無料で動かしたい場合は[whisper/README.md](whisper/README.md)を参照(独立した起動用スクリプトを用意している)。

設定項目:

- `whisper.api_style`: `"openai"`または`"whispercpp"`(既定`"openai"`)。
- `whisper.url`: `api_style="openai"`の場合はOpenAI互換APIのbase_url(`/v1`まで含める。例: `http://127.0.0.1:8090/v1`)。省略/空文字なら公式OpenAI API(`https://api.openai.com/v1`)に接続する。`api_style="whispercpp"`の場合はwhisper.cpp serverのベースURL(必須。例: `http://127.0.0.1:8090`)。
- `whisper.model`: `api_style="openai"`の場合のみ使用するモデル名(既定`"whisper-1"`)。
- `whisper.apikey`: 認証が必要な場合のAPIキー。不要なら空文字(`api_style="whispercpp"`は通常未使用)。
- `whisper.language`: 文字起こし対象の言語コード(既定`"ja"`)。
- `whisper.debug_wav_dir`: 送信した音声をデバッグ用に保存するディレクトリ。空文字なら保存しない。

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
- `Tab`: 送信先(`agmsg.agents`)を切り替える。入力欄タイトルに現在の送信先が表示される
- `Ctrl+T`: ログ表示⇔会話表示を切り替える
- `Ctrl+B`: 読み上げのON/OFFを切り替える(`tts.engine`が未設定の場合は無効)
- `Ctrl-C` / `Ctrl-Q`: 終了

## agmsgエージェントとしての受信

`agmsg.team`/`agmsg.from_agent`が設定されていれば、`main.py`起動中は自分自身
(`from_agent`)宛のagmsgメッセージを`agmsg.poll_interval`秒間隔でポーリングし、
届いたメッセージをログ欄に`[受信 <送信元>] <本文>`の形式で表示する。他のagmsg
エージェント(claude/codyなど)から話しかけられた内容をTUI上で確認できる。

## オプション: ゲームパッドを使う場合

USB/BLE接続のHIDゲームパッドのボタンで録音のstart/stopを行える。BLE接続の場合は事前に
Windowsの「Bluetoothデバイスの追加」でペアリングしておくこと(通常のゲームコントローラーと
同じ扱い)。`config.yaml`の`agmsg.agents.<エージェント名>.gamepad`にボタンのビット位置
(0始まり)を設定する(未設定のエージェントはこの機能を使わない)。キーボードフックと同時に
有効にしておいても競合しない。

## オプション: 読み上げ(TTS)

`config.yaml`の`tts.engine`に使いたいエンジン名を設定すると、agmsgで受信したメッセージを
読み上げる(TUI利用時は`Ctrl+B`でON/OFF切替可)。install.shはこの機能を自動セットアップしない。
空文字/省略なら読み上げ機能自体を使わない。

新しいエンジンを追加する場合は、`agmsg_talk/tts/<engine>_tts.py`に`speak(text: str) -> None`を持つ
クラスを実装し、`main.py`の`make_tts_engine`に分岐を追加し、そのエンジン専用の設定を独立した
トップレベルセクション(`voicevox:`と同様)として`config.yaml`に追加する。

### VOICEVOX

`tts.engine`を`"voicevox"`にすると、VOICEVOX COREで読み上げる。

1. [VOICEVOX CORE公式ガイド](https://github.com/VOICEVOX/voicevox_core/blob/main/docs/guide/user/usage.md)
   に従い`download.exe`を取得し、`voicevox_core`一式をダウンロードする(CUDA版を使う場合は
   `./download --devices cuda`)
2. `config.yaml`の`voicevox.core_dir`にダウンロード先を、`style_id`/`vvm_file`に使いたい話者を設定する
   (`voicevox.agents.<エージェント名>`で送信元エージェント別に話者を上書きしたり、`false`で
   そのエージェントからの受信メッセージだけ読み上げを止めることもできる)
3. CUDA版でcuDNNが`zlibwapi.dll`を要求してクラッシュする場合は、`voicevox_core/additional_libraries/`に
   `zlibwapi.dll`を追加で配置する
