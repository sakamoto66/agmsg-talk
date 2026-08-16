"""特定のキー(既定ではテンキー)をグローバルフックし、下流アプリへ渡さずに
M5Stickのボタン操作(押している間録音、離したら送信)の代わりとして使うモジュール。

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
"""

import asyncio
import ctypes
import json
import logging
import re
import threading
import time
from ctypes import wintypes
from pathlib import Path

from recording_controller import RecordingController

logger = logging.getLogger(__name__)

# ---- WH_KEYBOARD_LL ----
WH_KEYBOARD_LL = 13
HC_ACTION = 0
WM_KEYDOWN = 0x0100
WM_KEYUP = 0x0101
WM_SYSKEYDOWN = 0x0104
WM_SYSKEYUP = 0x0105
WM_QUIT = 0x0012
LLKHF_EXTENDED = 0x01
LLKHF_INJECTED = 0x10  # SendInput等による注入イベント(自分自身の再注入も含む)

# ---- Raw Input(デバイス判別用) ----
WM_INPUT = 0x00FF
WM_TIMER = 0x0113
RID_INPUT = 0x10000003
RIDI_DEVICENAME = 0x20000007
RIM_TYPEKEYBOARD = 1
RIDEV_INPUTSINK = 0x00000100
RESOLVE_TIMEOUT_SEC = 0.25  # Raw Inputでのデバイス確認を待つ猶予。超えたら対象外デバイス扱いにする
PENDING_TIMER_MS = 100

# 再注入(SendInput)が想定外に暴走した場合のサーキットブレーカー。
# 短時間にこの回数以上再注入したらdevice_matchによる判別を諦め、フィルタなしの
# 通常フックへフォールバックする(何らかの理由でLLKHF_INJECTED判定が効かず
# 再注入イベントを自分自身が拾い直してしまうケース等の保険)。
REINJECT_STORM_THRESHOLD = 20
REINJECT_STORM_WINDOW_SEC = 2.0

# ---- SendInput(デバイス不一致キーの再注入用) ----
INPUT_KEYBOARD = 1
KEYEVENTF_EXTENDEDKEY = 0x0001
KEYEVENTF_KEYUP = 0x0002
KEYEVENTF_SCANCODE = 0x0008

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

user32 = ctypes.windll.user32
kernel32 = ctypes.windll.kernel32
cfgmgr32 = ctypes.windll.cfgmgr32  # デバイスの人が読める名称解決用(--list-devices/--watch)

HOOKPROC = ctypes.WINFUNCTYPE(ctypes.c_ssize_t, ctypes.c_int, wintypes.WPARAM, wintypes.LPARAM)
WNDPROC = ctypes.WINFUNCTYPE(ctypes.c_ssize_t, wintypes.HWND, ctypes.c_uint, wintypes.WPARAM, wintypes.LPARAM)

_PTR_MASK = (1 << (ctypes.sizeof(ctypes.c_void_p) * 8)) - 1
_HWND_MESSAGE = wintypes.HWND(-3 & _PTR_MASK)  # メッセージ専用ウィンドウの親ハンドル定数
_WNDCLASS_NAME = "AgmsgWhisperKeyboardHook"


class _KBDLLHOOKSTRUCT(ctypes.Structure):
    _fields_ = [
        ("vkCode", wintypes.DWORD),
        ("scanCode", wintypes.DWORD),
        ("flags", wintypes.DWORD),
        ("time", wintypes.DWORD),
        ("dwExtraInfo", ctypes.c_void_p),
    ]


class _RAWINPUTHEADER(ctypes.Structure):
    _fields_ = [
        ("dwType", wintypes.DWORD),
        ("dwSize", wintypes.DWORD),
        ("hDevice", wintypes.HANDLE),
        ("wParam", wintypes.WPARAM),
    ]


class _RAWKEYBOARD(ctypes.Structure):
    _fields_ = [
        ("MakeCode", wintypes.USHORT),
        ("Flags", wintypes.USHORT),
        ("Reserved", wintypes.USHORT),
        ("VKey", wintypes.USHORT),
        ("Message", wintypes.UINT),
        ("ExtraInformation", wintypes.ULONG),
    ]


