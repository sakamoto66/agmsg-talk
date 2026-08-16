"""PCのデフォルト入力マイクからstart/stop区間の音声を録音するモジュール。"""

import logging

import sounddevice as sd

SAMPLE_RATE = 16000
CHANNELS = 1
DTYPE = "int16"

logger = logging.getLogger(__name__)


class MicRecorder:
    def __init__(self, sample_rate: int = SAMPLE_RATE):
        self._sample_rate = sample_rate
        self._stream: sd.RawInputStream | None = None
        self._frames: list[bytes] = []

    @property
    def is_recording(self) -> bool:
        return self._stream is not None

    def start(self) -> None:
        self._frames = []
        self._stream = sd.RawInputStream(
            samplerate=self._sample_rate,
            channels=CHANNELS,
            dtype=DTYPE,
            callback=self._callback,
        )
        self._stream.start()

    def _callback(self, indata, frames, time_info, status) -> None:
        if status:
            logger.warning("Mic input status: %s", status)
        self._frames.append(bytes(indata))

    def stop(self) -> bytes:
        """録音を停止し、蓄積したPCMバイト列(16kHz/mono/16bit)を返す。"""
        if self._stream is None:
            return b""
        self._stream.stop()
        self._stream.close()
        self._stream = None
        pcm_bytes = b"".join(self._frames)
        self._frames = []
        return pcm_bytes

    def discard(self) -> None:
        """録音中のセッションを破棄する(BLE切断などの異常系用)。"""
        if self._stream is None:
            return
        self._stream.stop()
        self._stream.close()
        self._stream = None
        self._frames = []
