"""BLE/USB接続のHIDゲームパッドからボタンのpress/releaseをRaw Input経由で受信し、
PCマイクで録音するモジュール。

事前にWindowsの「Bluetoothデバイスの追加」でペアリングが必要(BLE HIDの場合)。
pygame(SDL2)はこの種のHIDゲームパッドをどのバックエンド(DirectInput/RAWINPUT/
WGI/HIDAPI)でも検出できないことがある(Windowsのjoy.cplには表示されボタンも
反応するのに)ため、Raw Input API(RegisterRawInputDevices)でHIDレポートを
直接受信する。想定するレポート形式は[reportId(1byte), buttonBitmask(1byte)]で、
ビット位置と送信先エージェントの対応はconfig.yamlのagmsg.agents.<エージェント名>.gamepad
で設定する。

実際の音声録音はRecordingController(PC側のマイク)で行う。押している間録音、
離したら録音終了しPCMバイト列をキューへ積む。

キーボードフックとは異なり、この受信内容は他アプリの入力を握りつぶすものでは
ないため、Raw Inputだけで完結できる(WH_KEYBOARD_LLのような複雑な相関は不要)。
"""

import asyncio
import ctypes
import logging
import struct
import threading
from ctypes import wintypes

from agmsg_talk.audio.recording_controller import RecordingController
from agmsg_talk.input import win32_input as w32

logger = logging.getLogger(__name__)

RIM_TYPEHID = 2
WM_INPUT_DEVICE_CHANGE = 0x00FE
GIDC_REMOVAL = 2
RIDEV_DEVNOTIFY = 0x00002000

_WNDCLASS_NAME = "AgmsgWhisperGamepadReceiver"


