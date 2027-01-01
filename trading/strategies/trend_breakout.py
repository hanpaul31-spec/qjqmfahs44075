"""기본 전략: 추세 방향 돌파 + ATR 손절.
- 롱: EMA(빠른) > EMA(느린) 이고 종가가 직전 N봉 최고가를 넘음
- 숏: EMA(빠른) < EMA(느린) 이고 종가가 직전 N봉 최저가를 깨뜨림
- 손절 = 진입가 ∓ stop_atr × ATR, 익절 = 진입가 ± take_profit_atr × ATR
예시(기준) 전략이다. 수익을 보장하지 않으며, 회사 규칙상 백테스트 기준 통과 후 사용한다.
"""
from __future__ import annotations

import pandas as pd

from ..indicators import atr, ema
from .base import Signal, Strategy


class TrendBreakout(Strategy):
    name = "trend_breakout"

    def __init__(self, ema_fast=50, ema_slow=200, breakout_lookback=20, atr_period=14,
                 stop_atr=2.0, take_profit_atr=4.0):
        self.ema_fast, self.ema_slow = ema_fast, ema_slow
        self.lookback, self.atr_period = breakout_lookback, atr_period
        self.stop_atr, self.tp_atr = stop_atr, take_profit_atr
        self.warmup = max(ema_slow, breakout_lookback, atr_period) + 2

    def prepare(self, df: pd.DataFrame) -> pd.DataFrame:
        out = df.copy()
        out["ema_f"] = ema(out["close"], self.ema_fast)
        out["ema_s"] = ema(out["close"], self.ema_slow)
        out["atr"] = atr(out, self.atr_period)
        out["hh"] = out["high"].shift(1).rolling(self.lookback).max()
        out["ll"] = out["low"].shift(1).rolling(self.lookback).min()
        return out

    def signal_from_row(self, r) -> Signal | None:
        if pd.isna(r.hh) or pd.isna(r.atr) or r.atr <= 0:
            return None
        if r.ema_f > r.ema_s and r.close > r.hh:
            return Signal("long", r.close, r.close - self.stop_atr * r.atr,
                          r.close + self.tp_atr * r.atr, f"상승추세 {self.lookback}봉 고점 돌파")
        if r.ema_f < r.ema_s and r.close < r.ll:
            return Signal("short", r.close, r.close + self.stop_atr * r.atr,
                          r.close - self.tp_atr * r.atr, f"하락추세 {self.lookback}봉 저점 이탈")
        return None

    def signal(self, df: pd.DataFrame) -> Signal | None:
        if len(df) < self.warmup:
            return None
        return self.signal_from_row(self.prepare(df).iloc[-1])
