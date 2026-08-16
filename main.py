"""ゲームパッドやキーボードで録音した音声をwhisperで文字起こしし、agmsg経由で
指定エージェント（claude/cody）へ送信するメインスクリプト。

使い方:
    python main.py --config config.yaml               # コンソールログのみ(既定)
    python main.py --config config.yaml --tui          # TUIを使う
    python main.py --config config.yaml --no-voice     # 読み上げをミュートして起動
"""

import argparse
import asyncio
import contextlib
import logging
import os
import sys
from pathlib import Path
from typing import Protocol

from agmsg_talk import agmsg_client, transcribe
from agmsg_talk.audio.recording_controller import RecordingController
from agmsg_talk.config_loader import load_config
from agmsg_talk.input.gamepad_receiver import GamepadReceiver
from agmsg_talk.tui import Tui, TuiLogHandler

logger = logging.getLogger(__name__)

DEFAULT_FROM_AGENT = "agmsg-talk"


def make_transcribe_fn(whisper_cfg: dict):
    """config['whisper']からPCM->テキスト変換の関数を返す。"""
    api_style = whisper_cfg.get("api_style", "openai")
    url = whisper_cfg.get("url") or None
    model = whisper_cfg.get("model", "whisper-1")
    language = whisper_cfg.get("language", "ja")
    debug_wav_dir = whisper_cfg.get("debug_wav_dir") or None
    apikey = whisper_cfg.get("apikey") or None
    hallucination_phrases = whisper_cfg.get("hallucination_phrases") or None

    def transcribe_fn(pcm_bytes: bytes) -> str | None:
        return transcribe.transcribe(
            pcm_bytes, api_style, url, model, language, debug_wav_dir, apikey, hallucination_phrases
        )

    return transcribe_fn


class VoiceState:
    """読み上げのON/OFF状態。main_async/tts_worker/Tuiで単一のasyncioイベント
    ループ内で共有するだけなので、ロック等は不要。
    """

    def __init__(self, enabled: bool) -> None:
        self.enabled = enabled


class TtsEngine(Protocol):
    """TTSエンジンに共通の最小インターフェース(speak以外は使わない)。

    from_agentは受信メッセージの送信元エージェント名(手動送信等で不明な場合はNone)。
    エージェント別に声を変える/読み上げを止めるかどうかはエンジン実装側の
    責務とする(config.yamlの各エンジンのトップレベルセクションで設定する)。
    """

    def speak(self, text: str, from_agent: "str | None" = None) -> None: ...


def make_tts_engine(config: dict) -> TtsEngine | None:
    """config['tts']['engine']に応じてTTSエンジンを生成する(モデルロードを含む重い処理)。

    未設定/空文字なら読み上げ機能自体を使わないためNoneを返す。起動オプションや
    TUIでの読み上げON/OFF切替後にモデル再ロードなしで即座に再開できるよう、
    engineが設定されている限り--no-voice指定時もエンジン自体は初期化する
    (ミュートはVoiceState側で行う)。
    """
    engine = config.get("tts", {}).get("engine") or ""
    if not engine:
        return None

    if engine == "voicevox":
        from agmsg_talk.tts.voicevox_tts import VoicevoxTts

        voicevox_cfg = config.get("voicevox", {})
        return VoicevoxTts(
            voicevox_cfg["core_dir"],
            voicevox_cfg.get("style_id", 3),
            voicevox_cfg.get("vvm_file", "0.vvm"),
            voicevox_cfg.get("agents"),
        )

    if engine == "openai":
        from agmsg_talk.tts.openai_tts import OpenAiTts

        openai_tts_cfg = config.get("openai_tts", {})
        return OpenAiTts(
            openai_tts_cfg.get("model", "tts-1"),
            openai_tts_cfg.get("voice", "alloy"),
            openai_tts_cfg.get("apikey"),
            openai_tts_cfg.get("url") or None,
            openai_tts_cfg.get("agents"),
        )

    raise ValueError(f"Unknown tts.engine: {engine!r}")


async def tts_worker(
    queue: "asyncio.Queue[tuple[str | None, str]]", tts: "TtsEngine", voice_state: VoiceState
) -> None:
    """読み上げキューを直列に処理する(同時再生を避けるため1件ずつ処理)。

    voice_state.enabledがFalseの間は、キューに積まれたテキストを読み上げずに
    捨てる(ミュート解除後に溜まった分がまとめて再生されるのを防ぐ)。
    """
    while True:
        from_agent, text = await queue.get()
        if not voice_state.enabled:
            continue
        try:
            await asyncio.to_thread(tts.speak, text, from_agent)
        except Exception:
            logger.exception("TTS speech failed")


