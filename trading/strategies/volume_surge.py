"""⑤ 거래량 폭증 추세 편승 (4시간 봉) + ATR 트레일링 손절.
- 폭증: 이번 봉 거래대금 ≥ V × 직전 120봉(20일) 거래대금 중앙값.
- 롱: 폭증 봉의 종가 > 직전 20봉 최고가 / 숏: 종가 < 직전 20봉 최저가.
- 유동성: 신호 봉까지 최근 6봉(24시간) 거래대금 합 ≥ min_qv_24h (회장 기준 500만 달러).
- 최초 손절 = 진입가 ∓ k × ATR(14), 이후 (진입 뒤 최고가 − k × ATR) 로 따라 올린다(숏은 반대). 익절 없음.
근거: 급등·급락 종목은 관심 집중(거래량)과 함께 추세가 이어지는 경우가 있다(시계열 모멘텀 + 거래량 확인).
주의: 4시간 봉 전용(24시간 = 6봉). 트레일링은 research·portfolio 시뮬레이터만 지원한다(executor 미지원).
"""
from __future__ import annotations

import pandas as pd

from ..indicators import atr
from .base import Signal, Strategy


class VolumeSurge(Strategy):
    name = "volume_surge"
    trailing = True

    def __init__(self, vol_mult=5.0, k=3.0, breakout_lookback=20, vol_window=120, atr_period=14,
                 min_qv_24h=5_000_000):
        self.v, self.k = float(vol_mult), float(k)
        self.n, self.win, self.atr_period = int(breakout_lookback), int(vol_window), int(atr_period)
        self.min_qv = float(min_qv_24h)
        self.warmup = max(self.win, self.n, self.atr_period) + 2

    def prepare(self, df: pd.DataFrame) -> pd.DataFrame:
        out = df.copy()
        qv = out["quote_volume"]
        out["qv_med"] = qv.shift(1).rolling(self.win).median()
        out["qv24"] = qv.rolling(6).sum()
        out["atr"] = atr(out, self.atr_period)
        out["hh"] = out["high"].shift(1).rolling(self.n).max()
        out["ll"] = out["low"].shift(1).rolling(self.n).min()
        return out

    def signal_from_row(self, r) -> Signal | None:
        if pd.isna(r.qv_med) or r.qv_med <= 0 or pd.isna(r.hh) or pd.isna(r.atr) or r.atr <= 0:
            return None
        if r.quote_volume < self.v * r.qv_med or pd.isna(r.qv24) or r.qv24 < self.min_qv:
            return None
        if r.close > r.hh:
            return Signal("long", r.close, r.close - self.k * r.atr, None, f"거래량 {self.v:g}배 + 20봉 고점 돌파")
        if r.close < r.ll:
            return Signal("short", r.close, r.close + self.k * r.atr, None, f"거래량 {self.v:g}배 + 20봉 저점 이탈")
        return None

    def trail_stop(self, r, side, stop, best):
        if pd.isna(r.atr):
            return stop
        return best - self.k * r.atr if side == "long" else best + self.k * r.atr

    def signal(self, df: pd.DataFrame) -> Signal | None:
        if len(df) < self.warmup:
            return None
        return self.signal_from_row(self.prepare(df).iloc[-1])
