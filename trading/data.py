"""봉 데이터 받기 + CSV 캐시."""
from __future__ import annotations

import time

import pandas as pd

from .config import DATA_DIR

COLS = ["ts", "open", "high", "low", "close", "volume"]


def fetch_ohlcv(ex, symbol: str, timeframe: str, bars: int, closed_only: bool = True) -> pd.DataFrame:
    tf_ms = ex.parse_timeframe(timeframe) * 1000
    since = ex.milliseconds() - tf_ms * (bars + 1)
    rows: list = []
    while len(rows) < bars + 1:
        batch = ex.fetch_ohlcv(symbol, timeframe, since=since, limit=1500)
        if not batch:
            break
        rows += batch
        since = batch[-1][0] + tf_ms
        if len(batch) < 1500:
            break
        time.sleep(ex.rateLimit / 1000)
    df = pd.DataFrame(rows, columns=COLS).drop_duplicates("ts").set_index("ts")
    if closed_only and len(df):
        now = ex.milliseconds()
        df = df[df.index + tf_ms <= now]          # 아직 안 닫힌 봉 제거 (미래 정보 방지)
    return df.tail(bars)


def cached(ex, symbol: str, timeframe: str, bars: int) -> pd.DataFrame:
    path = DATA_DIR / "ohlcv" / f"{symbol.replace('/', '_').replace(':', '-')}_{timeframe}.csv"
    if path.exists() and time.time() - path.stat().st_mtime < 3600:
        return pd.read_csv(path, index_col="ts")
    df = fetch_ohlcv(ex, symbol, timeframe, bars)
    path.parent.mkdir(parents=True, exist_ok=True)
    df.to_csv(path)
    return df
