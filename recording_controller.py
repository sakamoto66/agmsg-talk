"""ゲームパッド(M5Stickボタン)とPCキーボードフックの両方から共通で使う録音状態機械。

start/stopの呼び出し元(GamepadReceiver / KeyboardHook)が違っても、実体のマイクは
1つしかないため、MicRecorderの所有と排他制御をここに集約する。
"""

import logging

from mic_recorder import MicRecorder

logger = logging.getLogger(__name__)


class RecordingController:
    def __init__(self, message_queue: "asyncio.Queue[tuple[int, bytes]]"):
        self._queue = message_queue
        self._recorder = MicRecorder()
        self._agent_id: int | None = None

    @property
    def is_recording(self) -> bool:
        return self._recorder.is_recording

    def start(self, agent_id: int) -> None:
        if self._recorder.is_recording:
            logger.warning("Start requested while already recording (agent_id=%s), ignoring", agent_id)
            return
        self._agent_id = agent_id
        self._recorder.start()
        logger.info("Recording started (agent_id=%s)", agent_id)

    def stop(self) -> None:
        if not self._recorder.is_recording:
            logger.warning("Stop requested while not recording, ignoring")
            return
        pcm_bytes = self._recorder.stop()
        agent_id = self._agent_id
        self._agent_id = None
        logger.info("Recording stopped (%d bytes)", len(pcm_bytes))
        self._queue.put_nowait((agent_id, pcm_bytes))

    def discard(self) -> None:
        """録音中のセッションを破棄する(BLE切断などの異常系用)。"""
        if not self._recorder.is_recording:
            return
        logger.warning("Discarding in-progress recording")
        self._recorder.discard()
        self._agent_id = None
