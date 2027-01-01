"""⑥ 신규 상장 초기 모멘텀 (4시간 봉): 상장 직후 R 봉의 가격 범위를 돌파한 쪽으로 따라간다 + ATR 트레일링.
- 기준: df 의 첫 봉 = 상장 첫 봉. **신규 상장 종목만 넣어야 한다**(research.listing_universe 가 고른다).
- 초기 범위 = 첫 봉 시각부터 R × 4시간 안 봉들의 최고가·최저가.
- 진입 창: 범위가 끝난 뒤 ~ 상장 뒤 max_age_days 일 안.
- 롱: 종가가 범위 최고가를 **처음 넘는 봉**(직전 종가 ≤ 최고가) / 숏: 종가가 범위 최저가를 처음 밑도는 봉.
- 유동성: 최근 6봉(24시간) 거래대금 합 ≥ min_qv_24h.
- 최초 손절 = 진입가 ∓ k × ATR(14), 이후 트레일링(진입 뒤 최고가 − k × ATR). 익절 없음.
근거: 신규 상장 종목은 가격 발견 단계라 관심·물량(에어드랍·언락) 때문에 한쪽으로 크게 움직이는 일이 잦다.
방향을 미리 정하지 않고, 초기 범위를 벗어난 쪽을 따른다.
"""
from __future__ import annotations

import numpy as np
import pandas as pd

from ..indicators import atr
from .base import Signal, Strategy

H4_MS = 4 * 3_600_000
DAY_MS = 86_400_000


class ListingMomentum(Strategy):
    name = "listing_momentum"
    trailing = True

    def __init__(self, range_bars=12, k=3.0, max_age_days=30, atr_period=14, min_qv_24h=5_000_000):
        self.r, self.k, self.age = int(range_bars), float(k), float(max_age_days)
        self.atr_period, self.min_qv = int(atr_period), float(min_qv_24h)
        self.warmup = self.r

    def prepare(self, df: pd.DataFrame) -> pd.DataFrame:
        out = df.copy()
        ts = out.index.to_numpy(np.int64)
        t0 = ts[0] if len(ts) else 0
        in_range = ts < t0 + self.r * H4_MS
        rh = out["high"][in_range].max() if in_range.any() else np.nan
        rl = out["low"][in_range].min() if in_range.any() else np.nan
        out["rh"], out["rl"] = rh, rl
        out["window"] = (~in_range) & (ts < t0 + self.age * DAY_MS)
        out["prev_close"] = out["close"].shift(1)
        out["qv24"] = out["quote_volume"].rolling(6).sum()
        out["atr"] = atr(out, self.atr_period)
        return out

    def signal_from_row(self, r) -> Signal | None:
        if not r.window or pd.isna(r.rh) or pd.isna(r.prev_close) or pd.isna(r.atr) or r.atr <= 0:
            return None
        if pd.isna(r.qv24) or r.qv24 < self.min_qv:
            return None
        if r.close > r.rh >= r.prev_close:
            return Signal("long", r.close, r.close - self.k * r.atr, None, f"상장 초기 {self.r}봉 범위 상단 돌파")
        if r.close < r.rl <= r.prev_close:
            return Signal("short", r.close, r.close + self.k * r.atr, None, f"상장 초기 {self.r}봉 범위 하단 이탈")
        return None

    def trail_stop(self, r, side, stop, best):
        if pd.isna(r.atr):
            return stop
        return best - self.k * r.atr if side == "long" else best + self.k * r.atr

    def signal(self, df: pd.DataFrame) -> Signal | None:
        if len(df) <= self.warmup:
            return None
        return self.signal_from_row(self.prepare(df).iloc[-1])