class _RAWINPUT(ctypes.Structure):
    # 実際はmouse/hidを含むunionだが、キーボードのみ登録しているため
    # keyboardメンバの範囲だけ読めれば十分。
    _fields_ = [
        ("header", _RAWINPUTHEADER),
        ("keyboard", _RAWKEYBOARD),
    ]


class _RAWINPUTDEVICE(ctypes.Structure):
    _fields_ = [
        ("usUsagePage", wintypes.USHORT),
        ("usUsage", wintypes.USHORT),
        ("dwFlags", wintypes.DWORD),
        ("hwndTarget", wintypes.HWND),
    ]


class _RAWINPUTDEVICELIST(ctypes.Structure):
    _fields_ = [("hDevice", wintypes.HANDLE), ("dwType", wintypes.DWORD)]


class _GUID(ctypes.Structure):
    _fields_ = [
        ("Data1", wintypes.DWORD),
        ("Data2", wintypes.WORD),
        ("Data3", wintypes.WORD),
        ("Data4", ctypes.c_ubyte * 8),
    ]


class _DEVPROPKEY(ctypes.Structure):
    _fields_ = [("fmtid", _GUID), ("pid", ctypes.c_ulong)]


def _devpropkey(d1: int, d2: int, d3: int, d4: tuple, pid: int) -> _DEVPROPKEY:
    return _DEVPROPKEY(_GUID(d1, d2, d3, (ctypes.c_ubyte * 8)(*d4)), pid)


# devnode/デバイスインターフェースのプロパティキー(cfgmgr32.h)
_DEVPKEY_DEVICE_INSTANCE_ID = _devpropkey(
    0x78C34FC8, 0x104A, 0x4ACA, (0x9E, 0xA4, 0x52, 0x4D, 0x52, 0x99, 0x6E, 0x57), 256
)
_DEVPKEY_DEVICE_DEVICEDESC = _devpropkey(
    0xA45C254E, 0xDF1C, 0x4EFD, (0x80, 0x20, 0x67, 0xD1, 0x46, 0xA8, 0x50, 0xE0), 2
)


class _KEYBDINPUT(ctypes.Structure):
    _fields_ = [
        ("wVk", wintypes.WORD),
        ("wScan", wintypes.WORD),
        ("dwFlags", wintypes.DWORD),
        ("time", wintypes.DWORD),
        ("dwExtraInfo", ctypes.c_void_p),
    ]


class _INPUT(ctypes.Structure):
    class _INPUTUNION(ctypes.Union):
        _fields_ = [("ki", _KEYBDINPUT)]

    _anonymous_ = ("u",)
    _fields_ = [("type", wintypes.DWORD), ("u", _INPUTUNION)]


class _WNDCLASSEXW(ctypes.Structure):
    _fields_ = [
        ("cbSize", wintypes.UINT),
        ("style", wintypes.UINT),
        ("lpfnWndProc", WNDPROC),
        ("cbClsExtra", ctypes.c_int),
        ("cbWndExtra", ctypes.c_int),
        ("hInstance", wintypes.HINSTANCE),
        ("hIcon", wintypes.HICON),
        ("hCursor", wintypes.HANDLE),
        ("hbrBackground", wintypes.HBRUSH),
        ("lpszMenuName", wintypes.LPCWSTR),
        ("lpszClassName", wintypes.LPCWSTR),
        ("hIconSm", wintypes.HICON),
    ]


user32.SetWindowsHookExW.restype = ctypes.c_void_p
user32.SetWindowsHookExW.argtypes = [ctypes.c_int, HOOKPROC, ctypes.c_void_p, wintypes.DWORD]
user32.CallNextHookEx.restype = ctypes.c_ssize_t
user32.CallNextHookEx.argtypes = [ctypes.c_void_p, ctypes.c_int, wintypes.WPARAM, wintypes.LPARAM]
user32.UnhookWindowsHookEx.argtypes = [ctypes.c_void_p]
user32.GetMessageW.argtypes = [ctypes.POINTER(wintypes.MSG), wintypes.HWND, ctypes.c_uint, ctypes.c_uint]
user32.PostThreadMessageW.argtypes = [wintypes.DWORD, ctypes.c_uint, wintypes.WPARAM, wintypes.LPARAM]

