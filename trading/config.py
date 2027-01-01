"""설정 파일(config/config.yaml)과 비밀키(.env)를 읽는다."""
from __future__ import annotations

import os
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent.parent
CONFIG_PATH = ROOT / "config" / "config.yaml"
DATA_DIR = ROOT / "data"
LOG_DIR = ROOT / "logs"
STOP_FILE = ROOT / "STOP"


def load_config(path: Path | str = CONFIG_PATH) -> dict:
    with open(path, encoding="utf-8") as f:
        return yaml.safe_load(f)


def load_keys() -> tuple[str, str]:
    """.env 에서 API 키를 읽는다. 키 값은 절대 출력하거나 기록하지 않는다."""
    try:
        from dotenv import load_dotenv

        load_dotenv(ROOT / ".env")
    except ImportError:
        pass
    key = os.environ.get("BINANCE_API_KEY", "")
    secret = os.environ.get("BINANCE_API_SECRET", "")
    if not key or not secret:
        raise RuntimeError(
            "BINANCE_API_KEY / BINANCE_API_SECRET 가 없습니다. .env.example 을 .env 로 복사해 값을 넣으세요."
        )
    return key, secret
