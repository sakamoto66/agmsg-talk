"""VOICEVOX COREでテキストを音声合成し、PCスピーカーへ再生するモジュール。

agmsgからの受信メッセージを読み上げる用途を想定している。
初期化(モデルロード)は重いため、起動時に一度だけ行い使い回すこと。
"""

import logging
import os
import sys
import wave
from io import BytesIO
from pathlib import Path

import numpy as np
import sounddevice as sd

logger = logging.getLogger(__name__)

_SAMPLE_WIDTH_TO_DTYPE = {1: np.int8, 2: np.int16, 4: np.int32}


class VoicevoxTts:
    def __init__(self, core_dir: str, style_id: int, vvm_file: str):
        core_path = Path(core_dir).resolve()
        onnxruntime_dir = core_path / "onnxruntime" / "lib"
        additional_libs_dir = core_path / "additional_libraries"
        dict_dir = core_path / "dict" / "open_jtalk_dic_utf_8-1.11"
        vvm_path = core_path / "models" / "vvms" / vvm_file

        if sys.platform == "win32":
            # CUDA実行プロバイダ(providers_cuda.dll)が依存するcudnn/cublas等のDLLは
            # onnxruntimeのlib/とは別ディレクトリ(additional_libraries/)にあるため、
            # DLL検索パスへ明示的に追加しておく(無ければCPU実行にフォールバックする)。
            for d in (onnxruntime_dir, additional_libs_dir):
                if d.is_dir():
                    os.add_dll_directory(str(d))

        from voicevox_core.blocking import Onnxruntime, OpenJtalk, Synthesizer, VoiceModelFile

        onnxruntime_lib = onnxruntime_dir / Onnxruntime.LIB_RECOMMENDED_VERSIONED_FILENAME
        ort = Onnxruntime.load_once(filename=str(onnxruntime_lib))
        open_jtalk = OpenJtalk(str(dict_dir))
        self._synthesizer = Synthesizer(ort, open_jtalk)

        with VoiceModelFile.open(str(vvm_path)) as model:
            self._synthesizer.load_voice_model(model)

        self._style_id = style_id
        logger.info("VOICEVOX CORE initialized (style_id=%d, vvm=%s)", style_id, vvm_file)

    def speak(self, text: str) -> None:
        """textを音声合成し、再生完了までブロックする。

        合成・再生とも重い/ブロッキングな処理なので、呼び出し元で
        asyncio.to_thread等を使うこと。
        """
        wav_bytes = self._synthesizer.tts(text, self._style_id)
        with wave.open(BytesIO(wav_bytes), "rb") as wf:
            channels = wf.getnchannels()
            sample_width = wf.getsampwidth()
            sample_rate = wf.getframerate()
            frames = wf.readframes(wf.getnframes())

        dtype = _SAMPLE_WIDTH_TO_DTYPE.get(sample_width)
        if dtype is None:
            raise ValueError(f"Unsupported WAV sample width: {sample_width}")
        data = np.frombuffer(frames, dtype=dtype)
        if channels > 1:
            data = data.reshape(-1, channels)

        sd.play(data, sample_rate)
        sd.wait()
