"""特定のキー(既定ではテンキー)をグローバルフックし、下流アプリへ渡さずに
ゲームパッドのボタン操作(押している間録音、離したら送信)の代わりとして使うモジュール。

WH_KEYBOARD_LLフックはWindows専用で、フックを設置したスレッドにメッセージ
ポンプ(GetMessage/DispatchMessage)が無いとイベントが配送されない。そのため
専用スレッドを立て、そこでフック設置とメッセージループを行う。フック内で
RecordingController(録音制御。マイクI/Oを伴う)を直接呼ぶとフックスレッドを
長時間ブロックしOSにフックが強制解除されうるため、asyncioループへ
call_soon_threadsafeで処理を委譲する。

device_matchが指定された場合は、特定の物理キーボード/テンキーからの入力のみを
対象にする。WH_KEYBOARD_LL単体では入力元の物理デバイスを判別できないため、
Raw Input API(RegisterRawInputDevices/WM_INPUT)を併用してデバイスパス
(VID/PID等を含む)を照合する。ただしWH_KEYBOARD_LLとRaw Inputの通知は
非同期に届くため、キー押下直後の数十ms程度はデバイスを確定できない。その間は
一旦握りつぶしておき、Raw Input側の照合が済み次第、
  - 対象デバイスだった場合: 録音start/stopを実行する
  - 対象外デバイスだった場合: SendInputで同じキーを再注入し、押されなかった
    ことにせず元のアプリへ届くようにする
という形で後から確定させる(タイムアウト時は安全側=対象外デバイス扱いにして
再注入し、キー入力自体が失われないようにする)。この非同期照合の性質上、ごく
まれに(例えば対象デバイスと対象外デバイスで同じキーをほぼ同時に押すなど)
判定がずれる可能性がある。

デバイス列挙・機種名解決・`--list-devices`/`--watch`/`--select-device`のCLIは
agmsg_talk.input.keyboard_devicesに分離している。
"""

import asyncio
import ctypes
import logging
import threading
import time
from ctypes import wintypes
from pathlib import Path

from agmsg_talk.audio.recording_controller import RecordingController
from agmsg_talk.input import win32_input as w32

logger = logging.getLogger(__name__)

RESOLVE_TIMEOUT_SEC = 0.25  # Raw Inputでのデバイス確認を待つ猶予。超えたら対象外デバイス扱いにする
PENDING_TIMER_MS = 100

# 再注入(SendInput)が想定外に暴走した場合のサーキットブレーカー。
# 短時間にこの回数以上再注入したらdevice_matchによる判別を諦め、フィルタなしの
# 通常フックへフォールバックする(何らかの理由でLLKHF_INJECTED判定が効かず
# 再注入イベントを自分自身が拾い直してしまうケース等の保険)。
REINJECT_STORM_THRESHOLD = 20
REINJECT_STORM_WINDOW_SEC = 2.0

_WNDCLASS_NAME = "AgmsgWhisperKeyboardHook"

# 誤爆しにくいテンキーを既定の候補にする。必要ならconfigで他のキーも指定可能。
VK_NAME_MAP = {
    "numpad0": 0x60,
    "numpad1": 0x61,
    "numpad2": 0x62,
    "numpad3": 0x63,
    "numpad4": 0x64,
    "numpad5": 0x65,
    "numpad6": 0x66,
    "numpad7": 0x67,
    "numpad8": 0x68,
    "numpad9": 0x69,
    "numpad_multiply": 0x6A,
    "numpad_add": 0x6B,
    "numpad_subtract": 0x6D,
    "numpad_decimal": 0x6E,
    "numpad_divide": 0x6F,
}

# 主要キーボード最上段の数字キー(テンキーとは別の仮想キーコード)。VK_0..VK_9はASCIIの'0'..'9'と同じ値。
VK_NAME_MAP.update({f"digit{d}": ord(str(d)) for d in range(10)})

# A-Z。VK_A..VK_ZはASCIIの'A'..'Z'と同じ値。
VK_NAME_MAP.update({chr(c).lower(): c for c in range(ord("A"), ord("Z") + 1)})


