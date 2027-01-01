"""① 일봉 추세 추종: N일 돌파 진입 + ATR 샹들리에 트레일링 손절 (익절 없음, 추세가 끝날 때까지 보유).
- 롱: 종가 > 직전 N일 최고가 / 숏: 종가 < 직전 N일 최저가
- 최초 손절 = 진입가 ∓ k × ATR(20), 이후 손절 = (진입 뒤 최고가 − k × ATR) 로 따라 올린다(숏은 반대).
- 일봉(1d) 전용. 비용 비중을 줄이려고 손절 폭을 넓게(일봉 ATR) 잡고 거래 빈도를 낮춘다.
주의: 트레일링은 research 시뮬레이터와 portfolio 백테스트기만 지원한다. 실전 실행기(executor)는 아직 최초 손절만 건다.
"""
from __future__ import annotations

import pandas as pd

from ..indicators import atr
from .base import Signal, Strategy


class DailyTrend(Strategy):
    name = "daily_trend"
    trailing = True

    def __init__(self, breakout_days=55, atr_period=20, k=3.0):
        self.n, self.atr_period, self.k = int(breakout_days), int(atr_period), float(k)
        self.warmup = max(self.n, self.atr_period) + 2

    def prepare(self, df: pd.DataFrame) -> pd.DataFrame:
        out = df.copy()
        out["atr"] = atr(out, self.atr_period)
        out["hh"] = out["high"].shift(1).rolling(self.n).max()
        out["ll"] = out["low"].shift(1).rolling(self.n).min()
        return out

    def signal_from_row(self, r) -> Signal | None:
        if pd.isna(r.hh) or pd.isna(r.atr) or r.atr <= 0:
            return None
        if r.close > r.hh:
            return Signal("long", r.close, r.close - self.k * r.atr, None, f"{self.n}일 고점 돌파")
        if r.close < r.ll:
            return Signal("short", r.close, r.close + self.k * r.atr, None, f"{self.n}일 저점 이탈")
        return None

    def trail_stop(self, r, side, stop, best):
        if pd.isna(r.atr):
            return stop
        return best - self.k * r.atr if side == "long" else best + self.k * r.atr

    def signal(self, df: pd.DataFrame) -> Signal | None:
        if len(df) < self.warmup:
            return None
        return self.signal_from_row(self.prepare(df).iloc[-1])
