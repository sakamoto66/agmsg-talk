"""M5Stick-S3からBLE HID(ゲームパッド)経由でボタンのpress/releaseを受信し、
PCマイクで録音するモジュール。

M5Stick側(別リポジトリ ../m5stick-gamepad/src/main.cpp)はNimBLEHIDDeviceでBLE HID over GATTの
ゲームパッドとして実装している(事前にWindowsの「Bluetoothデバイスの追加」で
ペアリングが必要)。pygame(SDL2)はこのデバイスをどのバックエンド
(DirectInput/RAWINPUT/WGI/HIDAPI)でも検出できなかった(Windowsのjoy.cplには
表示されボタンも反応するのに)ため、Raw Input API(RegisterRawInputDevices)で
HIDレポートを直接受信する。実機で確認したレポート形式は
[reportId(1byte)=0x01, buttonBitmask(1byte)] で、bit0=BtnA, bit1=BtnB
(別リポジトリ ../m5stick-gamepad/src/main.cppのHIDレポート記述子と対応)。

実際の音声録音はRecordingController(PC側のマイク)で行う。押している間録音、
離したら録音終了しPCMバイト列をキューへ積む(BLE版のBtnA/BtnBと同じ流れ)。

キーボードフックとは異なり、この受信内容は他アプリの入力を握りつぶすものでは
ないため、Raw Inputだけで完結できる(WH_KEYBOARD_LLのような複雑な相関は不要)。
"""

import asyncio
import ctypes
import logging
import struct
import threading
from ctypes import wintypes

import keyboard_hook as kh
from recording_controller import RecordingController

logger = logging.getLogger(__name__)

RIM_TYPEHID = 2
WM_INPUT_DEVICE_CHANGE = 0x00FE
GIDC_REMOVAL = 2
RIDEV_DEVNOTIFY = 0x00002000

_WNDCLASS_NAME = "AgmsgWhisperGamepadReceiver"


class GamepadReceiver:
    """button_map: {ビット位置(0始まり): agent_id}。

    M5StickのHIDゲームパッド(bit0=BtnA, bit1=BtnB)からのボタンpress/releaseを
    Raw Input経由で受け取り、RecordingController.start/stopを呼ぶ
    (BLE直結/キーボードフックと同じ役割)。
    """

    def __init__(self, button_map: dict, controller: RecordingController, loop: asyncio.AbstractEventLoop):
        self._bit_to_agent = {int(k): v for k, v in (button_map or {}).items()}
        self._controller = controller
        self._loop = loop

        self._pressed_bits: set[int] = set()
        self._known_device: int | None = None

        self._wndproc_ref = kh.WNDPROC(self._wndproc)  # GC対策(ctypesの関数ポインタは参照を保持しないと消える)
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
            kh.user32.PostThreadMessageW(self._thread_id, kh.WM_QUIT, 0, 0)

    def _wndproc(self, hwnd, msg, w_param, l_param):
        if msg == kh.WM_INPUT:
            self._on_raw_input(l_param)
            return 0
        if msg == WM_INPUT_DEVICE_CHANGE and w_param == GIDC_REMOVAL:
            if l_param == self._known_device:
                self._on_device_removed()
            return 0
        return kh.user32.DefWindowProcW(hwnd, msg, w_param, l_param)

    def _on_raw_input(self, l_param: int) -> None:
        h_raw_input = l_param & kh._PTR_MASK
        size = wintypes.UINT(0)
        kh.user32.GetRawInputData(h_raw_input, kh.RID_INPUT, None, ctypes.byref(size), ctypes.sizeof(kh._RAWINPUTHEADER))
        if size.value == 0:
            return

        buf = ctypes.create_string_buffer(size.value)
        copied = kh.user32.GetRawInputData(
            h_raw_input, kh.RID_INPUT, buf, ctypes.byref(size), ctypes.sizeof(kh._RAWINPUTHEADER)
        )
        if copied != size.value:
            return

        header = ctypes.cast(buf, ctypes.POINTER(kh._RAWINPUTHEADER)).contents
        if header.dwType != RIM_TYPEHID:
            return

        self._known_device = header.hDevice
        raw = buf.raw
        header_size = ctypes.sizeof(kh._RAWINPUTHEADER)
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
        for bit, agent_id in self._bit_to_agent.items():
            is_down = bool(button_byte & (1 << bit))
            was_down = bit in self._pressed_bits
            if is_down and not was_down:
                self._pressed_bits.add(bit)
                self._loop.call_soon_threadsafe(self._controller.start, agent_id)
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
        self._thread_id = kh.kernel32.GetCurrentThreadId()

        hinstance = kh.kernel32.GetModuleHandleW(None)
        wc = kh._WNDCLASSEXW()
        wc.cbSize = ctypes.sizeof(kh._WNDCLASSEXW)
        wc.lpfnWndProc = self._wndproc_ref
        wc.hInstance = hinstance
        wc.lpszClassName = _WNDCLASS_NAME
        kh.user32.RegisterClassExW(ctypes.byref(wc))

        hwnd = kh.user32.CreateWindowExW(
            0, _WNDCLASS_NAME, _WNDCLASS_NAME, 0, 0, 0, 0, 0, kh._HWND_MESSAGE, None, hinstance, None
        )
        if not hwnd:
            logger.error("Failed to create gamepad raw input window (WinError=%d)", ctypes.get_last_error())
            return
        self._hwnd = hwnd
        self._hinstance = hinstance

        devices = (kh._RAWINPUTDEVICE * 2)(
            kh._RAWINPUTDEVICE(0x01, 0x04, kh.RIDEV_INPUTSINK | RIDEV_DEVNOTIFY, hwnd),  # Joystick
            kh._RAWINPUTDEVICE(0x01, 0x05, kh.RIDEV_INPUTSINK | RIDEV_DEVNOTIFY, hwnd),  # Gamepad
        )
        if not kh.user32.RegisterRawInputDevices(devices, len(devices), ctypes.sizeof(kh._RAWINPUTDEVICE)):
            logger.error("RegisterRawInputDevices failed for gamepad (WinError=%d)", ctypes.get_last_error())
            kh.user32.DestroyWindow(hwnd)
            return

        logger.info("Gamepad receiver active (bits=%s)", sorted(self._bit_to_agent))
        msg = wintypes.MSG()
        while kh.user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
            kh.user32.TranslateMessage(ctypes.byref(msg))
            kh.user32.DispatchMessageW(ctypes.byref(msg))

        kh.user32.DestroyWindow(hwnd)
        kh.user32.UnregisterClassW(_WNDCLASS_NAME, hinstance)
        logger.info("Gamepad receiver stopped")


if __name__ == "__main__":
    import time

    logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")

    class _DummyController:
        def start(self, agent_id):
            print(f"start agent_id={agent_id}")

        def stop(self):
            print("stop")

        def discard(self):
            print("discard")

    async def _watch() -> None:
        loop = asyncio.get_running_loop()
        receiver = GamepadReceiver({0: 1, 1: 2}, _DummyController(), loop)
        receiver.start()
        print("M5StickのBtnA/BtnBを押してみてください。Ctrl-Cで終了します。")
        try:
            while True:
                await asyncio.sleep(0.5)
        finally:
            receiver.stop()

    try:
        asyncio.run(_watch())
    except KeyboardInterrupt:
        print("終了しました。")
