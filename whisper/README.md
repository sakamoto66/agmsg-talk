# whisper.cppローカルサーバ

agmsg-talk本体とは独立した、whisper.cppベースのローカル文字起こしサーバ起動用スクリプト。
OpenAI APIの利用料やネットワーク接続なしで文字起こししたい場合に使う。

agmsg-talk本体は`run_server.py`の起動/停止を一切管理しない。ここで起動したサーバを
agmsg-talk側の`config.yaml`から独立したHTTPサーバとして参照するだけ。

## セットアップ

1. [whisper.cpp Releases](https://github.com/ggml-org/whisper.cpp/releases)から
   Windows x64版(`whisper-bin-x64.zip`)をダウンロードし、任意の場所に展開する
   (`whisper-server.exe`が含まれていること)。
2. [ggml形式モデル](https://huggingface.co/ggerganov/whisper.cpp/tree/main)
   (例: `ggml-small.bin`)をダウンロードする。
3. `config.example.yaml`を`config.yaml`にコピーし、`server_path`/`model_path`を
   実際のパスに書き換える。

## 起動

```bash
python whisper/run_server.py --config whisper/config.yaml
```

モデルロード完了(HTTP応答可能)まで待ってから起動完了ログを出す。`Ctrl+C`で終了する。

## agmsg-talk側の設定

起動したサーバのURLをagmsg-talk本体の`config.yaml`(リポジトリ直下)に設定する:

```yaml
whisper:
  api_style: "whispercpp"
  url: "http://127.0.0.1:8090"   # whisper/config.yamlのhost/portに合わせる
```

## 別マシン/別プロセスで起動したwhisper.cpp serverを使う場合

このディレクトリのスクリプトを使わず、`whisper-server.exe`を直接起動しても構わない。
`/inference`エンドポイントを持つwhisper.cpp server互換であれば、agmsg-talk側は
`api_style: "whispercpp"`と`url`(ベースURL)を設定するだけで接続できる。