class KeyboardHook:
    """key_map: {VK_NAME_MAPのキー名: agent_id}。

    指定キーを押している間録音し、離すと録音停止してキューへ積む
    (ゲームパッドと同じ流れ)。対象キーのイベントはCallNextHookExを
    呼ばずに握りつぶすため、他アプリ/OSには一切渡らない。

    device_matchを指定すると、そのいずれかの文字列を含むデバイスパスを持つ
    物理キーボードからの入力のみを対象にする(大小無視の部分一致、
    `python -m agmsg_talk.input.keyboard_hook --list-devices`で調べた値を使う)。
    空/未指定なら従来通りどのキーボードからの入力でも対象にする。
    """

    def __init__(
        self,
        key_map: dict,
        controller: RecordingController,
        loop: asyncio.AbstractEventLoop,
        device_match: "list[str] | None" = None,
    ):
        self._controller = controller
        self._loop = loop
        self._vk_to_agent: dict[int, str] = {}
        for name, agent_name in (key_map or {}).items():
            vk = VK_NAME_MAP.get(str(name).lower())
            if vk is None:
                logger.warning("Unknown keyboard_hook key name %r, ignoring", name)
                continue
            self._vk_to_agent[vk] = agent_name

        self._device_match = [s.lower() for s in (device_match or [])]

        # デバイス判別なしの単純モード用
        self._pressed_vk: int | None = None

        # デバイス判別モード用の状態機械(すべて_runのスレッド上でのみアクセスする)
        self._pending: dict[int, dict] = {}  # vk -> {agent_id, released, scan, extended, ts}
        self._active: set[int] = set()  # 対象デバイスと確認でき、録音中のvk
        self._synthetic_active: dict[int, dict] = {}  # 対象外デバイスと確認し、keydownを再注入済みのvk
        self._device_allowed_cache: dict[int, bool] = {}  # hDevice -> 対象デバイスか
        self._reinject_timestamps: list[float] = []  # 暴走検知用(REINJECT_STORM_*参照)

        self._hook_handle: int | None = None
        self._thread_id: int | None = None
        self._hook_proc_ref = w32.HOOKPROC(self._hook_proc)  # GC対策(ctypesの関数ポインタは参照を保持しないと消える)
        self._wndproc_ref = w32.WNDPROC(self._wndproc) if self._device_match else None
        self._hwnd: int | None = None
        self._hinstance = None
        self._thread: threading.Thread | None = None

    def start(self) -> None:
        if not self._vk_to_agent:
            logger.info("No valid keyboard_hook keys configured, skipping hook install")
            return
        self._thread = threading.Thread(target=self._run, name="KeyboardHook", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        if self._thread_id is not None:
            w32.user32.PostThreadMessageW(self._thread_id, w32.WM_QUIT, 0, 0)

    # ---- WH_KEYBOARD_LL ----

    def _hook_proc(self, n_code, w_param, l_param):
        if n_code != w32.HC_ACTION:
            return w32.user32.CallNextHookEx(None, n_code, w_param, l_param)

        kb = ctypes.cast(l_param, ctypes.POINTER(w32.KBDLLHOOKSTRUCT)).contents

        # SendInputで自分自身が再注入したイベントは素通しするだけで、
        # フィルタ対象にはしない(無限ループ防止)。
        if kb.flags & w32.LLKHF_INJECTED:
            return w32.user32.CallNextHookEx(None, n_code, w_param, l_param)

        agent_id = self._vk_to_agent.get(kb.vkCode)
        if agent_id is None:
            return w32.user32.CallNextHookEx(None, n_code, w_param, l_param)

        is_down = w_param in (w32.WM_KEYDOWN, w32.WM_SYSKEYDOWN)
        is_up = w_param in (w32.WM_KEYUP, w32.WM_SYSKEYUP)
        if not (is_down or is_up):
            return w32.user32.CallNextHookEx(None, n_code, w_param, l_param)

        if not self._device_match:
            self._handle_simple(kb.vkCode, agent_id, is_down)
        else:
            try:
                self._handle_device_filtered(kb, agent_id, is_down)
            except Exception:
                # ctypesコールバック内の例外は握りつぶされてスレッドが継続してしまうため、
                # 明示的にログへ出す(デバイス判別の不具合調査用)。
                logger.exception("[kbhook] _handle_device_filtered で例外が発生しました")
        return 1

    def _handle_simple(self, vk: int, agent_id: int, is_down: bool) -> None:
        if is_down:
            if self._pressed_vk is None:
                self._pressed_vk = vk
                self._loop.call_soon_threadsafe(self._controller.start, agent_id)
        else:
            if self._pressed_vk == vk:
                self._pressed_vk = None
                self._loop.call_soon_threadsafe(self._controller.stop)

    # ---- デバイス判別モード ----

    def _handle_device_filtered(self, kb: "w32.KBDLLHOOKSTRUCT", agent_id: int, is_down: bool) -> None:
        vk = kb.vkCode
        if is_down:
            if vk in self._pending or vk in self._active or vk in self._synthetic_active:
                return  # オートリピート中
            logger.info("[kbhook] keydown vkCode=0x%02x: raw inputでのデバイス確認待ち", vk)
            self._pending[vk] = {
                "agent_id": agent_id,
                "released": False,
                "scan": kb.scanCode,
                "extended": bool(kb.flags & w32.LLKHF_EXTENDED),
                "ts": time.monotonic(),
            }
            return

        if vk in self._active:
            logger.info("[kbhook] keyup vkCode=0x%02x: 録音停止", vk)
            self._active.discard(vk)
            self._loop.call_soon_threadsafe(self._controller.stop)
            return
        if vk in self._synthetic_active:
            logger.info("[kbhook] keyup vkCode=0x%02x: 対象外デバイス分のkeyupを再注入", vk)
            info = self._synthetic_active.pop(vk)
            self._reinject(info["scan"], info["extended"], keyup=True)
            return
        pending = self._pending.get(vk)
        if pending is not None:
            logger.info("[kbhook] keyup vkCode=0x%02x: デバイス確認が済む前に離された", vk)
            pending["released"] = True

    def _resolve_pending(self, vk: int, device_allowed: bool) -> None:
        pending = self._pending.pop(vk, None)
        if pending is None:
            return

        logger.info(
            "[kbhook] vkCode=0x%02x のデバイス判定確定: allowed=%s released=%s",
            vk,
            device_allowed,
            pending["released"],
        )

        if device_allowed:
            if pending["released"]:
                self._loop.call_soon_threadsafe(self._controller.start, pending["agent_id"])
                self._loop.call_soon_threadsafe(self._controller.stop)
            else:
                self._active.add(vk)
                self._loop.call_soon_threadsafe(self._controller.start, pending["agent_id"])
            return

        self._reinject(pending["scan"], pending["extended"], keyup=False)
        if pending["released"]:
            self._reinject(pending["scan"], pending["extended"], keyup=True)
        else:
            self._synthetic_active[vk] = {"scan": pending["scan"], "extended": pending["extended"]}

    def _reinject(self, scan: int, extended: bool, keyup: bool) -> None:
        flags = w32.KEYEVENTF_SCANCODE
        if keyup:
            flags |= w32.KEYEVENTF_KEYUP
        if extended:
            flags |= w32.KEYEVENTF_EXTENDEDKEY
        inp = w32.INPUT(type=w32.INPUT_KEYBOARD)
        inp.ki = w32.KEYBDINPUT(wVk=0, wScan=scan, dwFlags=flags, time=0, dwExtraInfo=None)
        sent = w32.user32.SendInput(1, ctypes.byref(inp), ctypes.sizeof(w32.INPUT))
        logger.info(
            "[kbhook] SendInput再注入: scan=0x%02x extended=%s keyup=%s sent=%d (1なら成功)",
            scan,
            extended,
            keyup,
            sent,
        )
        self._guard_against_reinject_storm()

    def _guard_against_reinject_storm(self) -> None:
        """再注入が短時間に暴走(無限ループ等)していないかを見張るサーキットブレーカー。

        LLKHF_INJECTEDによる自己ループ防止が何らかの理由で効かなかった場合の保険。
        閾値を超えたらdevice_matchによる判別を諦め、フィルタなしの通常フックへ
        フォールバックしてこれ以上SendInputが連発されるのを止める。
        """
        now = time.monotonic()
        self._reinject_timestamps.append(now)
        self._reinject_timestamps = [t for t in self._reinject_timestamps if now - t < REINJECT_STORM_WINDOW_SEC]
        if len(self._reinject_timestamps) < REINJECT_STORM_THRESHOLD or not self._device_match:
            return

        logger.error(
            "[kbhook] 再注入が%.1f秒間に%d回発生し暴走とみなしたため、"
            "device_matchによるデバイス判別を無効化します(フィルタなしの通常フックへフォールバック)",
            REINJECT_STORM_WINDOW_SEC,
            len(self._reinject_timestamps),
        )
        self._device_match = []
        self._pending.clear()
        self._active.clear()
        self._synthetic_active.clear()
        self._reinject_timestamps.clear()

    def _expire_stale_pending(self) -> None:
        now = time.monotonic()
        stale = [vk for vk, p in self._pending.items() if now - p["ts"] > RESOLVE_TIMEOUT_SEC]
        for vk in stale:
            logger.info(
                "[kbhook] vkCode=0x%02x: raw inputでのデバイス確認がタイムアウト、対象外デバイス扱いにする", vk
            )
            self._resolve_pending(vk, device_allowed=False)

    # ---- Raw Input ----

    def _wndproc(self, hwnd, msg, w_param, l_param):
        if msg == w32.WM_INPUT:
            self._on_raw_input(l_param)
            return 0
        if msg == w32.WM_TIMER:
            self._expire_stale_pending()
            return 0
        return w32.user32.DefWindowProcW(hwnd, msg, w_param, l_param)

    def _on_raw_input(self, l_param) -> None:
        try:
            self._on_raw_input_impl(l_param)
        except Exception:
            # ctypesコールバック内の例外は握りつぶされてスレッドが継続してしまうため、
            # 明示的にログへ出す(デバイス判別の不具合調査用)。
            logger.exception("[kbhook] _on_raw_input で例外が発生しました")

    def _on_raw_input_impl(self, l_param) -> None:
        h_raw_input = l_param & w32.PTR_MASK
        size = wintypes.UINT(0)
        w32.user32.GetRawInputData(h_raw_input, w32.RID_INPUT, None, ctypes.byref(size), ctypes.sizeof(w32.RAWINPUTHEADER))
        if size.value == 0:
            logger.info("[kbhook] raw input: サイズ取得に失敗")
            return

        buf = ctypes.create_string_buffer(size.value)
        copied = w32.user32.GetRawInputData(h_raw_input, w32.RID_INPUT, buf, ctypes.byref(size), ctypes.sizeof(w32.RAWINPUTHEADER))
        if copied != size.value or size.value < ctypes.sizeof(w32.RAWINPUT):
            logger.info("[kbhook] raw input: データ取得に失敗 copied=%s size=%s", copied, size.value)
            return

        ri = ctypes.cast(buf, ctypes.POINTER(w32.RAWINPUT)).contents
        if ri.header.dwType != w32.RIM_TYPEKEYBOARD:
            logger.info("[kbhook] raw input: キーボード以外のイベント dwType=%s", ri.header.dwType)
            return
        if ri.keyboard.Message not in (w32.WM_KEYDOWN, w32.WM_SYSKEYDOWN):
            return

        vk = ri.keyboard.VKey
        logger.info("[kbhook] raw input keydown 受信: vkCode=0x%02x hDevice=%s", vk, ri.header.hDevice)
        if vk not in self._pending:
            logger.info("[kbhook] vkCode=0x%02x はpending未登録のため無視(LLフックとの相関が取れなかった)", vk)
            return

        self._resolve_pending(vk, self._is_device_allowed(ri.header.hDevice))

    def _is_device_allowed(self, h_device: int) -> bool:
        cached = self._device_allowed_cache.get(h_device)
        if cached is not None:
            return cached

        buf = ctypes.create_unicode_buffer(256)
        size = wintypes.UINT(256)
        name = ""
        if w32.user32.GetRawInputDeviceInfoW(h_device, w32.RIDI_DEVICENAME, buf, ctypes.byref(size)) > 0:
            name = buf.value.lower()
        logger.info("[kbhook] デバイス判定: name=%s device_match=%s", name, self._device_match)

        allowed = any(pattern in name for pattern in self._device_match)
        self._device_allowed_cache[h_device] = allowed
        if not allowed:
            logger.debug("Ignoring key from non-matching keyboard device: %s", name)
        return allowed

    def _setup_raw_input_window(self) -> bool:
        window = w32.create_message_window(_WNDCLASS_NAME, self._wndproc_ref)
        if window is None:
            logger.error("Failed to create raw input window (WinError=%d)", ctypes.get_last_error())
            return False
        hwnd, hinstance = window

        rid = w32.RAWINPUTDEVICE(0x01, 0x06, w32.RIDEV_INPUTSINK, hwnd)
        if not w32.user32.RegisterRawInputDevices(ctypes.byref(rid), 1, ctypes.sizeof(w32.RAWINPUTDEVICE)):
            logger.error("RegisterRawInputDevices failed (WinError=%d)", ctypes.get_last_error())
            w32.destroy_message_window(hwnd, hinstance, _WNDCLASS_NAME)
            return False

        self._hwnd = hwnd
        self._hinstance = hinstance
        w32.user32.SetTimer(hwnd, 1, PENDING_TIMER_MS, None)
        return True

    def _teardown_raw_input_window(self) -> None:
        if self._hwnd is None:
            return
        w32.user32.KillTimer(self._hwnd, 1)
        w32.destroy_message_window(self._hwnd, self._hinstance, _WNDCLASS_NAME)
        self._hwnd = None

    # ---- スレッド本体 ----

    def _run(self) -> None:
        self._thread_id = w32.kernel32.GetCurrentThreadId()

        if self._device_match and not self._setup_raw_input_window():
            logger.error("Falling back to unfiltered keyboard hook (device_match disabled)")
            self._device_match = []

        self._hook_handle = w32.user32.SetWindowsHookExW(w32.WH_KEYBOARD_LL, self._hook_proc_ref, None, 0)
        if not self._hook_handle:
            logger.error("Failed to install keyboard hook (WinError=%d)", ctypes.get_last_error())
            self._teardown_raw_input_window()
            return

        logger.info(
            "Keyboard hook active for vkCodes=%s%s",
            sorted(self._vk_to_agent),
            f", device_match={self._device_match}" if self._device_match else "",
        )
        msg = wintypes.MSG()
        while w32.user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
            w32.user32.TranslateMessage(ctypes.byref(msg))
            w32.user32.DispatchMessageW(ctypes.byref(msg))

        w32.user32.UnhookWindowsHookEx(self._hook_handle)
        self._hook_handle = None
        self._teardown_raw_input_window()
        logger.info("Keyboard hook stopped")


if __name__ == "__main__":
    import argparse

    from agmsg_talk.input.keyboard_devices import list_keyboard_devices, select_device_and_save, watch_keys

    parser = argparse.ArgumentParser(description="keyboard_hook用ユーティリティ")
    group = parser.add_mutually_exclusive_group()
    group.add_argument(
        "--list-devices",
        action="store_true",
        help="接続中のキーボード/テンキーを、人が読める名称付きで一覧表示する"
        "(config.yamlのkeyboard_hook.device_matchに設定する値を確認するため)",
    )
    group.add_argument(
        "--watch",
        action="store_true",
        help="キーを押すたびに、そのキーがどの物理キーボード/テンキーから来たかを表示する。"
        "外付けテンキー等を打鍵しながら判別したいときに使う(Ctrl-Cで終了)",
    )
    group.add_argument(
        "--select-device",
        action="store_true",
        help="キーを1つ押して、その物理キーボード/テンキーのdevice_match候補を"
        "確認プロンプト付きでconfig.yamlに書き込む",
    )
    parser.add_argument(
        "--config",
        default=str(Path(__file__).resolve().parents[2] / "config.yaml"),
        help="--select-deviceで書き込むconfig.yamlのパス(既定: repoルートのconfig.yaml)",
    )
    args = parser.parse_args()

    if args.watch:
        watch_keys()
    elif args.select_device:
        select_device_and_save(args.config)
    elif args.list_devices:
        devices = list_keyboard_devices()
        if not devices:
            print("キーボードデバイスが見つかりませんでした。")
        for path, friendly, suggested in devices:
            print(friendly or "(名称取得不可)")
            print(f"  device_match候補: {suggested}")
            print(f"  path: {path}")
    else:
        parser.print_help()
