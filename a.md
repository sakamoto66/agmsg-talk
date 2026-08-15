## ユーザーストーリー

m5stick-S3に話しかけた内容をagmsg(https://github.com/fujibee/agmsg)の特定のエージェントへ送信する。

## 理由

キーボードから手を離した状態から複数のAIエージェントと会話したい

## 受け入れ条件

- m5stickのボタンを押している間の内容だけ送信する。
- m5stickのAボタンの送信先のエージェントが`claude`になること
- m5stickのBボタンの送信先のエージェントが`cody`になること

## 要件

- PCとm5stick-S3をBluetoothでつなぐ
- PC側はpythonを使う
- PCとm5stick-S3からBluetooth経由で、wavデータを送信先のエージェントをPCに送信する
- PC上でwhisper-cliを使って文字起こしする。
- whisperのモデルは、`C:/Users/sakam/models/ggml-small.bin`を使う。
- 音声は日本語前提
- PC上でagmsgを使って、特定のエージェントへ送信する
