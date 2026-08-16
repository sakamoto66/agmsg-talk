"""prompt_toolkitベースのTUI。

キー操作方針についての経緯: 当初Alt+1/Alt+2/F1/F2等の「直感的な」キーを
送信先ごとに割り当てていたが、実機で以下がことごとく環境依存で機能しないことが
判明した。
  - Alt+数字: 右Altキーで押すとprompt_toolkitが修飾キーとして認識しない
    (左Altのみ対応の仕様。AltGr誤爆防止のため意図的)
  - F1/F2/F3: ノートPCのFnロック設定次第でメディアキー等に奪われ、
    アプリに全く届かない
  - Ctrl+S: WindowsコンソールのXOFF(出力一時停止)と衝突し、2回目以降が
    無反応になる
  - Ctrl+V: Windowsコンソールの「Enable Ctrl key shortcuts」設定により、
    Ctrl+C(コピー)/Ctrl+V(貼り付け)だけはOS側のコンソールホストに
    横取りされ、アプリには一切届かない(Ctrl+Sと同系統の問題)
  - Ctrl+数字: Windowsのコンソール入力層がそもそも検出する手段を持たず、
    常に無反応
  - Ctrl+Enter: prompt_toolkitのWindows用コードには専用の判別ロジックが
    あるはずだが、実機では効かなかった(環境によりCtrl押下中のEnterが
    通常のEnterと区別できないらしい)
自作の修飾キー判定に頼るのをやめ、代わりにprompt_toolkit自身が内部で
処理する標準機能(TextAreaのaccept_handler、単純なTabキー)だけを使う
方式に変えた。これなら自前のキー判定コードを経由しないため、Windows側の
挙動差異に振り回されない。

- 入力欄: キーボードからテキストを直接入力できる(1行、複数行メッセージ機能は廃止)。
- Enter: 入力欄の内容を、現在選択中の送信先へagmsg送信する
  (TextAreaのaccept_handler機能。Enterキーの処理自体はprompt_toolkit本体が
  行うため、修飾キー判定のような環境依存の不具合が起きない)。
- Tab: 送信先を選ぶ(現在の候補: config.agmsg.agent_mapの1↔2)。
  入力欄タイトルに現在の送信先が表示される。
- Ctrl+T: ログ表示⇔会話表示を切り替える(agmsgの送受信本文だけを
  「→ 宛先: 本文」「← 送信元: 本文」の形で表示するモード)。
- Ctrl+B: VOICEVOX読み上げのON/OFFを切り替える(Ctrl+VはWindowsコンソールに
  貼り付けとして横取りされるため使わない。config.voicevox.enabledがfalseで
  そもそも読み上げ機能が無い場合は、その旨をログに出すだけで何もしない)。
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
    def __init__(self, agent_map: dict, send_fn: SendFn, voice_state=None, voice_available: bool = False):
        """voice_state: main.VoiceStateのインスタンス(.enabled属性を持つ)。
        Noneの場合はCtrl+Bを無効扱いにする。voice_availableはVOICEVOX自体が
        (configで)有効かどうか(モデル未ロードならCtrl+Bはログ警告のみ)。
        """
        self._agent_map = agent_map
        self._send_fn = send_fn
        self._voice_state = voice_state
        self._voice_available = voice_available
        self._log_lines: list[str] = []
        self._conversation_lines: list[str] = []
        self._view_mode = "log"  # "log" or "conversation"
        self._target_ids = sorted(int(k) for k in self._agent_map.keys()) or [1]
        self._current_target = self._target_ids[0]
        self._status = "起動中..."

        self._log_buffer = Buffer(read_only=True)
        self._input_area = TextArea(
            height=3, multiline=False, wrap_lines=True, prompt="> ", accept_handler=self._on_accept
        )

        kb = KeyBindings()

        # 送信はTextAreaのaccept_handler(Enterキー)に任せ、ここではTabによる
        # 送信先切り替えとCtrl+Tによる表示切り替えのみをバインドする。
        # ファイル先頭の docstring に、この方式を選んだ経緯を記載している。
        @kb.add("tab")
        def _(_event):
            self._cycle_target()

        @kb.add("c-t")
        def _(_event):
            self._toggle_view()

        @kb.add("c-b")
        def _(_event):
            self._toggle_voice()

        @kb.add("c-c")
        @kb.add("c-q")
        def _(event):
            event.app.exit()

        log_window = Window(content=BufferControl(buffer=self._log_buffer), wrap_lines=True)
        status_window = Window(content=FormattedTextControl(self._status_text), height=1, style="reverse")

        self._log_frame = Frame(log_window, title=self._log_frame_title())
        self._input_frame = Frame(self._input_area, title=self._input_frame_title(), height=5)

        root = HSplit(
            [
                status_window,
                self._log_frame,
                self._input_frame,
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

    def _agent_name(self, agent_id: int) -> str:
        return self._agent_map.get(agent_id) or self._agent_map.get(str(agent_id)) or f"agent_id={agent_id}"

    def _voice_status_text(self) -> str:
        if not self._voice_available:
            return "音声機能なし"
        return "音声ON" if self._voice_state.enabled else "音声OFF"

    def _input_frame_title(self) -> str:
        target_name = self._agent_name(self._current_target)
        return (
            f"入力 (送信先: {target_name} / Tab:切替 / Enter:送信 / "
            f"Ctrl+T:表示切替 / Ctrl+B:{self._voice_status_text()} / Ctrl-C:終了)"
        )

    def _cycle_target(self) -> None:
        index = self._target_ids.index(self._current_target)
        self._current_target = self._target_ids[(index + 1) % len(self._target_ids)]
        self._input_frame.title = self._input_frame_title()
        if self.app.is_running:
            self.app.invalidate()

    def _toggle_voice(self) -> None:
        if not self._voice_available:
            self.append_line("[音声] VOICEVOXが無効なため切り替えられません(config.yamlのvoicevox.enabledを確認)")
            return
        self._voice_state.enabled = not self._voice_state.enabled
        self.append_line(f"[音声] 読み上げを{'ON' if self._voice_state.enabled else 'OFF'}にしました")
        self._input_frame.title = self._input_frame_title()
        if self.app.is_running:
            self.app.invalidate()

    def _log_frame_title(self) -> str:
        return "会話" if self._view_mode == "conversation" else "ログ"

    def _toggle_view(self) -> None:
        self._view_mode = "conversation" if self._view_mode == "log" else "log"
        self._log_frame.title = self._log_frame_title()
        self._render_active_buffer()

    def _render_active_buffer(self) -> None:
        lines = self._conversation_lines if self._view_mode == "conversation" else self._log_lines
        new_text = "\n".join(lines)
        self._log_buffer.set_document(Document(new_text, cursor_position=len(new_text)), bypass_readonly=True)
        if self.app.is_running:
            self.app.invalidate()

    def append_line(self, text: str) -> None:
        for line in text.splitlines() or [""]:
            self._log_lines.append(line)
        if len(self._log_lines) > MAX_LOG_LINES:
            self._log_lines = self._log_lines[-MAX_LOG_LINES:]

        if self._view_mode == "log":
            self._render_active_buffer()

    def append_conversation(self, text: str) -> None:
        for line in text.splitlines() or [""]:
            self._conversation_lines.append(line)
        if len(self._conversation_lines) > MAX_LOG_LINES:
            self._conversation_lines = self._conversation_lines[-MAX_LOG_LINES:]

        if self._view_mode == "conversation":
            self._render_active_buffer()

    def _on_accept(self, buffer: Buffer) -> bool:
        """TextAreaのaccept_handler。Enter押下時にprompt_toolkit本体から呼ばれる。"""
        text = buffer.text.strip()
        if not text:
            return False

        agent_id = self._current_target
        agent_name = self._agent_name(agent_id)
        self.append_line(f"[手動入力→agent_id={agent_id}] {text}")
        self.append_conversation(f"→ {agent_name}: {text}")
        asyncio.create_task(self._send_and_log(agent_id, text))
        return False  # 送信後は入力欄をクリアする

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