user32.DefWindowProcW.restype = ctypes.c_ssize_t
user32.DefWindowProcW.argtypes = [wintypes.HWND, ctypes.c_uint, wintypes.WPARAM, wintypes.LPARAM]
user32.RegisterClassExW.argtypes = [ctypes.POINTER(_WNDCLASSEXW)]
user32.RegisterClassExW.restype = wintypes.ATOM
user32.CreateWindowExW.restype = wintypes.HWND
user32.CreateWindowExW.argtypes = [
    wintypes.DWORD,
    wintypes.LPCWSTR,
    wintypes.LPCWSTR,
    wintypes.DWORD,
    ctypes.c_int,
    ctypes.c_int,
    ctypes.c_int,
    ctypes.c_int,
    wintypes.HWND,
    wintypes.HMENU,
    wintypes.HINSTANCE,
    ctypes.c_void_p,
]
user32.DestroyWindow.argtypes = [wintypes.HWND]
user32.UnregisterClassW.argtypes = [wintypes.LPCWSTR, wintypes.HINSTANCE]
user32.RegisterRawInputDevices.argtypes = [ctypes.POINTER(_RAWINPUTDEVICE), wintypes.UINT, wintypes.UINT]
user32.RegisterRawInputDevices.restype = wintypes.BOOL
user32.GetRawInputData.argtypes = [
    wintypes.HANDLE,
    wintypes.UINT,
    ctypes.c_void_p,
    ctypes.POINTER(wintypes.UINT),
    wintypes.UINT,
]
user32.GetRawInputData.restype = wintypes.UINT
user32.GetRawInputDeviceInfoW.argtypes = [wintypes.HANDLE, wintypes.UINT, ctypes.c_void_p, ctypes.POINTER(wintypes.UINT)]
user32.GetRawInputDeviceInfoW.restype = ctypes.c_int
user32.GetRawInputDeviceList.argtypes = [ctypes.c_void_p, ctypes.POINTER(wintypes.UINT), wintypes.UINT]
user32.GetRawInputDeviceList.restype = ctypes.c_uint
user32.SendInput.argtypes = [wintypes.UINT, ctypes.POINTER(_INPUT), ctypes.c_int]
user32.SendInput.restype = wintypes.UINT
user32.SetTimer.argtypes = [wintypes.HWND, ctypes.c_size_t, wintypes.UINT, ctypes.c_void_p]
user32.SetTimer.restype = ctypes.c_size_t
user32.KillTimer.argtypes = [wintypes.HWND, ctypes.c_size_t]
kernel32.GetModuleHandleW.restype = wintypes.HMODULE
kernel32.GetModuleHandleW.argtypes = [wintypes.LPCWSTR]

cfgmgr32.CM_Get_Device_Interface_PropertyW.argtypes = [
    wintypes.LPCWSTR,
    ctypes.POINTER(_DEVPROPKEY),
    ctypes.POINTER(ctypes.c_ulong),
    ctypes.c_void_p,
    ctypes.POINTER(ctypes.c_ulong),
    ctypes.c_ulong,
]
cfgmgr32.CM_Get_Device_Interface_PropertyW.restype = ctypes.c_uint
cfgmgr32.CM_Locate_DevNodeW.argtypes = [ctypes.POINTER(wintypes.DWORD), wintypes.LPCWSTR, ctypes.c_ulong]
cfgmgr32.CM_Locate_DevNodeW.restype = ctypes.c_uint
cfgmgr32.CM_Get_Parent.argtypes = [ctypes.POINTER(wintypes.DWORD), wintypes.DWORD, ctypes.c_ulong]
cfgmgr32.CM_Get_Parent.restype = ctypes.c_uint
cfgmgr32.CM_Get_DevNode_PropertyW.argtypes = [
    wintypes.DWORD,
    ctypes.POINTER(_DEVPROPKEY),
    ctypes.POINTER(ctypes.c_ulong),
    ctypes.c_void_p,
    ctypes.POINTER(ctypes.c_ulong),
    ctypes.c_ulong,
]
cfgmgr32.CM_Get_DevNode_PropertyW.restype = ctypes.c_uint

