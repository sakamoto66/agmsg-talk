"""agmsgのsend.shを呼び出して、文字起こし結果を特定のエージェントへ送信するモジュール。"""

import logging
import subprocess

logger = logging.getLogger(__name__)


def send(send_script: str, team: str, from_agent: str, to_agent: str, message: str, force: bool = False) -> bool:
    """agmsgのsend.shをsubprocessで実行する。shell=Trueは使わず引数リストで渡す。"""
    args = ["bash", send_script, team, from_agent, to_agent, message]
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
