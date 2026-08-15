"""whisper-cliを使ってPCM音声データを日本語文字起こしするモジュール。"""

import datetime
import subprocess
import tempfile
import wave
from pathlib import Path

SAMPLE_RATE = 16000
SAMPLE_WIDTH = 2  # 16bit
CHANNELS = 1

# whisperは1〜2秒未満の短い音声だと文脈不足でハルシネーション(無関係な単語)を
# 出しやすいため、前後に無音を足して実効的な長さを稼ぐ。
PAD_SECONDS = 0.5
PAD_BYTES = int(SAMPLE_RATE * PAD_SECONDS) * SAMPLE_WIDTH


def transcribe(
    pcm_bytes: bytes,
    cli_path: str,
    model_path: str,
    language: str,
    debug_wav_dir: str | None = None,
) -> str | None:
    """PCMバイト列をwhisper-cliに渡して文字起こしする。結果が空/空白のみならNoneを返す。"""
    if debug_wav_dir:
        debug_dir = Path(debug_wav_dir)
        debug_dir.mkdir(parents=True, exist_ok=True)
        timestamp = datetime.datetime.now().strftime("%Y%m%d_%H%M%S_%f")
        _write_wav(debug_dir / f"{timestamp}.wav", pcm_bytes)

    padded_pcm = (b"\x00" * PAD_BYTES) + pcm_bytes + (b"\x00" * PAD_BYTES)

    with tempfile.TemporaryDirectory(prefix="m5whisper_") as tmpdir:
        wav_path = Path(tmpdir) / "input.wav"
        out_base = Path(tmpdir) / "output"

        _write_wav(wav_path, padded_pcm)

        result = subprocess.run(
            [
                cli_path,
                "-m", model_path,
                "-l", language,
                "-nt",
                "-np",
                "-otxt",
                "-of", str(out_base),
                "-f", str(wav_path),
            ],
            capture_output=True,
            encoding="utf-8",
            errors="replace",
        )
        if result.returncode != 0:
            raise RuntimeError(f"whisper-cli failed (exit {result.returncode}): {result.stderr}")

        txt_path = out_base.with_suffix(".txt")
        if not txt_path.exists():
            return None

        text = txt_path.read_text(encoding="utf-8").strip()
        return text or None


def _write_wav(path: Path, pcm_bytes: bytes) -> None:
    with wave.open(str(path), "wb") as wf:
        wf.setnchannels(CHANNELS)
        wf.setsampwidth(SAMPLE_WIDTH)
        wf.setframerate(SAMPLE_RATE)
        wf.writeframes(pcm_bytes)