async def send_to_agent(
    agmsg_cfg: dict, to_agent: str, text: str, on_sent=None
) -> bool:
    """文字起こし/手動入力テキストを、to_agent(agmsg.agentsのキー)へ送信する。

    接頭辞(message_prefix)はagmsg.agents[to_agent].message_prefixが設定されて
    いればそれを優先し、無ければagmsg.message_prefix(既定)を使う。前者に
    falseを明示すると、既定が設定済みでもto_agent宛には接頭辞を付けない。

    on_sent が指定されていれば、送信成功時に on_sent(to_agent, body) を呼ぶ
    (TUIの会話表示への転記用)。
    """
    send_script = os.path.expanduser(agmsg_cfg.get("send_script", "")).replace("\\", "/")
    team = agmsg_cfg.get("team", "")
    from_agent = agmsg_cfg.get("from_agent") or DEFAULT_FROM_AGENT
    agent_cfg = agmsg_cfg.get("agents", {}).get(to_agent) or {}
    prefix = agent_cfg.get("message_prefix", agmsg_cfg.get("message_prefix", ""))

    if not team:
        logger.warning("agmsg team not configured, skipping send")
        return False

    body = f"{prefix}{text}" if prefix else text
    ok = await asyncio.to_thread(agmsg_client.send, send_script, team, from_agent, to_agent, body)
    if ok:
        logger.info("Sent to agmsg agent %r", to_agent)
        if on_sent is not None:
            on_sent(to_agent, body)
    return ok


async def process_messages(
    queue: "asyncio.Queue[tuple[str, bytes]]", agmsg_cfg: dict, transcribe_fn, on_sent=None
) -> None:
    while True:
        to_agent, pcm_bytes = await queue.get()
        logger.info("Received %d bytes of PCM (to_agent=%s)", len(pcm_bytes), to_agent)

        try:
            text = await asyncio.to_thread(transcribe_fn, pcm_bytes)
        except Exception:
            logger.exception("Transcription failed")
            continue

        if not text:
            logger.info("Empty transcript, skipping")
            continue

        logger.info("Transcript: %s", text)
        await send_to_agent(agmsg_cfg, to_agent, text, on_sent=on_sent)


async def _signal_responsiveness_loop() -> None:
    """WindowsのProactorEventLoopは他に起床要因(タイマー等)が無いとIOCP待機に
    長時間張り付き、Ctrl+C(SIGINT)の検知が遅れる/効かなくなることがあるため、
    短い間隔でループを起こして確実にCtrl+Cを拾えるようにするだけのタスク。
    """
    while True:
        await asyncio.sleep(0.2)


async def register_agent(agmsg_cfg: dict) -> None:
    """起動時にfrom_agentをagmsgチームの正式メンバーとして登録する(冪等)。

    このアプリは自前で送受信UI(TUI)を持つため、type=agmsg-appとして登録する
    (spawnやmonitor配信の対象外という位置付け)。呼び出し元でteamが
    設定済みであることを確認してから呼ぶこと。
    """
    send_script = agmsg_cfg.get("send_script", "")
    team = agmsg_cfg["team"]
    from_agent = agmsg_cfg.get("from_agent") or DEFAULT_FROM_AGENT
    # main.pyはリポジトリ直下にあるため、その親ディレクトリがプロジェクトルート。
    project_path = str(Path(__file__).resolve().parent).replace("\\", "/")

    ok = await asyncio.to_thread(agmsg_client.register, send_script, team, from_agent, "agmsg-app", project_path)
    if not ok:
        logger.warning("agmsg agent registration failed (team=%s, agent=%s)", team, from_agent)


async def validate_agents(agmsg_cfg: dict) -> None:
    """agmsg.agentsに書かれた送信先名がteamに実在するかを起動時に照合し、
    存在しないものはタイポ等の疑いとしてwarningを出す(致命的にはしない)。
    """
    send_script = agmsg_cfg.get("send_script", "")
    team = agmsg_cfg["team"]
    agents_cfg = agmsg_cfg.get("agents", {})

    known_agents = await asyncio.to_thread(agmsg_client.list_team_agents, send_script, team)
    if not known_agents:
        return

    for agent_name in agents_cfg:
        if agent_name not in known_agents:
            logger.warning(
                "agmsg.agents[%r] is not registered in agmsg team %r (known: %s)",
                agent_name, team, ", ".join(known_agents),
            )


async def poll_inbox_loop(
    agmsg_cfg: dict, speak_queue: "asyncio.Queue[tuple[str, str]] | None" = None, on_received=None
) -> None:
    """agmsgの受信メッセージを定期ポーリングし、ログ(TUI)へ表示する。

    speak_queueが指定されていれば、(送信元, 受信本文)を読み上げキューへ積む
    (送信元によってtts側が声を変える/読み上げをスキップできるようにするため)。
    on_receivedが指定されていれば、on_received(from_name, body)を呼ぶ
    (TUIの会話表示への転記用)。
    呼び出し元でteamが設定済みであることを確認してから起動すること。
    """
    send_script = agmsg_cfg.get("send_script", "")
    team = agmsg_cfg["team"]
    from_agent = agmsg_cfg.get("from_agent") or DEFAULT_FROM_AGENT
    interval = agmsg_cfg.get("poll_interval", 3)

    while True:
        try:
            messages = await asyncio.to_thread(agmsg_client.poll_inbox, send_script, team, from_agent)
        except Exception:
            logger.exception("agmsg inbox polling failed")
            messages = []

        for _ts, from_name, body in messages:
            logger.info("[受信 %s] %s", from_name, body)
            if on_received is not None:
                on_received(from_name, body)
            if speak_queue is not None:
                speak_queue.put_nowait((from_name, body))

        await asyncio.sleep(interval)


