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
    def __init__(self, core_dir: str, style_id: int, vvm_file: str, agent_overrides: "dict | None" = None):
        """agent_overrides: {エージェント名: {"style_id": int, "vvm_file": str} | False}。

        エージェント別に読み上げ音声を変えたい場合の上書き設定(voicevox.agents)。
        値をFalseにすると、そのエージェントからの受信メッセージはspeak()呼び出し時に
        読み上げをスキップする(明示的にOFF)。未指定のエージェントはstyle_id/vvm_file
        (既定)で読み上げる。overrideで参照される全vvm_fileは起動時にまとめてロードする。
        """
        core_path = Path(core_dir).resolve()
        onnxruntime_dir = core_path / "onnxruntime" / "lib"
        additional_libs_dir = core_path / "additional_libraries"
        dict_dir = core_path / "dict" / "open_jtalk_dic_utf_8-1.11"
        models_dir = core_path / "models" / "vvms"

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

        self._default_style_id = style_id
        # エージェント名 -> style_id(intならその声、Noneなら明示的にOFF=読み上げない)。
        self._agent_style_id: dict[str, int | None] = {}

        vvm_files = {vvm_file}
        for name, override in (agent_overrides or {}).items():
            if override is False:
                self._agent_style_id[name] = None
            else:
                vvm_files.add(override.get("vvm_file", vvm_file))

        for vf in vvm_files:
            with VoiceModelFile.open(str(models_dir / vf)) as model:
                self._synthesizer.load_voice_model(model)

        for name, override in (agent_overrides or {}).items():
            if override is not False:
                self._agent_style_id[name] = override.get("style_id", style_id)

        logger.info(
            "VOICEVOX CORE initialized (default style_id=%d, vvm=%s, agent_overrides=%s)",
            style_id, vvm_file, agent_overrides or {},
        )

    def speak(self, text: str, from_agent: "str | None" = None) -> None:
        """textを音声合成し、再生完了までブロックする。

        from_agentがvoicevox.agentsでFalseに設定されたエージェント名の場合、
        何もせず即座に返る(明示的にOFF)。

        合成・再生とも重い/ブロッキングな処理なので、呼び出し元で
        asyncio.to_thread等を使うこと。
        """
        style_id = self._agent_style_id.get(from_agent, self._default_style_id)
        if style_id is None:
            logger.info("Skipping speech for agent=%s (voicevox explicitly disabled)", from_agent)
            return

        wav_bytes = self._synthesizer.tts(text, style_id)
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