_VID_PID_RE = re.compile(r"VID_[0-9A-Fa-f]{4}&PID_[0-9A-Fa-f]{4}")


def _suggest_device_match(device_path: str) -> str:
    """device_pathからdevice_matchに設定するのに適した部分文字列を作る。

    VID/PIDが取れればそれを使う(同じ機種ならUSBポートを挿し直しても変わらない)。
    ACPI接続の内蔵キーボード等でVID/PIDが無い場合は、バス種別の次のセグメントを使う。
    """
    m = _VID_PID_RE.search(device_path)
    if m:
        return m.group(0)
    parts = device_path.split("#")
    return parts[1] if len(parts) > 1 else device_path


def _get_interface_property(device_path: str, key: _DEVPROPKEY) -> "str | None":
    ptype = ctypes.c_ulong(0)
    size = ctypes.c_ulong(512)
    buf = ctypes.create_unicode_buffer(256)
    cr = cfgmgr32.CM_Get_Device_Interface_PropertyW(
        device_path, ctypes.byref(key), ctypes.byref(ptype), ctypes.cast(buf, ctypes.c_void_p), ctypes.byref(size), 0
    )
    return buf.value if cr == 0 else None


def _get_devnode_property(devinst: int, key: _DEVPROPKEY) -> "str | None":
    ptype = ctypes.c_ulong(0)
    size = ctypes.c_ulong(512)
    buf = ctypes.create_unicode_buffer(256)
    cr = cfgmgr32.CM_Get_DevNode_PropertyW(
        devinst, ctypes.byref(key), ctypes.byref(ptype), ctypes.cast(buf, ctypes.c_void_p), ctypes.byref(size), 0
    )
    return buf.value if cr == 0 else None


def _friendly_name_for_device(device_path: str) -> "str | None":
    """人が識別しやすいデバイス名を返す(取得できなければNone)。

    HIDのキーボードコレクション自体は"HID キーボード デバイス"のような汎用名しか
    持たないことが多いため、親デバイスノード(実機/USBコンポジットデバイス側)の
    説明も分かれば併記する。
    """
    inst_id = _get_interface_property(device_path, _DEVPKEY_DEVICE_INSTANCE_ID)
    if not inst_id:
        return None
    devinst = wintypes.DWORD(0)
    if cfgmgr32.CM_Locate_DevNodeW(ctypes.byref(devinst), inst_id, 0) != 0:
        return None

    leaf_desc = _get_devnode_property(devinst.value, _DEVPKEY_DEVICE_DEVICEDESC)

    parent = wintypes.DWORD(0)
    parent_desc = None
    if cfgmgr32.CM_Get_Parent(ctypes.byref(parent), devinst.value, 0) == 0:
        parent_desc = _get_devnode_property(parent.value, _DEVPKEY_DEVICE_DEVICEDESC)

    if leaf_desc and parent_desc and leaf_desc != parent_desc:
        return f"{leaf_desc} ({parent_desc})"
    return leaf_desc or parent_desc


def list_keyboard_devices() -> "list[tuple[str, str | None, str]]":
    """接続中のキーボード/テンキー系Raw Inputデバイスの一覧を返す。

    各要素は(デバイスパス, 人が読める説明(取得できなければNone), device_matchへの推奨値)。
    `python keyboard_hook.py --list-devices`で使う。
    """
    n = wintypes.UINT(0)
    user32.GetRawInputDeviceList(None, ctypes.byref(n), ctypes.sizeof(_RAWINPUTDEVICELIST))
    if n.value == 0:
        return []

    arr = (_RAWINPUTDEVICELIST * n.value)()
    user32.GetRawInputDeviceList(arr, ctypes.byref(n), ctypes.sizeof(_RAWINPUTDEVICELIST))

    devices = []
    for d in arr:
        if d.dwType != RIM_TYPEKEYBOARD:
            continue
        buf = ctypes.create_unicode_buffer(256)
        size = wintypes.UINT(256)
        if user32.GetRawInputDeviceInfoW(d.hDevice, RIDI_DEVICENAME, buf, ctypes.byref(size)) <= 0:
            continue
        path = buf.value
        devices.append((path, _friendly_name_for_device(path), _suggest_device_match(path)))
    return devices


