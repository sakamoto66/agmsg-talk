"""prompt_toolkitベースのTUI。

- ログ欄: BLE接続状況・文字起こし結果・agmsg送信結果を表示する
  (logging.Handlerとして接続され、標準のlogger.info/warning等がそのまま流れ込む)
- 入力欄: キーボードからテキストを直接入力できる
- Alt+1/Alt+2キー (推奨): 入力欄の内容を、それぞれconfigのagent_map[1]/agent_map[2]宛に
  agmsg送信する(BLEのBtnA/BtnBと同じ宛先)
- F1/F2キー: Alt+1/Alt+2と同じ動作。ただしVSCodeの統合ターミナルでは
  F1(コマンドパレット)等がターミナルへ届く前に横取りされるため、
  その場合はAlt+1/Alt+2を使うこと。
- Ctrl-C / Ctrl-Q: TUIを終了する
"""

import asyncio
import logging
from typing import Awaitable, Callable

from prompt_toolkit import Application
from prompt_toolkit.buffer import Buffer
from prompt_toolkit.document import Document
from prompt_toolkit.key_binding import KeyBindings
from prompt_toolkit.layout import HSplit, Layout, Window
from prompt_toolkit.layout.controls import BufferControl, FormattedTextControl
from prompt_toolkit.widgets import Frame, TextArea

SendFn = Callable[[int, str], Awaitable[bool]]

MAX_LOG_LINES = 500


class Tui:
    def __init__(self, agent_map: dict, send_fn: SendFn):
        self._agent_map = agent_map
        self._send_fn = send_fn
        self._log_lines: list[str] = []
        self._status = "起動中..."

        self._log_buffer = Buffer(read_only=True)
        self._input_area = TextArea(height=3, multiline=True, wrap_lines=True, prompt="> ")

        kb = KeyBindings()

        # Alt+1/Alt+2が推奨: 端末はAlt+キーをESC+キーの2バイトとして送ってくるため、
        # prompt_toolkit上では("escape", "1")のような2ステップのバインドになる。
        # F1/F2はVSCode統合ターミナル等でホストアプリ側に横取りされ届かないことが
        # あるため、フォールバックとして残す。
        @kb.add("escape", "1")
        @kb.add("f1")
        def _(_event, agent_id=1):
            self._handle_send(agent_id)

        @kb.add("escape", "2")
        @kb.add("f2")
        def _(_event, agent_id=2):
            self._handle_send(agent_id)

        @kb.add("c-c")
        @kb.add("c-q")
        def _(event):
            event.app.exit()

        log_window = Window(content=BufferControl(buffer=self._log_buffer), wrap_lines=True)
        status_window = Window(content=FormattedTextControl(self._status_text), height=1, style="reverse")

        agent1 = self._agent_map.get(1) or self._agent_map.get("1") or "?"
        agent2 = self._agent_map.get(2) or self._agent_map.get("2") or "?"
        input_title = f"入力 (Alt+1/F1→{agent1} / Alt+2/F2→{agent2} / Ctrl-C: 終了)"

        root = HSplit(
            [
                status_window,
                Frame(log_window, title="ログ"),
                Frame(self._input_area, title=input_title, height=5),
            ]
        )

        self.app = Application(
            layout=Layout(root),
            key_bindings=kb,
            full_screen=True,
            mouse_support=False,
        )
        self.app.layout.focus(self._input_area)

    def _status_text(self) -> str:
        return self._status

    def set_status(self, text: str) -> None:
        self._status = text
        if self.app.is_running:
            self.app.invalidate()

    def append_line(self, text: str) -> None:
        for line in text.splitlines() or [""]:
            self._log_lines.append(line)
        if len(self._log_lines) > MAX_LOG_LINES:
            self._log_lines = self._log_lines[-MAX_LOG_LINES:]

        new_text = "\n".join(self._log_lines)
        self._log_buffer.set_document(Document(new_text, cursor_position=len(new_text)), bypass_readonly=True)
        if self.app.is_running:
            self.app.invalidate()

    def _handle_send(self, agent_id: int) -> None:
        text = self._input_area.text.strip()
        if not text:
            return
        self._input_area.buffer.reset()
        self.append_line(f"[手動入力→agent_id={agent_id}] {text}")
        asyncio.create_task(self._send_and_log(agent_id, text))

    async def _send_and_log(self, agent_id: int, text: str) -> None:
        try:
            await self._send_fn(agent_id, text)
        except Exception:
            logging.getLogger(__name__).exception("Manual send failed")

    async def run(self) -> None:
        await self.app.run_async()


class TuiLogHandler(logging.Handler):
    """logging出力をTUIのログ欄へ転送するハンドラ。"""

    def __init__(self, tui: Tui):
        super().__init__()
        self._tui = tui

    def emit(self, record: logging.LogRecord) -> None:
        try:
            msg = self.format(record)
        except Exception:
            msg = record.getMessage()
        self._tui.append_line(msg)
