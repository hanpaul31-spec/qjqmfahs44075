"""바이낸스 USDⓈ-M 선물 연결 (ccxt)."""
from __future__ import annotations

import ccxt

from .config import load_keys


def connect(private: bool = False) -> ccxt.Exchange:
    opts = {"enableRateLimit": True, "options": {"defaultType": "future"}}
    if private:
        opts["apiKey"], opts["secret"] = load_keys()
    ex = ccxt.binanceusdm(opts)
    ex.load_markets()
    return ex


def perpetuals(ex: ccxt.Exchange, quotes: list[str]) -> list[dict]:
    """거래 가능한 모든 무기한 선물 (코인·주식 토큰 등 구분 없이)."""
    out = []
    for m in ex.markets.values():
        if m.get("swap") and m.get("linear") and m.get("active") and m.get("quote") in quotes:
            out.append(m)
    return out
