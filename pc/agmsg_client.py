"""agmsgのsend.shを呼び出して、文字起こし結果を特定のエージェントへ送信するモジュール。"""

import logging
import os
import subprocess

logger = logging.getLogger(__name__)

# PATH上の"bash"はWindows Storeのbash.exeスタブ(WSL起動用)を指すことがあり、
# その場合Windowsパス(C:/...)をそのまま渡してもWSL側のファイルシステムには
# 存在しないためexit 127になる。git-bash本体を優先的に探す。
_BASH_CANDIDATES = [
    r"C:\Program Files\Git\bin\bash.exe",
    r"C:\Program Files\Git\usr\bin\bash.exe",
    os.path.expandvars(r"%LOCALAPPDATA%\Programs\Git\bin\bash.exe"),
]


def _resolve_bash() -> str:
    for candidate in _BASH_CANDIDATES:
        if os.path.isfile(candidate):
            return candidate
    return "bash"


def send(send_script: str, team: str, from_agent: str, to_agent: str, message: str, force: bool = False) -> bool:
    """agmsgのsend.shをsubprocessで実行する。shell=Trueは使わず引数リストで渡す。"""
    args = [_resolve_bash(), send_script, team, from_agent, to_agent, message]
    if force:
        args.append("--force")
    result = subprocess.run(
        args,
        capture_output=True,
        encoding="utf-8",
        errors="replace",
    )
    if result.returncode != 0:
        logger.error("agmsg send failed (exit %d): %s", result.returncode, result.stderr.strip())
        return False
    return True
