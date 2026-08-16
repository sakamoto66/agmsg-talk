## TODO

- [x] whisper-cliが毎回モデルをロードしているなら、サーバー形式にして、文字起こしを早くする
- [ ] クラウドのwhisperに対応する
- [x] TUIに対応する。録画中、無音状態になったら、途中のまでのもので文字起こしする。キーボード入力を受け付ける。
  - 可能であれば、F1やF2キーでエージェントへ送信する
- [x] この音声入力アプリ自体もagmsgのエージェントとして動く、メッセージをうけとったら、TUIに表示する
- [x] 送信するデータの頭に固定文章を入れられるようにする。「(これは音声入力したものです。必ずagmsgで返信してください)」
- [x] VOICEVOXを使って、受信したメッセージを読み上げるようにして
  - voicevox/download.exe ダウンロード済み
  - https://github.com/VOICEVOX/voicevox_core/blob/main/docs/guide/user/usage.md
  - CUDA版を使う(./download --exclude c-api --devices cuda 実行済み)
  - pip install voicevox_core-0.17.0-cp310-abi3-win_amd64.whl (GitHub Releasesから直接、pc/requirements.txtにコメントでURL記載)
  - CUDA実行時、cuDNNがzlibwapi.dllを要求しクラッシュしたため、voicevox/voicevox_core/additional_libraries/にzlibwapi.dllを追加して解決(gitignore対象なので再セットアップ時は再取得が必要)