async def main_async(config_path: str, use_tui: bool = True, voice_enabled: bool = True) -> None:
    config = load_config(config_path)
    whisper_cfg = config["whisper"]
    agmsg_cfg = config["agmsg"]
    agents_cfg = agmsg_cfg.get("agents", {})
    button_map = {cfg["gamepad"]: name for name, cfg in agents_cfg.items() if "gamepad" in cfg}
    queue: "asyncio.Queue[tuple[str, bytes]]" = asyncio.Queue()
    controller = RecordingController(queue)
    receiver = GamepadReceiver(button_map, controller, asyncio.get_running_loop())

    keyboard_hook_cfg = config.get("keyboard_hook", {})
    keyboard_hook = None
    if keyboard_hook_cfg.get("enabled") and sys.platform == "win32":
        from agmsg_talk.input.keyboard_hook import KeyboardHook

        keyboard_hook = KeyboardHook(
            keyboard_hook_cfg.get("key_map", {}),
            controller,
            asyncio.get_running_loop(),
            device_match=keyboard_hook_cfg.get("device_match"),
        )
        keyboard_hook.start()
    elif keyboard_hook_cfg.get("enabled"):
        logger.warning("keyboard_hook is only supported on Windows, ignoring")

    transcribe_fn = make_transcribe_fn(whisper_cfg)

    tts: TtsEngine | None = await asyncio.to_thread(make_tts_engine, config)
    speak_queue: "asyncio.Queue[tuple[str, str]] | None" = asyncio.Queue() if tts is not None else None
    voice_state = VoiceState(enabled=voice_enabled)

    tui: Tui | None = None
    if use_tui:
        tui = Tui(
            list(agents_cfg.keys()),
            send_fn=lambda to_agent, text: send_to_agent(agmsg_cfg, to_agent, text),
            voice_state=voice_state,
            voice_available=tts is not None,
        )
        root_logger = logging.getLogger()
        for handler in list(root_logger.handlers):
            root_logger.removeHandler(handler)
        tui_handler = TuiLogHandler(tui)
        tui_handler.setFormatter(logging.Formatter("%(asctime)s [%(levelname)s] %(message)s", datefmt="%H:%M:%S"))
        root_logger.addHandler(tui_handler)
        tui.set_status("ゲームパッド待受中")

    if agmsg_cfg.get("team"):
        await register_agent(agmsg_cfg)
        await validate_agents(agmsg_cfg)

    receiver.start()

    on_sent = (lambda agent, text: tui.append_conversation(f"→ {agent}: {text}")) if tui is not None else None
    on_received = (lambda frm, body: tui.append_conversation(f"← {frm}: {body}")) if tui is not None else None

    tasks = [
        asyncio.create_task(_signal_responsiveness_loop()),
        asyncio.create_task(process_messages(queue, agmsg_cfg, transcribe_fn, on_sent=on_sent)),
    ]
    if agmsg_cfg.get("team"):
        tasks.append(asyncio.create_task(poll_inbox_loop(agmsg_cfg, speak_queue, on_received=on_received)))
    if tts is not None:
        tasks.append(asyncio.create_task(tts_worker(speak_queue, tts, voice_state)))
    if tui is not None:
        tasks.append(asyncio.create_task(tui.run()))

    try:
        done, pending = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
        for task in pending:
            task.cancel()
        for task in pending:
            with contextlib.suppress(asyncio.CancelledError):
                await task
        for task in done:
            exc = task.exception()
            if exc is not None:
                raise exc
    finally:
        receiver.stop()
        if keyboard_hook is not None:
            keyboard_hook.stop()


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--config", default=str(Path(__file__).parent / "config.yaml"))
    parser.add_argument(
        "--tui", action="store_true", help="TUIを使う(既定はコンソールログのみで動作)"
    )
    parser.add_argument(
        "--no-voice",
        action="store_true",
        help="起動時に読み上げをミュートする(TUI利用時はCtrl+Bでいつでも切替可能)",
    )
    args = parser.parse_args()

    if args.tui:
        logging.basicConfig(level=logging.INFO)
    else:
        logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")

    try:
        asyncio.run(main_async(args.config, use_tui=args.tui, voice_enabled=not args.no_voice))
    except KeyboardInterrupt:
        logging.getLogger(__name__).info("Ctrl-Cを受信したため終了します")


if __name__ == "__main__":
    main()
