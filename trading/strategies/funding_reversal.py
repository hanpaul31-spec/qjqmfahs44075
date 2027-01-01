"""④ 펀딩비 과열 역추세 (4시간 봉).
- 입력 df 에 'funding8h' 열이 있어야 한다: 봉 마감 시각까지 정산된 최근 3회 펀딩률 평균(8시간 환산).
  research.attach_funding 이 붙인다. 열이 없으면(예: 실전 실행기) 신호를 내지 않는다.
- 숏: funding8h ≥ X (롱 과열). 확인 c=1 이면 종가 < EMA20 일 때만.
- 롱: funding8h ≤ -X (숏 과열). 확인 c=1 이면 종가 > EMA20 일 때만.
- 손절 = 진입가 ± k × ATR(14), 익절 = ∓ 2k × ATR (손익비 1:2). 트레일링 없음.
"""
from __future__ import annotations

import pandas as pd

from ..indicators import atr, ema
from .base import Signal, Strategy


class FundingReversal(Strategy):
    name = "funding_reversal"

    def __init__(self, x=0.0005, k=2.0, confirm=0, atr_period=14, ema_period=20, rr=2.0):
        self.x, self.k, self.confirm = float(x), float(k), int(confirm)
        self.atr_period, self.ema_period, self.rr = int(atr_period), int(ema_period), float(rr)
        self.warmup = max(self.atr_period, self.ema_period) + 2

    def prepare(self, df: pd.DataFrame) -> pd.DataFrame:
        out = df.copy()
        if "funding8h" not in out:
            out["funding8h"] = float("nan")
        out["atr"] = atr(out, self.atr_period)
        out["ema"] = ema(out["close"], self.ema_period)
        return out

    def signal_from_row(self, r) -> Signal | None:
        f = r.funding8h
        if pd.isna(f) or pd.isna(r.atr) or r.atr <= 0:
            return None
        d = self.k * r.atr
        if f >= self.x and (not self.confirm or r.close < r.ema):
            return Signal("short", r.close, r.close + d, r.close - self.rr * d, f"펀딩 과열(+{f:.4%}) 역추세")
        if f <= -self.x and (not self.confirm or r.close > r.ema):
            return Signal("long", r.close, r.close - d, r.close + self.rr * d, f"펀딩 과열({f:.4%}) 역추세")
        return None

    def signal(self, df: pd.DataFrame) -> Signal | None:
        if len(df) < self.warmup:
            return None
        return self.signal_from_row(self.prepare(df).iloc[-1])
