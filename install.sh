#!/usr/bin/env bash
# agmsg-talk インストーラ。
#
#   curl -fsSL https://raw.githubusercontent.com/sakamoto66/agmsg-talk/main/install.sh | bash
#
# Windows専用(Git Bash上での実行を想定)。agmsg_talk/input/配下のgamepad_receiver.py/
# keyboard_hook.pyがctypesでWin32 API(Raw Input/WH_KEYBOARD_LL)を直接叩くため、他OSでは動作しない。
set -euo pipefail

REPO="sakamoto66/agmsg-talk"
BRANCH="main"
INSTALL_DIR="${AGMSG_TALK_HOME:-$HOME/agmsg-talk}"

log() { printf '\n[agmsg-talk] %s\n' "$1"; }
die() { printf '\n[agmsg-talk] エラー: %s\n' "$1" >&2; exit 1; }

# ---- 1. OSチェック ----
case "$(uname -s)" in
  MINGW*|MSYS*|CYGWIN*) ;;
  *) die "このインストーラはWindows(Git Bash)専用です。Git for Windows (https://gitforwindows.org/) のGit Bashから実行してください。" ;;
esac

# ---- 2. 前提コマンド確認 ----
command -v git >/dev/null 2>&1 || die "gitが見つかりません。Git for Windows (https://gitforwindows.org/) をインストールしてください。"
command -v curl >/dev/null 2>&1 || die "curlが見つかりません。Git for Windowsに同梱されているはずです。"

PYTHON_BIN=""
for candidate in python python3; do
  if command -v "$candidate" >/dev/null 2>&1; then
    PYTHON_BIN="$candidate"
    break
  fi
done
[ -n "$PYTHON_BIN" ] || die "Pythonが見つかりません。https://www.python.org/downloads/windows/ からPython 3.10以降をインストールしてください(インストール時に「Add python.exe to PATH」にチェック)。"

py_ver=$("$PYTHON_BIN" -c "import sys; print('%d.%d' % sys.version_info[:2])") || die "Pythonのバージョン確認に失敗しました。"
py_major=${py_ver%%.*}
py_minor=${py_ver##*.}
if [ "$py_major" -lt 3 ] || { [ "$py_major" -eq 3 ] && [ "$py_minor" -lt 10 ]; }; then
  die "Python 3.10以降が必要です(検出: $py_ver)。https://www.python.org/downloads/windows/ から新しいバージョンをインストールしてください。"
fi

# ---- 3. リポジトリ取得 ----
if [ -d "$INSTALL_DIR/.git" ]; then
  log "既存インストールを更新します: $INSTALL_DIR"
  git -C "$INSTALL_DIR" pull --ff-only
else
  log "リポジトリを取得します: $INSTALL_DIR"
  git clone --depth 1 -b "$BRANCH" "https://github.com/${REPO}.git" "$INSTALL_DIR"
fi
cd "$INSTALL_DIR"

# ---- 4. Python仮想環境 ----
log "Python仮想環境を準備します"
"$PYTHON_BIN" -m venv .venv
VENV_PY=".venv/Scripts/python.exe"
"$VENV_PY" -m pip install --quiet --upgrade pip
"$VENV_PY" -m pip install --quiet -r requirements.txt

# ---- 5. config.yaml/.env生成 ----
if [ -f config.yaml ]; then
  log "config.yamlは既に存在するため生成をスキップします(既存の設定を保持)"
else
  log "config.yamlを生成します"
  cp config.example.yaml config.yaml
fi
if [ -f .env ]; then
  log ".envは既に存在するため生成をスキップします(既存の設定を保持)"
else
  log ".envを生成します"
  cp .env.example .env
fi

# ---- 6. 起動ラッパー生成 ----
cat > run.sh <<'EOS'
#!/usr/bin/env bash
# agmsg-talk起動用ラッパー。venv内のPythonでmain.pyを実行する。
cd "$(dirname "${BASH_SOURCE[0]}")"
exec ./.venv/Scripts/python.exe main.py --config config.yaml "$@"
EOS
chmod +x run.sh

log "インストール完了: $INSTALL_DIR"
cat <<MSG

次の手順で使い始められます:

  1. $INSTALL_DIR/config.yaml を開き、agmsg.team / agmsg.agent_map を
     自分のagmsgチーム・エージェント名に書き換える
  2. 文字起こし先を whisper セクションに設定する(既定はOpenAI公式APIなので
     $INSTALL_DIR/.env に OPENAI_API_KEY を設定する。README.mdの「whisper設定」参照)
  3. cd "$INSTALL_DIR" && ./run.sh

既定の入力方式はキーボードフック(テンキーのnumpad1/numpad2)です。
HIDゲームパッドやVOICEVOX読み上げなど任意機能の設定はREADME.mdを参照してください。
MSG
