"""agmsgのsend.sh/inbox.shを呼び出して、文字起こし結果の送信と
受信メッセージのポーリングを行うモジュール。"""

import logging
import os
import re
import subprocess

logger = logging.getLogger(__name__)

_INBOX_LINE_RE = re.compile(r"^\s*\[(?P<ts>[^\]]+)\]\s(?P<from>[^:]+):\s(?P<body>.*)$")
_TEAM_MEMBER_LINE_RE = re.compile(r"^\s*(?P<name>\S+)\s\(")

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


def send(send_script: str, team: str, from_agent: str, to_agent: str, message: str) -> bool:
    """agmsgのsend.shをsubprocessで実行する。shell=Trueは使わず引数リストで渡す。"""
    args = [_resolve_bash(), send_script, team, from_agent, to_agent, message]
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


def register(send_script: str, team: str, agent: str, agent_type: str, project_path: str) -> bool:
    """agmsgのjoin.shを呼び出し、agentをteamの正式メンバーとして登録する(冪等)。

    send.shと同じディレクトリにあるjoin.shを使う。
    """
    send_script_path = os.path.expanduser(send_script).replace("\\", "/")
    join_script = os.path.join(os.path.dirname(send_script_path), "join.sh").replace("\\", "/")

    result = subprocess.run(
        [_resolve_bash(), join_script, team, agent, agent_type, project_path],
        capture_output=True,
        encoding="utf-8",
        errors="replace",
    )
    if result.returncode != 0:
        logger.error("agmsg join failed (exit %d): %s", result.returncode, result.stderr.strip())
        return False
    logger.info("agmsg join: %s", result.stdout.strip())
    return True


def list_team_agents(send_script: str, team: str) -> list[str]:
    """agmsgのteam.shを呼び出し、teamに登録済みのagent名一覧を返す。

    send.shと同じディレクトリにあるteam.shを使う。取得に失敗した場合は
    (agmsg未セットアップ等)空リストを返す。
    """
    send_script_path = os.path.expanduser(send_script).replace("\\", "/")
    team_script = os.path.join(os.path.dirname(send_script_path), "team.sh").replace("\\", "/")

    result = subprocess.run(
        [_resolve_bash(), team_script, team],
        capture_output=True,
        encoding="utf-8",
        errors="replace",
    )
    if result.returncode != 0:
        logger.warning("agmsg team lookup failed (exit %d): %s", result.returncode, result.stderr.strip())
        return []

    agents: list[str] = []
    for line in result.stdout.splitlines():
        m = _TEAM_MEMBER_LINE_RE.match(line)
        if m:
            agents.append(m.group("name"))
    return agents


def poll_inbox(send_script: str, team: str, agent: str) -> list[tuple[str, str, str]]:
    """未読メッセージをinbox.sh経由で取得し、既読にする。

    send.shと同じディレクトリにあるinbox.shを使う。戻り値は
    (timestamp, from_agent, body) のリスト(古い順)。未読が無ければ空リスト。
    """
    send_script_path = os.path.expanduser(send_script).replace("\\", "/")
    inbox_script = os.path.join(os.path.dirname(send_script_path), "inbox.sh").replace("\\", "/")

    result = subprocess.run(
        [_resolve_bash(), inbox_script, team, agent, "--quiet"],
        capture_output=True,
        encoding="utf-8",
        errors="replace",
    )
    if result.returncode != 0:
        logger.error("agmsg inbox check failed (exit %d): %s", result.returncode, result.stderr.strip())
        return []

    messages: list[tuple[str, str, str]] = []
    for line in result.stdout.splitlines():
        m = _INBOX_LINE_RE.match(line)
        if m:
            messages.append((m.group("ts"), m.group("from"), m.group("body")))
    return messages
