"""M5Stick-S3からBLE経由でstart/stopイベントを受信し、PCマイクで録音するモジュール。

プロトコル（m5stick/src/main.cpp と対応）:
  1バイトnotify: 0x00 = stop, 0x01 = start(claude宛), 0x02 = start(cody宛)

実際の音声録音はPC側のマイク(MicRecorder)で行う。startで録音開始、
stopで録音終了しPCMバイト列をキューへ積む。録音中に無音区間を検知した
場合は、その時点までのPCMを is_final=False としてキューへ積み、
TUI上に途中経過の文字起こしを表示できるようにする（録音自体は継続）。
"""

import asyncio
import logging

from bleak import BleakClient, BleakScanner

from mic_recorder import MicRecorder

SERVICE_UUID = "b2e7c400-2b34-4a63-91d5-4a2f6b9c1000"
CONTROL_CHAR_UUID = "b2e7c400-2b34-4a63-91d5-4a2f6b9c1001"

EVENT_STOP = 0x00

logger = logging.getLogger(__name__)


class BleReceiver:
    def __init__(
        self,
        device_name: str,
        message_queue: "asyncio.Queue[tuple[int, bytes, bool]]",
        silence_threshold: int | None = None,
        silence_duration: float | None = None,
    ):
        self._device_name = device_name
        self._queue = message_queue
        self._loop: asyncio.AbstractEventLoop | None = None

        recorder_kwargs = {"on_silence": self._on_silence}
        if silence_threshold is not None:
            recorder_kwargs["silence_threshold"] = silence_threshold
        if silence_duration is not None:
            recorder_kwargs["silence_duration"] = silence_duration
        self._recorder = MicRecorder(**recorder_kwargs)

        self._agent_id: int | None = None

    def _on_silence(self, pcm_bytes: bytes) -> None:
        """PortAudioのコールバックスレッドから呼ばれる。無音区間を検知した
        時点までのPCMを、録音を止めずにasyncioキューへ積む。"""
        if self._loop is None or self._agent_id is None:
            return
        agent_id = self._agent_id
        self._loop.call_soon_threadsafe(self._queue.put_nowait, (agent_id, pcm_bytes, False))

    def _on_notify(self, _sender, data: bytearray) -> None:
        if len(data) < 1:
            logger.warning("Unexpected empty notify packet, ignoring")
            return

        event = data[0]
        logger.info("BLE notify received: event=0x%02x", event)

        try:
            if event != EVENT_STOP:
                if self._recorder.is_recording:
                    logger.warning("Start event while already recording, ignoring")
                    return
                self._agent_id = event
                self._recorder.start()
                logger.info("Recording started (agent_id=%d)", event)
                return

            if not self._recorder.is_recording:
                logger.warning("Stop event while not recording, ignoring")
                return

            pcm_bytes = self._recorder.stop()
            agent_id = self._agent_id
            self._agent_id = None
            logger.info("Recording stopped (%d bytes)", len(pcm_bytes))
            self._queue.put_nowait((agent_id, pcm_bytes, True))
        except Exception:
            logger.exception("Error handling BLE notify event")

    async def run(self) -> None:
        """スキャン→接続→受信を、切断されたら再接続しながら無限に繰り返す。"""
        self._loop = asyncio.get_running_loop()
        while True:
            try:
                await self._connect_and_listen()
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.exception("BLE connection error, retrying in 5s")
                await asyncio.sleep(5)
            finally:
                if self._recorder.is_recording:
                    logger.warning("Disconnected mid-recording, discarding partial recording")
                    self._recorder.discard()
                    self._agent_id = None

    async def _connect_and_listen(self) -> None:
        logger.info("Scanning for BLE device %r...", self._device_name)
        device = await BleakScanner.find_device_by_name(self._device_name, timeout=15.0)
        if device is None:
            logger.warning("Device %r not found, retrying...", self._device_name)
            await asyncio.sleep(3)
            return

        logger.info("Connecting to %s...", device.address)
        async with BleakClient(device) as client:
            logger.info("Connected. Subscribing to notifications...")
            await client.start_notify(CONTROL_CHAR_UUID, self._on_notify)
            logger.info("Ready to receive start/stop events.")
            while client.is_connected:
                await asyncio.sleep(1)
        logger.info("Disconnected, will retry connection.")
