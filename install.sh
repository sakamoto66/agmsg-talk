#!/usr/bin/env bash
# agmsg-talk インストーラ。
#
#   curl -fsSL https://raw.githubusercontent.com/sakamoto66/agmsg-talk/main/install.sh | bash
#
# Windows専用(Git Bash上での実行を想定)。gamepad_receiver.py/keyboard_hook.pyが
# ctypesでWin32 API(Raw Input/WH_KEYBOARD_LL)を直接叩くため、他OSでは動作しない。
set -euo pipefail

REPO="sakamoto66/agmsg-talk"
BRANCH="main"
INSTALL_DIR="${AGMSG_TALK_HOME:-$HOME/agmsg-talk}"
WHISPER_MODEL="${AGMSG_TALK_WHISPER_MODEL:-small}"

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

# ---- 5. whisper.cpp(CPU版)取得 ----
TOOLS_DIR="tools/whisper-bin-x64"
if [ -d "$TOOLS_DIR" ] && [ -n "$(find "$TOOLS_DIR" -iname 'whisper-cli.exe' -print -quit)" ]; then
  log "whisper.cppは既にインストール済みです: $TOOLS_DIR"
else
  log "whisper.cpp(CPU版)の最新リリースを取得します"
  api_json=$(curl -fsSL "https://api.github.com/repos/ggml-org/whisper.cpp/releases/latest") \
    || die "whisper.cppのリリース情報取得に失敗しました。"
  whisper_zip_url=$(printf '%s' "$api_json" \
    | grep -o '"browser_download_url": *"[^"]*whisper-bin-x64\.zip"' \
    | head -n1 | sed -E 's/.*"(https:[^"]+)"/\1/')
  [ -n "$whisper_zip_url" ] || die "whisper-bin-x64.zipのダウンロードURLが見つかりませんでした。https://github.com/ggml-org/whisper.cpp/releases から手動で取得し、config.yamlのwhisper.cli_path/server_pathを設定してください。"

  mkdir -p "$TOOLS_DIR"
  zip_path="$(pwd)/tools/whisper-bin-x64.zip"
  curl -fsSL -o "$zip_path" "$whisper_zip_url" || die "whisper.cppのダウンロードに失敗しました。"
  powershell.exe -NoProfile -Command \
    "Expand-Archive -Path '$(cygpath -w "$zip_path")' -DestinationPath '$(cygpath -w "$(pwd)/$TOOLS_DIR")' -Force" \
    || die "whisper.cppの展開に失敗しました。"
  rm -f "$zip_path"
fi

WHISPER_CLI=$(find "$TOOLS_DIR" -iname 'whisper-cli.exe' -print -quit)
WHISPER_SERVER=$(find "$TOOLS_DIR" -iname 'whisper-server.exe' -print -quit)
[ -n "$WHISPER_CLI" ] && [ -n "$WHISPER_SERVER" ] || die "whisper-cli.exe/whisper-server.exeが見つかりません。$TOOLS_DIR の中身を確認してください。"

# ---- 6. whisperモデル取得 ----
mkdir -p models
MODEL_PATH="models/ggml-${WHISPER_MODEL}.bin"
if [ -f "$MODEL_PATH" ]; then
  log "whisperモデルは既にダウンロード済みです: $MODEL_PATH"
else
  log "whisperモデル(${WHISPER_MODEL})をダウンロードします(数百MBあるため時間がかかります)"
  curl -fsSL -o "$MODEL_PATH" \
    "https://huggingface.co/ggerganov/whisper.cpp/resolve/main/ggml-${WHISPER_MODEL}.bin" \
    || die "whisperモデルのダウンロードに失敗しました。"
fi

# ---- 7. config.yaml生成 ----
if [ -f config.yaml ]; then
  log "config.yamlは既に存在するため生成をスキップします(既存の設定を保持)"
else
  log "config.yamlを生成します"
  cp config.example.yaml config.yaml
  cli_win=$(cygpath -m "$(pwd)/$WHISPER_CLI")
  server_win=$(cygpath -m "$(pwd)/$WHISPER_SERVER")
  model_win=$(cygpath -m "$(pwd)/$MODEL_PATH")
  sed -i -E \
    -e "s|^(\s*cli_path:).*|\1 \"${cli_win}\"|" \
    -e "s|^(\s*server_path:).*|\1 \"${server_win}\"|" \
    -e "s|^(\s*model_path:).*|\1 \"${model_win}\"|" \
    config.yaml
fi

# ---- 8. 起動ラッパー生成 ----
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
  2. cd "$INSTALL_DIR" && ./run.sh

既定の入力方式はキーボードフック(テンキーのnumpad1/numpad2)です。
HIDゲームパッドやVOICEVOX読み上げなど任意機能の設定はREADME.mdを参照してください。
MSG
