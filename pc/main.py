"""M5Stick-S3から受信した音声をwhisper-cliで文字起こしし、agmsg経由で
指定エージェント（claude/cody）へ送信するメインスクリプト。

使い方:
    python main.py --config config.yaml
"""

import argparse
import asyncio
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


async def process_messages(queue: "asyncio.Queue[tuple[int, bytes]]", config: dict, transcribe_fn) -> None:
    agmsg_cfg = config["agmsg"]
    agent_map = agmsg_cfg.get("agent_map", {})
    send_script = os.path.expanduser(agmsg_cfg.get("send_script", "")).replace("\\", "/")
    team = agmsg_cfg.get("team", "")
    from_agent = agmsg_cfg.get("from_agent", "")
    force = agmsg_cfg.get("force", False)

    while True:
        agent_id, pcm_bytes = await queue.get()
        logger.info("Received %d bytes of PCM (agent_id=%d)", len(pcm_bytes), agent_id)

        try:
            text = await asyncio.to_thread(transcribe_fn, pcm_bytes)
        except Exception:
            logger.exception("Transcription failed")
            continue

        if not text:
            logger.info("Empty transcript, skipping")
            continue

        logger.info("Transcript: %s", text)

        to_agent = agent_map.get(agent_id) or agent_map.get(str(agent_id))
        if to_agent is None:
            logger.warning("No agent mapped for agent_id=%d, skipping agmsg send", agent_id)
            continue

        if not team or not from_agent:
            logger.warning("agmsg team/from_agent not configured, skipping send")
            continue

        ok = await asyncio.to_thread(agmsg_client.send, send_script, team, from_agent, to_agent, text, force)
        if ok:
            logger.info("Sent to agmsg agent %r", to_agent)


async def main_async(config_path: str) -> None:
    config = load_config(config_path)
    whisper_cfg = config["whisper"]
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

    try:
        await asyncio.gather(
            receiver.run(),
            process_messages(queue, config, transcribe_fn),
        )
    finally:
        if server_manager is not None:
            server_manager.stop()


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
    parser = argparse.ArgumentParser()
    parser.add_argument("--config", default=str(Path(__file__).parent / "config.yaml"))
    args = parser.parse_args()
    asyncio.run(main_async(args.config))


if __name__ == "__main__":
    main()
