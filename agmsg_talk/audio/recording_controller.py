"""ゲームパッドとPCキーボードフックの両方から共通で使う録音状態機械。

start/stopの呼び出し元(GamepadReceiver / KeyboardHook)が違っても、実体のマイクは
1つしかないため、MicRecorderの所有と排他制御をここに集約する。
"""

import asyncio
import logging

from agmsg_talk.audio.mic_recorder import MicRecorder

logger = logging.getLogger(__name__)


class RecordingController:
    def __init__(self, message_queue: "asyncio.Queue[tuple[str, bytes]]"):
        self._queue = message_queue
        self._recorder = MicRecorder()
        self._agent_name: str | None = None

    @property
    def is_recording(self) -> bool:
        return self._recorder.is_recording

    def start(self, agent_name: str) -> None:
        if self._recorder.is_recording:
            logger.warning("Start requested while already recording (agent_name=%s), ignoring", agent_name)
            return
        self._agent_name = agent_name
        self._recorder.start()
        logger.info("Recording started (agent_name=%s)", agent_name)

    def stop(self) -> None:
        if not self._recorder.is_recording:
            logger.warning("Stop requested while not recording, ignoring")
            return
        pcm_bytes = self._recorder.stop()
        agent_name = self._agent_name
        self._agent_name = None
        logger.info("Recording stopped (%d bytes)", len(pcm_bytes))
        self._queue.put_nowait((agent_name, pcm_bytes))

    def discard(self) -> None:
        """録音中のセッションを破棄する(BLE切断などの異常系用)。"""
        if not self._recorder.is_recording:
            return
        logger.warning("Discarding in-progress recording")
        self._recorder.discard()
        self._agent_name = None