def _on_watch_raw_input(l_param: int, events: list) -> None:
    h_raw_input = l_param & _PTR_MASK
    size = wintypes.UINT(0)
    user32.GetRawInputData(h_raw_input, RID_INPUT, None, ctypes.byref(size), ctypes.sizeof(_RAWINPUTHEADER))
    if size.value == 0:
        return
    buf = ctypes.create_string_buffer(size.value)
    if user32.GetRawInputData(h_raw_input, RID_INPUT, buf, ctypes.byref(size), ctypes.sizeof(_RAWINPUTHEADER)) != size.value:
        return
    ri = ctypes.cast(buf, ctypes.POINTER(_RAWINPUT)).contents
    if ri.header.dwType != RIM_TYPEKEYBOARD or ri.keyboard.Message not in (WM_KEYDOWN, WM_SYSKEYDOWN):
        return

    name_buf = ctypes.create_unicode_buffer(256)
    name_size = wintypes.UINT(256)
    if user32.GetRawInputDeviceInfoW(ri.header.hDevice, RIDI_DEVICENAME, name_buf, ctypes.byref(name_size)) <= 0:
        return
    events.append((ri.keyboard.VKey, name_buf.value))


def _run_raw_input_capture(on_event) -> None:
    """メッセージ専用ウィンドウでキー入力(vkCode, デバイスパス)を受け取り続け、
    on_event(vk, path)へ渡す。on_eventがTrueを返すか、Ctrl-Cで終了する。
    """
    events: list = []

    def wndproc(hwnd, msg, w_param, l_param):
        if msg == WM_INPUT:
            _on_watch_raw_input(l_param, events)
            return 0
        return user32.DefWindowProcW(hwnd, msg, w_param, l_param)

    proc = WNDPROC(wndproc)
    hinstance = kernel32.GetModuleHandleW(None)
    class_name = _WNDCLASS_NAME + "Capture"
    wc = _WNDCLASSEXW()
    wc.cbSize = ctypes.sizeof(_WNDCLASSEXW)
    wc.lpfnWndProc = proc
    wc.hInstance = hinstance
    wc.lpszClassName = class_name
    user32.RegisterClassExW(ctypes.byref(wc))

    hwnd = user32.CreateWindowExW(0, class_name, class_name, 0, 0, 0, 0, 0, _HWND_MESSAGE, None, hinstance, None)
    if not hwnd:
        print("ウィンドウの作成に失敗しました。")
        return

    rid = _RAWINPUTDEVICE(0x01, 0x06, RIDEV_INPUTSINK, hwnd)
    if not user32.RegisterRawInputDevices(ctypes.byref(rid), 1, ctypes.sizeof(_RAWINPUTDEVICE)):
        print("Raw Inputの登録に失敗しました。")
        user32.DestroyWindow(hwnd)
        return

    # GetMessageWを定期的に返させ、Ctrl-C(KeyboardInterrupt)をタイムリーに拾えるようにする。
    user32.SetTimer(hwnd, 1, 200, None)

    msg = wintypes.MSG()
    try:
        while True:
            if user32.GetMessageW(ctypes.byref(msg), None, 0, 0) <= 0:
                break
            user32.TranslateMessage(ctypes.byref(msg))
            user32.DispatchMessageW(ctypes.byref(msg))
            while events:
                vk, path = events.pop(0)
                if on_event(vk, path):
                    return
    except KeyboardInterrupt:
        pass
    finally:
        user32.KillTimer(hwnd, 1)
        user32.DestroyWindow(hwnd)
        user32.UnregisterClassW(class_name, hinstance)


