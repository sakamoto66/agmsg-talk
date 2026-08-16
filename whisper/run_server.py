"""whisper.cpp(examples/server)のwhisper-server.exeを起動する独立スクリプト。

agmsg-talk本体(main.py)とは独立して動作する。起動後は agmsg-talk側の
config.yamlで以下のように設定すれば接続できる:

    whisper:
      api_style: "whispercpp"
      url: "http://<host>:<port>"

使い方:
    python whisper/run_server.py --config whisper/config.yaml
"""

import argparse
import logging
import subprocess
import time
import urllib.error
import urllib.request
from pathlib import Path

import yaml

logger = logging.getLogger(__name__)

READY_TIMEOUT_SECONDS = 60
READY_POLL_INTERVAL_SECONDS = 0.5


def load_config(path: str) -> dict:
    with open(path, "r", encoding="utf-8") as f:
        return yaml.safe_load(f)


def wait_until_ready(process: subprocess.Popen, base_url: str) -> None:
    deadline = time.monotonic() + READY_TIMEOUT_SECONDS
    while time.monotonic() < deadline:
        if process.poll() is not None:
            raise RuntimeError(f"whisper-server exited early (code {process.returncode})")
        try:
            with urllib.request.urlopen(base_url, timeout=2) as resp:
                if resp.status == 200:
                    return
        except (urllib.error.URLError, ConnectionError, TimeoutError, OSError):
            pass
        time.sleep(READY_POLL_INTERVAL_SECONDS)
    raise RuntimeError("whisper-server did not become ready in time")


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--config", default=str(Path(__file__).parent / "config.yaml"))
    args = parser.parse_args()

    config = load_config(args.config)
    host = config.get("host", "127.0.0.1")
    port = config.get("port", 8090)
    base_url = f"http://{host}:{port}"

    cmd = [
        config["server_path"],
        "-m", config["model_path"],
        "-l", config.get("language", "ja"),
        "--host", host,
        "--port", str(port),
    ]
    logger.info("Starting whisper-server: %s", " ".join(cmd))
    process = subprocess.Popen(cmd)

    try:
        wait_until_ready(process, base_url)
    except RuntimeError:
        process.kill()
        process.wait()
        raise

    logger.info("whisper-server is ready at %s (agmsg-talk側は api_style: \"whispercpp\" / url: \"%s\" を設定)", base_url, base_url)
    logger.info("Ctrl+Cで終了します")

    try:
        process.wait()
    except KeyboardInterrupt:
        logger.info("Stopping whisper-server")
        process.terminate()
        try:
            process.wait(timeout=5)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait()


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
    main()
