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
- [x] 特定のキーボード及びテンキーからの入力をフックして、下流にわたさないようにし、m5stickのボタン操作の代わりにする
  - pc/keyboard_hook.py: WH_KEYBOARD_LLでテンキー等をフックし、下流アプリへは渡さず(CallNextHookExを呼ばない)、押下中/離した時にRecordingControllerのstart/stopを呼ぶ(Windows専用)
  - pc/recording_controller.py: BLE(ble_receiver.py)とキーボードフックで共有する録音状態機械として新規分離
  - config.yaml/config.example.yamlに`keyboard_hook.enabled`/`key_map`を追加(既定は無効)
  - `keyboard_hook.device_match`で特定の物理キーボード/テンキーのみを対象にする機能を追加したが、
    実機検証でRaw Input(WM_INPUT)が特定のUSBキーボードからは一度も届かず(WH_KEYBOARD_LL側は検知できるのに)、
    タイムアウト→再注入(SendInput)がsent=0で失敗する不具合が発覚。原因未特定のため
    **device_matchは非推奨・config.yamlでは空([])運用に戻した**(コードとCLIは残置、将来の再調査用)
    - `python pc/keyboard_hook.py --list-devices`/`--watch`/`--select-device`は動作確認済み(人が読める名称付き一覧、打鍵しながらの判別、config.yamlへの自動書き込み)
    - サーキットブレーカー(2秒間に20回再注入で自動的にdevice_matchを無効化)を保険として追加済み
  - Windowsの asyncio ProactorEventLoop がCtrl+Cを取りこぼす問題への対策として、main.pyに短間隔で起床するダミーループを追加(--no-tuiでのCtrl+C動作を確認済み)
  - **根本原因を特定**: `diagnose_swallow.py`での実機検証により、WH_KEYBOARD_LLでキーを握りつぶす(swallowする)と、
    そのキーストロークに対するRaw Input(WM_INPUT)自体がOSレベルで生成されなくなることが判明。
    「握りつぶす前にRaw Inputでデバイスを確認する」という設計は原理的に実現不可能(自己矛盾)と確定。
    → device_matchによるキーボードフックのデバイス判別方式は諦め、ゲームパッド方式に切り替え(下記)
- [x] M5Stickをゲームパッドとして認識させ、PC側はゲームパッド入力を受け付けるようにする
  (キーボードフックのdevice_match問題を根本回避するため。ゲームパッドは通常のキー入力と
  OS上で完全に独立しているのでRaw Input/LLフックの問題が起きない)
  - m5stick/src/main.cpp: 独自BLE GATTサービス(0x00/0x01/0x02 notify)を廃止し、NimBLEHIDDeviceで
    BLE HID over GATTの2ボタンゲームパッドとして実装(BtnA=bit0, BtnB=bit1の1バイトinput report)。
    ボンディング(Just Works)を有効化。ビルド確認済み(pio run成功)。実機書き込み・ペアリング・動作確認済み
  - Windowsのjoy.cplでは0軸2ボタンデバイスとして正しく認識・動作したが、**pygame(SDL2)は
    DirectInput/RAWINPUT/WGI/HIDAPIどのバックエンドでもこのデバイスを検出できなかった**
    (diagnose_gamepad.pyで全パターン検証、すべてCOUNT=0)。原因はSDL2側の制約と判断し、
    pygameは不採用に変更
  - 代わりにRaw Input APIで直接HIDレポートを読む方式に変更(diagnose_gamepad_rawinput.pyで
    実機検証: data=`[reportId=0x01, buttonBitmask]`、bit0=BtnA/bit1=BtnBを確認)。
    pc/gamepad_receiver.pyをpygameからRaw Input(RegisterRawInputDevices, usage page=1/
    usage=4,5)ベースに書き換え。キーボードと違い他アプリの入力を握りつぶすものではないため、
    WH_KEYBOARD_LLのような複雑な相関は不要でシンプルに実現できた
  - pc/main.py: BleReceiverをGamepadReceiverに置き換え、bleak/BLE関連のCOM初期化コードを削除
  - pc/ble_receiver.pyを削除、pc/requirements.txtからbleakとpygameの両方を削除
    (Raw Input方式はctypes標準ライブラリのみで完結)
  - config.yaml/config.example.yamlに`gamepad.button_map`を追加、`ble_device_name`を削除、
    `keyboard_hook.enabled`をfalseに変更
  - 注意: BLE HIDデバイスは(bleakの自動スキャン接続と違い)WindowsのBluetooth設定で
    事前に明示的なペアリングが必要(通常のゲームコントローラーと同じ)
- [x] TUIモードの時をログ表示と会話表示を切り替えるようにしてほしい
  - pc/tui.py: Ctrl+Tでログ⇔会話表示(agmsg送受信本文のみ「→宛先: 本文」「←送信元: 本文」)を切替
  - pc/main.py: send_to_agent/poll_inbox_loopにon_sent/on_receivedコールバックを追加し、
    TUI利用時のみ会話表示へ転記
  - 手動送信の宛先選択キー(Alt+1/2, F1/F2, Ctrl+文字, Ctrl+数字, Ctrl+Enter)は実機で
    ことごとく環境依存の不具合が出たため、TabでagentMap切替+Enterで送信
    (TextArea標準のaccept_handlerを使用)する方式に変更
  - pc/agmsg_client.py: team.shを呼ぶlist_team_agents()を追加し、pc/main.pyの起動時に
    agent_mapの宛先がteamに実在するか検証してwarningを出すvalidate_agent_map()を追加
- [x] 起動オプションとTUIでVOICEVOX読み上げのON/OFFを切り替えられるようにしてほしい
  - pc/main.py: `--no-voice`起動オプション(config.voicevox.enabledがtrueでもミュートして起動)を追加。
    VoiceStateクラスで状態を共有し、tts_worker()はミュート中に溜まった分を再生せず捨てる
  - pc/tui.py: Ctrl+Bで読み上げON/OFFを切替(Ctrl+VはWindowsコンソールの「Enable Ctrl key
    shortcuts」設定で貼り付けとして横取りされるため使わない)。入力欄タイトルに現在の状態を表示