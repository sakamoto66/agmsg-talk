"""OpenAI TTS API(またはOpenAI互換API)でテキストを音声合成し、PCスピーカーへ
再生するモジュール。

agmsgからの受信メッセージを読み上げる用途を想定している。voicevox_tts.pyと
同じspeak(text, from_agent)インターフェースを提供する。
"""

import logging

import numpy as np
import sounddevice as sd
from openai import OpenAI

logger = logging.getLogger(__name__)

# response_format="pcm"で返る生PCMの仕様(OpenAI TTS APIの仕様として固定。
# ヘッダなしの16bit符号付きリトルエンディアン、24kHz、モノラル)。
SAMPLE_RATE = 24000
DTYPE = np.int16


class OpenAiTts:
    def __init__(
        self,
        model: str,
        voice: str,
        apikey: "str | None" = None,
        base_url: "str | None" = None,
        agent_overrides: "dict | None" = None,
    ):
        """agent_overrides: {エージェント名: {"voice": str, "model": str} | False}。

        エージェント別に読み上げ音声を変えたい場合の上書き設定(openai_tts.agents)。
        値をFalseにすると、そのエージェントからの受信メッセージはspeak()呼び出し時に
        読み上げをスキップする(明示的にOFF、voicevox_tts.pyと同じ挙動)。未指定の
        エージェントはmodel/voice(既定)で読み上げる。
        """
        # 認証不要なセルフホストサーバでもOpenAIクライアントが空文字キーを拒否するため、
        # 未設定時はダミー値を渡す(transcribe.pyと同じ扱い)。
        self._client = OpenAI(base_url=base_url, api_key=apikey or "not-needed")
        self._default_model = model
        self._default_voice = voice
        self._agent_override: dict[str, "dict | None"] = {
            name: (None if override is False else override)
            for name, override in (agent_overrides or {}).items()
        }

        logger.info(
            "OpenAI TTS initialized (default model=%s, voice=%s, agent_overrides=%s)",
            model, voice, agent_overrides or {},
        )

    def speak(self, text: str, from_agent: "str | None" = None) -> None:
        """textを音声合成し、再生完了までブロックする。

        from_agentがopenai_tts.agentsでFalseに設定されたエージェント名の場合、
        何もせず即座に返る(明示的にOFF)。

        合成・再生とも重い/ブロッキングな処理なので、呼び出し元で
        asyncio.to_thread等を使うこと。
        """
        if from_agent in self._agent_override and self._agent_override[from_agent] is None:
            logger.info("Skipping speech for agent=%s (openai tts explicitly disabled)", from_agent)
            return

        override = self._agent_override.get(from_agent) or {}
        model = override.get("model", self._default_model)
        voice = override.get("voice", self._default_voice)

        response = self._client.audio.speech.create(
            model=model,
            voice=voice,
            input=text,
            response_format="pcm",
        )
        data = np.frombuffer(response.content, dtype=DTYPE)

        sd.play(data, SAMPLE_RATE)
        sd.wait()
