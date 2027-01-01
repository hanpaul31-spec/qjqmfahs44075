"""거래 대상 종목 고르기: 전체 무기한 선물 중 거래대금 기준 통과 종목."""
from __future__ import annotations

from .exchange import perpetuals


def select(ex, cfg: dict) -> list[str]:
    u = cfg["universe"]
    markets = perpetuals(ex, cfg["exchange"]["quotes"])
    syms = [m["symbol"] for m in markets if m["symbol"] not in set(u.get("exclude", []))]
    tickers = ex.fetch_tickers(syms)
    vol = {s: (tickers.get(s) or {}).get("quoteVolume") or 0 for s in syms}
    keep = [s for s in syms if vol[s] >= u["min_quote_volume_24h"]]
    return sorted(keep, key=lambda s: -vol[s])
