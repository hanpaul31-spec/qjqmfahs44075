"""③ 변동성 수축 후 돌파 (4시간 봉) + ATR 트레일링 손절.
- 수축: 볼린저 밴드 폭(20봉, 2σ)의 최근 120봉 백분위가 q 이하인 봉이 직전 6봉 안에 있었다.
- 롱: 수축 뒤 종가 > 직전 20봉 최고가 / 숏: 종가 < 직전 20봉 최저가
- 최초 손절 = 진입가 ∓ k × ATR(14), 이후 (진입 뒤 최고가 − k × ATR) 로 따라 올린다. 익절 없음.
주의: 트레일링은 research 시뮬레이터만 지원한다. 실전 실행기(executor)는 아직 최초 손절만 건다.
"""
from __future__ import annotations

import pandas as pd

from ..indicators import atr
from .base import Signal, Strategy


class SqueezeBreakout(Strategy):
    name = "squeeze_breakout"
    trailing = True

    def __init__(self, q=0.2, k=3.0, breakout_lookback=20, bb_period=20, rank_window=120,
                 squeeze_recent=6, atr_period=14):
        self.q, self.k = float(q), float(k)
        self.n, self.bb, self.win = int(breakout_lookback), int(bb_period), int(rank_window)
        self.recent, self.atr_period = int(squeeze_recent), int(atr_period)
        self.warmup = self.bb + self.win + self.recent + 2

    def prepare(self, df: pd.DataFrame) -> pd.DataFrame:
        out = df.copy()
        c = out["close"]
        mid, sd = c.rolling(self.bb).mean(), c.rolling(self.bb).std()
        out["bbw"] = 4 * sd / mid
        out["bbw_pct"] = out["bbw"].rolling(self.win).rank(pct=True)
        out["squeezed"] = out["bbw_pct"].shift(1).rolling(self.recent).min() <= self.q
        out["atr"] = atr(out, self.atr_period)
        out["hh"] = out["high"].shift(1).rolling(self.n).max()
        out["ll"] = out["low"].shift(1).rolling(self.n).min()
        return out

    def signal_from_row(self, r) -> Signal | None:
        if not r.squeezed or pd.isna(r.hh) or pd.isna(r.atr) or r.atr <= 0:
            return None
        if r.close > r.hh:
            return Signal("long", r.close, r.close - self.k * r.atr, None, "수축 후 상단 돌파")
        if r.close < r.ll:
            return Signal("short", r.close, r.close + self.k * r.atr, None, "수축 후 하단 이탈")
        return None

    def trail_stop(self, r, side, stop, best):
        if pd.isna(r.atr):
            return stop
        return best - self.k * r.atr if side == "long" else best + self.k * r.atr

    def signal(self, df: pd.DataFrame) -> Signal | None:
        if len(df) < self.warmup:
            return None
        return self.signal_from_row(self.prepare(df).iloc[-1])
