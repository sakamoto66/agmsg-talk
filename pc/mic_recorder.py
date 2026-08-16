"""PCのデフォルト入力マイクからstart/stop区間の音声を録音するモジュール。"""

import array
import logging
import time
from typing import Callable

import sounddevice as sd

SAMPLE_RATE = 16000
CHANNELS = 1
DTYPE = "int16"

# 無音判定: この振幅(RMS)未満が続けば無音とみなす。int16の振幅なので
# 0〜32767のスケール。マイク感度に応じてconfig.yamlの
# recording.silence_threshold で上書き可能。
SILENCE_RMS_THRESHOLD = 300
# 無音がこの秒数続いたら、on_silenceコールバックを1回発火する。
SILENCE_DURATION_SECONDS = 1.2

logger = logging.getLogger(__name__)


class MicRecorder:
    def __init__(
        self,
        sample_rate: int = SAMPLE_RATE,
        silence_threshold: int = SILENCE_RMS_THRESHOLD,
        silence_duration: float = SILENCE_DURATION_SECONDS,
        on_silence: Callable[[bytes], None] | None = None,
    ):
        """on_silenceは録音中に無音区間を検知するたびに、その時点までの
        PCMバイト列を引数に呼ばれる(録音自体は継続する)。
        呼び出しはPortAudioのコールバックスレッドから行われるため、
        asyncioループを触る場合はcall_soon_threadsafe等で越境すること。
        """
        self._sample_rate = sample_rate
        self._stream: sd.RawInputStream | None = None
        self._frames: list[bytes] = []
        self._silence_threshold = silence_threshold
        self._silence_duration = silence_duration
        self._on_silence = on_silence
        self._silence_start: float | None = None
        self._silence_fired = False

    @property
    def is_recording(self) -> bool:
        return self._stream is not None

    def start(self) -> None:
        self._frames = []
        self._silence_start = None
        self._silence_fired = False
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
        chunk = bytes(indata)
        self._frames.append(chunk)
        if self._on_silence is not None:
            self._check_silence(chunk)

    def _check_silence(self, chunk: bytes) -> None:
        samples = array.array("h")
        samples.frombytes(chunk)
        if not samples:
            return

        rms = (sum(s * s for s in samples) / len(samples)) ** 0.5
        now = time.monotonic()

        if rms >= self._silence_threshold:
            self._silence_start = None
            self._silence_fired = False
            return

        if self._silence_start is None:
            self._silence_start = now
        elif not self._silence_fired and (now - self._silence_start) >= self._silence_duration:
            self._silence_fired = True
            self._on_silence(self.peek())

    def peek(self) -> bytes:
        """録音を止めずに、現時点までのPCMバイト列を返す。"""
        return b"".join(self._frames)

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
