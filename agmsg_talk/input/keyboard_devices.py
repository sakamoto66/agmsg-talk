"""接続中のキーボード/テンキー系Raw Inputデバイスを列挙し、人が読める名称や
device_match候補を調べるためのCLIユーティリティ群。

keyboard_hook.KeyboardHook(実行時のフック本体)とは独立しており、
`python -m agmsg_talk.input.keyboard_hook --list-devices`/`--watch`/`--select-device`
から呼び出される。config.yamlのkeyboard_hook.device_matchに設定する値を
調べるための対話ツールという位置付け。
"""

import ctypes
import json
import re
from ctypes import wintypes
from pathlib import Path

from agmsg_talk.input import win32_input as w32

cfgmgr32 = ctypes.windll.cfgmgr32  # デバイスの人が読める名称解決用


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
_WNDCLASS_NAME = "AgmsgWhisperKeyboardDevicesCapture"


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
    `python -m agmsg_talk.input.keyboard_hook --list-devices`で使う。
    """
    n = wintypes.UINT(0)
    w32.user32.GetRawInputDeviceList(None, ctypes.byref(n), ctypes.sizeof(w32.RAWINPUTDEVICELIST))
    if n.value == 0:
        return []

    arr = (w32.RAWINPUTDEVICELIST * n.value)()
    w32.user32.GetRawInputDeviceList(arr, ctypes.byref(n), ctypes.sizeof(w32.RAWINPUTDEVICELIST))

    devices = []
    for d in arr:
        if d.dwType != w32.RIM_TYPEKEYBOARD:
            continue
        buf = ctypes.create_unicode_buffer(256)
        size = wintypes.UINT(256)
        if w32.user32.GetRawInputDeviceInfoW(d.hDevice, w32.RIDI_DEVICENAME, buf, ctypes.byref(size)) <= 0:
            continue
        path = buf.value
        devices.append((path, _friendly_name_for_device(path), _suggest_device_match(path)))
    return devices


def _on_watch_raw_input(l_param: int, events: list) -> None:
    h_raw_input = l_param & w32.PTR_MASK
    size = wintypes.UINT(0)
    w32.user32.GetRawInputData(h_raw_input, w32.RID_INPUT, None, ctypes.byref(size), ctypes.sizeof(w32.RAWINPUTHEADER))
    if size.value == 0:
        return
    buf = ctypes.create_string_buffer(size.value)
    if w32.user32.GetRawInputData(h_raw_input, w32.RID_INPUT, buf, ctypes.byref(size), ctypes.sizeof(w32.RAWINPUTHEADER)) != size.value:
        return
    ri = ctypes.cast(buf, ctypes.POINTER(w32.RAWINPUT)).contents
    if ri.header.dwType != w32.RIM_TYPEKEYBOARD or ri.keyboard.Message not in (w32.WM_KEYDOWN, w32.WM_SYSKEYDOWN):
        return

    name_buf = ctypes.create_unicode_buffer(256)
    name_size = wintypes.UINT(256)
    if w32.user32.GetRawInputDeviceInfoW(ri.header.hDevice, w32.RIDI_DEVICENAME, name_buf, ctypes.byref(name_size)) <= 0:
        return
    events.append((ri.keyboard.VKey, name_buf.value))


def _run_raw_input_capture(on_event) -> None:
    """メッセージ専用ウィンドウでキー入力(vkCode, デバイスパス)を受け取り続け、
    on_event(vk, path)へ渡す。on_eventがTrueを返すか、Ctrl-Cで終了する。
    """
    events: list = []

    def wndproc(hwnd, msg, w_param, l_param):
        if msg == w32.WM_INPUT:
            _on_watch_raw_input(l_param, events)
            return 0
        return w32.user32.DefWindowProcW(hwnd, msg, w_param, l_param)

    proc = w32.WNDPROC(wndproc)
    window = w32.create_message_window(_WNDCLASS_NAME, proc)
    if window is None:
        print("ウィンドウの作成に失敗しました。")
        return
    hwnd, hinstance = window

    rid = w32.RAWINPUTDEVICE(0x01, 0x06, w32.RIDEV_INPUTSINK, hwnd)
    if not w32.user32.RegisterRawInputDevices(ctypes.byref(rid), 1, ctypes.sizeof(w32.RAWINPUTDEVICE)):
        print("Raw Inputの登録に失敗しました。")
        w32.destroy_message_window(hwnd, hinstance, _WNDCLASS_NAME)
        return

    # GetMessageWを定期的に返させ、Ctrl-C(KeyboardInterrupt)をタイムリーに拾えるようにする。
    w32.user32.SetTimer(hwnd, 1, 200, None)

    msg = wintypes.MSG()
    try:
        while True:
            if w32.user32.GetMessageW(ctypes.byref(msg), None, 0, 0) <= 0:
                break
            w32.user32.TranslateMessage(ctypes.byref(msg))
            w32.user32.DispatchMessageW(ctypes.byref(msg))
            while events:
                vk, path = events.pop(0)
                if on_event(vk, path):
                    return
    except KeyboardInterrupt:
        pass
    finally:
        w32.user32.KillTimer(hwnd, 1)
        w32.destroy_message_window(hwnd, hinstance, _WNDCLASS_NAME)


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