class GamepadReceiver:
    """button_map: {ビット位置(0始まり): エージェント名}。

    HIDゲームパッドからのボタンpress/releaseをRaw Input経由で受け取り、
    RecordingController.start/stopを呼ぶ(キーボードフックと同じ役割)。
    """

    def __init__(self, button_map: dict, controller: RecordingController, loop: asyncio.AbstractEventLoop):
        self._bit_to_agent = {int(k): v for k, v in (button_map or {}).items()}
        self._controller = controller
        self._loop = loop

        self._pressed_bits: set[int] = set()
        self._known_device: int | None = None

        self._wndproc_ref = w32.WNDPROC(self._wndproc)  # GC対策(ctypesの関数ポインタは参照を保持しないと消える)
        self._hwnd: int | None = None
        self._hinstance = None
        self._thread_id: int | None = None
        self._thread: threading.Thread | None = None

    def start(self) -> None:
        if not self._bit_to_agent:
            logger.info("No gamepad button_map configured, skipping")
            return
        self._thread = threading.Thread(target=self._run, name="GamepadReceiver", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        if self._thread_id is not None:
            w32.user32.PostThreadMessageW(self._thread_id, w32.WM_QUIT, 0, 0)

    def _wndproc(self, hwnd, msg, w_param, l_param):
        if msg == w32.WM_INPUT:
            self._on_raw_input(l_param)
            return 0
        if msg == WM_INPUT_DEVICE_CHANGE and w_param == GIDC_REMOVAL:
            if l_param == self._known_device:
                self._on_device_removed()
            return 0
        return w32.user32.DefWindowProcW(hwnd, msg, w_param, l_param)

    def _on_raw_input(self, l_param: int) -> None:
        h_raw_input = l_param & w32.PTR_MASK
        size = wintypes.UINT(0)
        w32.user32.GetRawInputData(h_raw_input, w32.RID_INPUT, None, ctypes.byref(size), ctypes.sizeof(w32.RAWINPUTHEADER))
        if size.value == 0:
            return

        buf = ctypes.create_string_buffer(size.value)
        copied = w32.user32.GetRawInputData(
            h_raw_input, w32.RID_INPUT, buf, ctypes.byref(size), ctypes.sizeof(w32.RAWINPUTHEADER)
        )
        if copied != size.value:
            return

        header = ctypes.cast(buf, ctypes.POINTER(w32.RAWINPUTHEADER)).contents
        if header.dwType != RIM_TYPEHID:
            return

        self._known_device = header.hDevice
        raw = buf.raw
        header_size = ctypes.sizeof(w32.RAWINPUTHEADER)
        if len(raw) < header_size + 8:
            return
        dw_size_hid, dw_count = struct.unpack_from("<II", raw, header_size)
        if dw_size_hid < 2:
            return

        offset = header_size + 8
        for _ in range(dw_count):
            report = raw[offset : offset + dw_size_hid]
            offset += dw_size_hid
            if len(report) < 2:
                continue
            self._handle_report(report[1])  # report[0]はReport ID

    def _handle_report(self, button_byte: int) -> None:
        for bit, agent_name in self._bit_to_agent.items():
            is_down = bool(button_byte & (1 << bit))
            was_down = bit in self._pressed_bits
            if is_down and not was_down:
                self._pressed_bits.add(bit)
                self._loop.call_soon_threadsafe(self._controller.start, agent_name)
            elif not is_down and was_down:
                self._pressed_bits.discard(bit)
                self._loop.call_soon_threadsafe(self._controller.stop)

    def _on_device_removed(self) -> None:
        if self._pressed_bits:
            logger.warning("Gamepad disconnected mid-recording, discarding partial recording")
            self._loop.call_soon_threadsafe(self._controller.discard)
        self._pressed_bits.clear()
        self._known_device = None

    def _run(self) -> None:
        self._thread_id = w32.kernel32.GetCurrentThreadId()

        window = w32.create_message_window(_WNDCLASS_NAME, self._wndproc_ref)
        if window is None:
            logger.error("Failed to create gamepad raw input window (WinError=%d)", ctypes.get_last_error())
            return
        self._hwnd, self._hinstance = window

        devices = (w32.RAWINPUTDEVICE * 2)(
            w32.RAWINPUTDEVICE(0x01, 0x04, w32.RIDEV_INPUTSINK | RIDEV_DEVNOTIFY, self._hwnd),  # Joystick
            w32.RAWINPUTDEVICE(0x01, 0x05, w32.RIDEV_INPUTSINK | RIDEV_DEVNOTIFY, self._hwnd),  # Gamepad
        )
        if not w32.user32.RegisterRawInputDevices(devices, len(devices), ctypes.sizeof(w32.RAWINPUTDEVICE)):
            logger.error("RegisterRawInputDevices failed for gamepad (WinError=%d)", ctypes.get_last_error())
            w32.destroy_message_window(self._hwnd, self._hinstance, _WNDCLASS_NAME)
            return

        logger.info("Gamepad receiver active (bits=%s)", sorted(self._bit_to_agent))
        msg = wintypes.MSG()
        while w32.user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
            w32.user32.TranslateMessage(ctypes.byref(msg))
            w32.user32.DispatchMessageW(ctypes.byref(msg))

        w32.destroy_message_window(self._hwnd, self._hinstance, _WNDCLASS_NAME)
        logger.info("Gamepad receiver stopped")


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")

    class _DummyController:
        def start(self, agent_name):
            print(f"start agent_name={agent_name}")

        def stop(self):
            print("stop")

        def discard(self):
            print("discard")

    async def _watch() -> None:
        loop = asyncio.get_running_loop()
        receiver = GamepadReceiver({0: "claude", 1: "cody"}, _DummyController(), loop)
        receiver.start()
        print("ゲームパッドのボタン0/1を押してみてください。Ctrl-Cで終了します。")
        try:
            while True:
                await asyncio.sleep(0.5)
        finally:
            receiver.stop()

    try:
        asyncio.run(_watch())
    except KeyboardInterrupt:
        print("終了しました。")
