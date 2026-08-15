"""whisper-server.exeをサブプロセスとして起動・停止するモジュール。

whisper-cliは呼び出しごとにモデルをロードし直すため遅い。whisper-serverは
起動時に一度だけモデルをロードし、以降はHTTP経由で文字起こしできるため高速。
"""

import logging
import subprocess
import time
import urllib.error
import urllib.request

logger = logging.getLogger(__name__)

READY_TIMEOUT_SECONDS = 60
READY_POLL_INTERVAL_SECONDS = 0.5


class WhisperServerManager:
    def __init__(self, server_path: str, model_path: str, language: str, host: str, port: int):
        self._server_path = server_path
        self._model_path = model_path
        self._language = language
        self._host = host
        self._port = port
        self._process: subprocess.Popen | None = None

    @property
    def base_url(self) -> str:
        return f"http://{self._host}:{self._port}"

    def start(self) -> None:
        """whisper-serverを起動し、モデルロード完了(応答可能)まで待つ。"""
        args = [
            self._server_path,
            "-m", self._model_path,
            "-l", self._language,
            "--host", self._host,
            "--port", str(self._port),
        ]
        logger.info("Starting whisper-server: %s", " ".join(args))
        self._process = subprocess.Popen(
            args,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        self._wait_until_ready()

    def _wait_until_ready(self) -> None:
        deadline = time.monotonic() + READY_TIMEOUT_SECONDS
        while time.monotonic() < deadline:
            if self._process.poll() is not None:
                raise RuntimeError(f"whisper-server exited early (code {self._process.returncode})")
            try:
                with urllib.request.urlopen(self.base_url, timeout=2) as resp:
                    if resp.status == 200:
                        logger.info("whisper-server is ready at %s", self.base_url)
                        return
            except (urllib.error.URLError, ConnectionError, TimeoutError, OSError):
                pass
            time.sleep(READY_POLL_INTERVAL_SECONDS)
        raise RuntimeError("whisper-server did not become ready in time")

    def stop(self) -> None:
        if self._process is None:
            return
        logger.info("Stopping whisper-server")
        self._process.terminate()
        try:
            self._process.wait(timeout=5)
        except subprocess.TimeoutExpired:
            self._process.kill()
            self._process.wait()
        self._process = None