def watch_keys() -> None:
    """打鍵しながら、そのキーがどの物理キーボード/テンキーから来たかを1件ずつ表示し続ける。

    外付けテンキー等をconfig.yamlのkeyboard_hook.device_matchで指定したいときに、
    実際にそのキーボードを押して確認するための対話ユーティリティ。Ctrl-Cで終了する。
    """
    print("キーを押してください(どのキーでも構いません)。終了するにはCtrl-Cを押してください。")
    friendly_cache: dict = {}

    def on_event(vk, path) -> bool:
        if path not in friendly_cache:
            friendly_cache[path] = _friendly_name_for_device(path)
        friendly = friendly_cache[path] or "(名称取得不可)"
        print(f"\nvkCode=0x{vk:02x}  {friendly}")
        print(f"  device_match候補: {_suggest_device_match(path)}")
        print(f"  path: {path}")
        return False

    _run_raw_input_capture(on_event)
    print("終了しました。")


_DEVICE_MATCH_LINE_RE = re.compile(r"(?m)^([ \t]*device_match:)[ \t]*\[[^\]]*\][ \t]*$")


def _set_device_match_in_config(config_path: str, values: list) -> bool:
    """config.yamlのkeyboard_hook.device_match行を書き換える。

    コメントや他の設定を壊さないよう、YAML全体を読み込んで再シリアライズするのではなく、
    該当行だけをテキスト置換する(このリポジトリのconfig.yaml/config.example.yamlは
    device_matchを常にインライン(`device_match: [...]`)形式で書く前提)。
    """
    path = Path(config_path)
    if not path.is_file():
        return False
    text = path.read_text(encoding="utf-8")
    literal = "[" + ", ".join(json.dumps(v, ensure_ascii=False) for v in values) + "]"
    new_text, count = _DEVICE_MATCH_LINE_RE.subn(lambda m: f"{m.group(1)} {literal}", text, count=1)
    if count == 0:
        return False
    path.write_text(new_text, encoding="utf-8")
    return True


def select_device_and_save(config_path: str) -> None:
    """キーを1つ押して、その物理キーボード/テンキーのdevice_match候補を
    確認プロンプト付きでconfig.yamlへ書き込む。
    """
    print("対象にしたいキーボード/テンキーで何かキーを押してください(Ctrl-Cでキャンセル)。")
    captured: list = []

    def on_event(vk, path) -> bool:
        captured.append((vk, path))
        return True

    _run_raw_input_capture(on_event)
    if not captured:
        print("キー入力を検出できませんでした。")
        return

    _vk, path = captured[0]
    friendly = _friendly_name_for_device(path) or "(名称取得不可)"
    suggested = _suggest_device_match(path)
    print(f"検出: {friendly}")
    print(f"  device_match候補: {suggested}")
    print(f"  path: {path}")

    try:
        answer = input(f'{config_path} の keyboard_hook.device_match に "{suggested}" を設定しますか? [y/N]: ')
    except (EOFError, KeyboardInterrupt):
        answer = ""
    if answer.strip().lower() != "y":
        print("キャンセルしました。")
        return

    if _set_device_match_in_config(config_path, [suggested]):
        print(f"{config_path} を更新しました。keyboard_hook.enabled: true と key_map の設定も確認してください。")
    else:
        print(
            f"{config_path} 内に 'device_match:' の行が見つからず、自動更新できませんでした。"
            f' 手動で keyboard_hook.device_match: ["{suggested}"] を設定してください。'
        )


