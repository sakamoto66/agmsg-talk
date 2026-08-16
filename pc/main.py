"""M5Stick-S3から受信した音声をwhisperで文字起こしし、agmsg経由で
指定エージェント（claude/cody）へ送信するメインスクリプト。

使い方:
    python main.py --config config.yaml
    python main.py --config config.yaml --no-tui  # TUIを使わずコンソールログのみ
"""

import argparse
import asyncio
import contextlib
import logging
import os
import sys
from pathlib import Path

if sys.platform == "win32":
    # sounddevice(PortAudio)を後からimportするとCOMをSTAで初期化してしまい、
    # bleakのWinRTバックエンドが要求するMTAと衝突して接続処理がハングする。
    # 他のライブラリがCOMに触れる前に、この時点でMTAとして初期化しておく。
    import ctypes

    ctypes.windll.ole32.CoInitializeEx(None, 0)  # COINIT_MULTITHREADED

import yaml

import agmsg_client
import transcribe
from ble_receiver import BleReceiver
from tui import Tui, TuiLogHandler
from whisper_server import WhisperServerManager

logger = logging.getLogger(__name__)


def load_config(path: str) -> dict:
    with open(path, "r", encoding="utf-8") as f:
        return yaml.safe_load(f)


def make_transcribe_fn(whisper_cfg: dict, server_manager: WhisperServerManager | None):
    """config['whisper'].backendに応じてPCM->テキスト変換の関数を返す。"""
    language = whisper_cfg.get("language", "ja")
    debug_wav_dir = whisper_cfg.get("debug_wav_dir") or None

    if whisper_cfg.get("backend", "cli") == "server":
        def transcribe_fn(pcm_bytes: bytes) -> str | None:
            return transcribe.transcribe_via_server(pcm_bytes, server_manager.base_url, language, debug_wav_dir)
    else:
        def transcribe_fn(pcm_bytes: bytes) -> str | None:
            return transcribe.transcribe(
                pcm_bytes, whisper_cfg["cli_path"], whisper_cfg["model_path"], language, debug_wav_dir
            )

    return transcribe_fn


async def send_to_agent(agmsg_cfg: dict, agent_id: int, text: str) -> bool:
    """文字起こし/手動入力テキストを、agent_id に対応するagmsgエージェントへ送信する。"""
    agent_map = agmsg_cfg.get("agent_map", {})
    send_script = os.path.expanduser(agmsg_cfg.get("send_script", "")).replace("\\", "/")
    team = agmsg_cfg.get("team", "")
    from_agent = agmsg_cfg.get("from_agent", "")
    force = agmsg_cfg.get("force", False)

    to_agent = agent_map.get(agent_id) or agent_map.get(str(agent_id))
    if to_agent is None:
        logger.warning("No agent mapped for agent_id=%s, skipping agmsg send", agent_id)
        return False

    if not team or not from_agent:
        logger.warning("agmsg team/from_agent not configured, skipping send")
        return False

    ok = await asyncio.to_thread(agmsg_client.send, send_script, team, from_agent, to_agent, text, force)
    if ok:
        logger.info("Sent to agmsg agent %r", to_agent)
    return ok


async def process_messages(
    queue: "asyncio.Queue[tuple[int, bytes]]", agmsg_cfg: dict, transcribe_fn
) -> None:
    while True:
        agent_id, pcm_bytes = await queue.get()
        logger.info("Received %d bytes of PCM (agent_id=%s)", len(pcm_bytes), agent_id)

        try:
            text = await asyncio.to_thread(transcribe_fn, pcm_bytes)
        except Exception:
            logger.exception("Transcription failed")
            continue

        if not text:
            logger.info("Empty transcript, skipping")
            continue

        logger.info("Transcript: %s", text)
        await send_to_agent(agmsg_cfg, agent_id, text)


async def poll_inbox_loop(agmsg_cfg: dict) -> None:
    """agmsgの受信メッセージを定期ポーリングし、ログ(TUI)へ表示する。

    呼び出し元でteam/from_agentが設定済みであることを確認してから起動すること。
    """
    send_script = agmsg_cfg.get("send_script", "")
    team = agmsg_cfg["team"]
    from_agent = agmsg_cfg["from_agent"]
    interval = agmsg_cfg.get("poll_interval", 3)

    while True:
        try:
            messages = await asyncio.to_thread(agmsg_client.poll_inbox, send_script, team, from_agent)
        except Exception:
            logger.exception("agmsg inbox polling failed")
            messages = []

        for _ts, from_name, body in messages:
            logger.info("[受信 %s] %s", from_name, body)

        await asyncio.sleep(interval)


async def main_async(config_path: str, use_tui: bool = True) -> None:
    config = load_config(config_path)
    whisper_cfg = config["whisper"]
    agmsg_cfg = config["agmsg"]
    queue: "asyncio.Queue[tuple[int, bytes]]" = asyncio.Queue()
    receiver = BleReceiver(config["ble_device_name"], queue)

    server_manager: WhisperServerManager | None = None
    if whisper_cfg.get("backend", "cli") == "server":
        server_manager = WhisperServerManager(
            whisper_cfg["server_path"],
            whisper_cfg["model_path"],
            whisper_cfg.get("language", "ja"),
            whisper_cfg.get("server_host", "127.0.0.1"),
            whisper_cfg.get("server_port", 8090),
        )
        await asyncio.to_thread(server_manager.start)

    transcribe_fn = make_transcribe_fn(whisper_cfg, server_manager)

    tui: Tui | None = None
    if use_tui:
        tui = Tui(
            agmsg_cfg.get("agent_map", {}),
            send_fn=lambda agent_id, text: send_to_agent(agmsg_cfg, agent_id, text),
        )
        root_logger = logging.getLogger()
        for handler in list(root_logger.handlers):
            root_logger.removeHandler(handler)
        tui_handler = TuiLogHandler(tui)
        tui_handler.setFormatter(logging.Formatter("%(asctime)s [%(levelname)s] %(message)s", datefmt="%H:%M:%S"))
        root_logger.addHandler(tui_handler)
        tui.set_status(f"BLE待受中: {config['ble_device_name']}")

    tasks = [
        asyncio.create_task(receiver.run()),
        asyncio.create_task(process_messages(queue, agmsg_cfg, transcribe_fn)),
    ]
    if agmsg_cfg.get("team") and agmsg_cfg.get("from_agent"):
        tasks.append(asyncio.create_task(poll_inbox_loop(agmsg_cfg)))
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
        if server_manager is not None:
            server_manager.stop()


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--config", default=str(Path(__file__).parent / "config.yaml"))
    parser.add_argument(
        "--no-tui", action="store_true", help="TUIを使わずコンソールログのみで動作する(デバッグ用)"
    )
    args = parser.parse_args()

    if args.no_tui:
        logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
    else:
        logging.basicConfig(level=logging.INFO)

    asyncio.run(main_async(args.config, use_tui=not args.no_tui))


if __name__ == "__main__":
    main()
