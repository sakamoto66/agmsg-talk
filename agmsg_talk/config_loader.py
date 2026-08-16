"""config.yamlの読み込みと環境変数展開を行うモジュール。

プロジェクトルートに`.env`があれば読み込んだ上で(python-dotenv、.envの値を
シェル側の既存環境変数より優先する)、YAML中の文字列値に含まれる
`${VAR_NAME}`または`${VAR_NAME:-default}`を環境変数で置換する。APIキーなど
の秘匿情報をconfig.yamlに直書きせず.env側に逃がすための仕組み。シェルの
起動プロファイル等で古い値がexportされたままでも、.envを更新すれば
それが優先されるようにするため、override=Trueにしている。
"""

import os
import re
from pathlib import Path

import yaml
from dotenv import load_dotenv

_ENV_VAR_PATTERN = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_]*)(:-([^}]*))?\}")

_DOTENV_PATH = Path(__file__).resolve().parent.parent / ".env"


def load_config(path: str) -> dict:
    load_dotenv(_DOTENV_PATH, override=True)
    with open(path, "r", encoding="utf-8") as f:
        raw = yaml.safe_load(f)
    return _expand(raw)


def _expand(value):
    if isinstance(value, dict):
        return {k: _expand(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_expand(v) for v in value]
    if isinstance(value, str):
        return _expand_str(value)
    return value


def _expand_str(text: str) -> str:
    def repl(match: "re.Match[str]") -> str:
        name, _, default = match.groups()
        if name in os.environ:
            return os.environ[name]
        if default is not None:
            return default
        raise ValueError(
            f"Environment variable {name!r} is not set (referenced as ${{{name}}} in config)"
        )

    return _ENV_VAR_PATTERN.sub(repl, text)