class KeyboardHook:
    """key_map: {VK_NAME_MAPのキー名: agent_id}。

    指定キーを押している間録音し、離すと録音停止してキューへ積む
    (BLEのBtnA/BtnBと同じ流れ)。対象キーのイベントはCallNextHookExを
    呼ばずに握りつぶすため、他アプリ/OSには一切渡らない。

    device_matchを指定すると、そのいずれかの文字列を含むデバイスパスを持つ
    物理キーボードからの入力のみを対象にする(大小無視の部分一致、
    `python keyboard_hook.py --list-devices`で調べた値を使う)。空/未指定なら
    従来通りどのキーボードからの入力でも対象にする。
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
        self._vk_to_agent: dict[int, int] = {}
        for name, agent_id in (key_map or {}).items():
            vk = VK_NAME_MAP.get(str(name).lower())
            if vk is None:
                logger.warning("Unknown keyboard_hook key name %r, ignoring", name)
                continue
            self._vk_to_agent[vk] = int(agent_id)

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
        self._hook_proc_ref = HOOKPROC(self._hook_proc)  # GC対策(ctypesの関数ポインタは参照を保持しないと消える)
        self._wndproc_ref = WNDPROC(self._wndproc) if self._device_match else None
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
            user32.PostThreadMessageW(self._thread_id, WM_QUIT, 0, 0)

    # ---- WH_KEYBOARD_LL ----

    def _hook_proc(self, n_code, w_param, l_param):
        if n_code != HC_ACTION:
            return user32.CallNextHookEx(None, n_code, w_param, l_param)

        kb = ctypes.cast(l_param, ctypes.POINTER(_KBDLLHOOKSTRUCT)).contents

        # SendInputで自分自身が再注入したイベントは素通しするだけで、
        # フィルタ対象にはしない(無限ループ防止)。
        if kb.flags & LLKHF_INJECTED:
            return user32.CallNextHookEx(None, n_code, w_param, l_param)

        agent_id = self._vk_to_agent.get(kb.vkCode)
        if agent_id is None:
            return user32.CallNextHookEx(None, n_code, w_param, l_param)

        is_down = w_param in (WM_KEYDOWN, WM_SYSKEYDOWN)
        is_up = w_param in (WM_KEYUP, WM_SYSKEYUP)
        if not (is_down or is_up):
            return user32.CallNextHookEx(None, n_code, w_param, l_param)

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

    def _handle_device_filtered(self, kb: _KBDLLHOOKSTRUCT, agent_id: int, is_down: bool) -> None:
        vk = kb.vkCode
        if is_down:
            if vk in self._pending or vk in self._active or vk in self._synthetic_active:
                return  # オートリピート中
            logger.info("[kbhook] keydown vkCode=0x%02x: raw inputでのデバイス確認待ち", vk)
            self._pending[vk] = {
                "agent_id": agent_id,
                "released": False,
                "scan": kb.scanCode,
                "extended": bool(kb.flags & LLKHF_EXTENDED),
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
        flags = KEYEVENTF_SCANCODE
        if keyup:
            flags |= KEYEVENTF_KEYUP
        if extended:
            flags |= KEYEVENTF_EXTENDEDKEY
        inp = _INPUT(type=INPUT_KEYBOARD)
        inp.ki = _KEYBDINPUT(wVk=0, wScan=scan, dwFlags=flags, time=0, dwExtraInfo=None)
        sent = user32.SendInput(1, ctypes.byref(inp), ctypes.sizeof(_INPUT))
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
        if msg == WM_INPUT:
            self._on_raw_input(l_param)
            return 0
        if msg == WM_TIMER:
            self._expire_stale_pending()
            return 0
        return user32.DefWindowProcW(hwnd, msg, w_param, l_param)

    def _on_raw_input(self, l_param) -> None:
        try:
            self._on_raw_input_impl(l_param)
        except Exception:
            # ctypesコールバック内の例外は握りつぶされてスレッドが継続してしまうため、
            # 明示的にログへ出す(デバイス判別の不具合調査用)。
            logger.exception("[kbhook] _on_raw_input で例外が発生しました")

    def _on_raw_input_impl(self, l_param) -> None:
        h_raw_input = l_param & _PTR_MASK
        size = wintypes.UINT(0)
        user32.GetRawInputData(h_raw_input, RID_INPUT, None, ctypes.byref(size), ctypes.sizeof(_RAWINPUTHEADER))
        if size.value == 0:
            logger.info("[kbhook] raw input: サイズ取得に失敗")
            return

        buf = ctypes.create_string_buffer(size.value)
        copied = user32.GetRawInputData(h_raw_input, RID_INPUT, buf, ctypes.byref(size), ctypes.sizeof(_RAWINPUTHEADER))
        if copied != size.value or size.value < ctypes.sizeof(_RAWINPUT):
            logger.info("[kbhook] raw input: データ取得に失敗 copied=%s size=%s", copied, size.value)
            return

        ri = ctypes.cast(buf, ctypes.POINTER(_RAWINPUT)).contents
        if ri.header.dwType != RIM_TYPEKEYBOARD:
            logger.info("[kbhook] raw input: キーボード以外のイベント dwType=%s", ri.header.dwType)
            return
        if ri.keyboard.Message not in (WM_KEYDOWN, WM_SYSKEYDOWN):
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
        if user32.GetRawInputDeviceInfoW(h_device, RIDI_DEVICENAME, buf, ctypes.byref(size)) > 0:
            name = buf.value.lower()
        logger.info("[kbhook] デバイス判定: name=%s device_match=%s", name, self._device_match)

        allowed = any(pattern in name for pattern in self._device_match)
        self._device_allowed_cache[h_device] = allowed
        if not allowed:
            logger.debug("Ignoring key from non-matching keyboard device: %s", name)
        return allowed

    def _setup_raw_input_window(self) -> bool:
        hinstance = kernel32.GetModuleHandleW(None)
        wc = _WNDCLASSEXW()
        wc.cbSize = ctypes.sizeof(_WNDCLASSEXW)
        wc.lpfnWndProc = self._wndproc_ref
        wc.hInstance = hinstance
        wc.lpszClassName = _WNDCLASS_NAME
        if not user32.RegisterClassExW(ctypes.byref(wc)):
            logger.debug(
                "RegisterClassExW failed (maybe already registered): WinError=%d", ctypes.get_last_error()
            )

        hwnd = user32.CreateWindowExW(
            0, _WNDCLASS_NAME, _WNDCLASS_NAME, 0, 0, 0, 0, 0, _HWND_MESSAGE, None, hinstance, None
        )
        if not hwnd:
            logger.error("Failed to create raw input window (WinError=%d)", ctypes.get_last_error())
            return False

        rid = _RAWINPUTDEVICE(0x01, 0x06, RIDEV_INPUTSINK, hwnd)
        if not user32.RegisterRawInputDevices(ctypes.byref(rid), 1, ctypes.sizeof(_RAWINPUTDEVICE)):
            logger.error("RegisterRawInputDevices failed (WinError=%d)", ctypes.get_last_error())
            user32.DestroyWindow(hwnd)
            return False

        self._hwnd = hwnd
        self._hinstance = hinstance
        user32.SetTimer(hwnd, 1, PENDING_TIMER_MS, None)
        return True

    def _teardown_raw_input_window(self) -> None:
        if self._hwnd is None:
            return
        user32.KillTimer(self._hwnd, 1)
        user32.DestroyWindow(self._hwnd)
        user32.UnregisterClassW(_WNDCLASS_NAME, self._hinstance)
        self._hwnd = None

    # ---- スレッド本体 ----

    def _run(self) -> None:
        self._thread_id = kernel32.GetCurrentThreadId()

        if self._device_match and not self._setup_raw_input_window():
            logger.error("Falling back to unfiltered keyboard hook (device_match disabled)")
            self._device_match = []

        self._hook_handle = user32.SetWindowsHookExW(WH_KEYBOARD_LL, self._hook_proc_ref, None, 0)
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
        while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
            user32.TranslateMessage(ctypes.byref(msg))
            user32.DispatchMessageW(ctypes.byref(msg))

        user32.UnhookWindowsHookEx(self._hook_handle)
        self._hook_handle = None
        self._teardown_raw_input_window()
        logger.info("Keyboard hook stopped")


if __name__ == "__main__":
    import argparse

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
        default=str(Path(__file__).parent / "config.yaml"),
        help="--select-deviceで書き込むconfig.yamlのパス(既定: pc/config.yaml)",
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
