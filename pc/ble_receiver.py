"""M5Stick-S3からBLE経由でstart/stopイベントを受信し、PCマイクで録音するモジュール。

プロトコル（m5stick/src/main.cpp と対応）:
  1バイトnotify: 0x00 = stop, 0x01 = start(claude宛), 0x02 = start(cody宛)

実際の音声録音はPC側のマイク(MicRecorder)で行う。startで録音開始、
stopで録音終了しPCMバイト列をキューへ積む。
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
    def __init__(self, device_name: str, message_queue: "asyncio.Queue[tuple[int, bytes]]"):
        self._device_name = device_name
        self._queue = message_queue
        self._recorder = MicRecorder()
        self._agent_id: int | None = None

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
            self._queue.put_nowait((agent_id, pcm_bytes))
        except Exception:
            logger.exception("Error handling BLE notify event")

    async def run(self) -> None:
        """スキャン→接続→受信を、切断されたら再接続しながら無限に繰り返す。"""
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
