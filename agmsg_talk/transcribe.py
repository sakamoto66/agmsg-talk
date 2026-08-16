"""PCM音声データを文字起こしするモジュール。

2つのAPIスタイルに対応する:

- "openai": OpenAI公式API、またはOpenAI互換API(base_urlを差し替え可能)。
  openaiライブラリ経由でclient.audio.transcriptions.create()を呼ぶ。
- "whispercpp": 別途起動したwhisper.cpp server(examples/server)のネイティブ
  HTTPエンドポイント(/inference)を直に叩く。認証機構は無いためapikeyは
  基本使わない(独自にリバースプロキシ等で認証を挟んでいる場合のみ有効)。
"""

import datetime
import tempfile
import wave
from pathlib import Path

import requests
from openai import OpenAI

SAMPLE_RATE = 16000
SAMPLE_WIDTH = 2  # 16bit
CHANNELS = 1

# whisperは1〜2秒未満の短い音声だと文脈不足でハルシネーション(無関係な単語)を
# 出しやすいため、前後に無音を足して実効的な長さを稼ぐ。
PAD_SECONDS = 0.5
PAD_BYTES = int(SAMPLE_RATE * PAD_SECONDS) * SAMPLE_WIDTH

REQUEST_TIMEOUT_SECONDS = 120

# ハルシネーション文言の前後にwhisperが付けがちな句読点・空白。判定時に
# 正規化のため取り除く(言語非依存になるようASCII/全角の代表的なものだけ)。
_STRIP_CHARS = "。、！？!?. 　\n\r\t"


def _is_hallucination(text: str, hallucination_phrases: "list[str] | None") -> bool:
    if not hallucination_phrases:
        return False
    normalized = text.strip(_STRIP_CHARS)
    return normalized in hallucination_phrases


def transcribe(
    pcm_bytes: bytes,
    api_style: str,
    url: str | None,
    model: str,
    language: str,
    debug_wav_dir: str | None = None,
    apikey: str | None = None,
    hallucination_phrases: "list[str] | None" = None,
) -> str | None:
    """PCMバイト列を文字起こしする。

    結果が空/空白のみ、またはhallucination_phrasesのいずれか(前後の句読点・
    空白は無視して完全一致)と判定された場合はNoneを返す。無音/環境音のみの
    区間をwhisperに投げた際、実際には何も話されていないのに出力されがちな
    定型文をconfig.yaml(whisper.hallucination_phrases)側で言語問わず
    登録できるようにするための仕組み。

    api_styleが"whispercpp"ならurlは必須(別途起動したwhisper.cpp serverの
    ベースURL、例: http://127.0.0.1:8090)。"openai"ならurlはOpenAI互換APIの
    base_url(/v1まで含める)で、省略/Noneなら公式OpenAI API
    (https://api.openai.com/v1)に接続する。
    """
    _save_debug_wav(debug_wav_dir, pcm_bytes)
    padded_pcm = _pad(pcm_bytes)

    with tempfile.TemporaryDirectory(prefix="agmsg-talk_") as tmpdir:
        wav_path = Path(tmpdir) / "input.wav"
        _write_wav(wav_path, padded_pcm)

        if api_style == "whispercpp":
            if not url:
                raise ValueError('whisper.url is required when api_style is "whispercpp"')
            text = _transcribe_whispercpp(wav_path, url, language, apikey)
        else:
            text = _transcribe_openai(wav_path, url, model, language, apikey)

    if not text or _is_hallucination(text, hallucination_phrases):
        return None
    return text


def _transcribe_openai(
    wav_path: Path, url: str | None, model: str, language: str, apikey: str | None
) -> str:
    # 認証不要なセルフホストサーバでもOpenAIクライアントが空文字キーを拒否するため、
    # 未設定時はダミー値を渡す。
    client = OpenAI(base_url=url, api_key=apikey or "not-needed", timeout=REQUEST_TIMEOUT_SECONDS)

    with open(wav_path, "rb") as f:
        response = client.audio.transcriptions.create(
            model=model,
            file=f,
            language=language,
            response_format="text",
        )

    return str(response).strip()


def _transcribe_whispercpp(wav_path: Path, url: str, language: str, apikey: str | None) -> str:
    headers = {"Authorization": f"Bearer {apikey}"} if apikey else None

    with open(wav_path, "rb") as f:
        response = requests.post(
            f"{url}/inference",
            files={"file": ("input.wav", f, "audio/wav")},
            data={
                "language": language,
                "response_format": "text",
                "no_timestamps": "true",
            },
            headers=headers,
            timeout=REQUEST_TIMEOUT_SECONDS,
        )
    response.raise_for_status()

    return response.text.strip()


def _pad(pcm_bytes: bytes) -> bytes:
    return (b"\x00" * PAD_BYTES) + pcm_bytes + (b"\x00" * PAD_BYTES)


def _save_debug_wav(debug_wav_dir: str | None, pcm_bytes: bytes) -> None:
    if not debug_wav_dir:
        return
    debug_dir = Path(debug_wav_dir)
    debug_dir.mkdir(parents=True, exist_ok=True)
    timestamp = datetime.datetime.now().strftime("%Y%m%d_%H%M%S_%f")
    _write_wav(debug_dir / f"{timestamp}.wav", pcm_bytes)


def _write_wav(path: Path, pcm_bytes: bytes) -> None:
    with wave.open(str(path), "wb") as wf:
        wf.setnchannels(CHANNELS)
        wf.setsampwidth(SAMPLE_WIDTH)
        wf.setframerate(SAMPLE_RATE)
        wf.writeframes(pcm_bytes)
