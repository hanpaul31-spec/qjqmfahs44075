"""② 횡단면 모멘텀 (일봉, 주 1회 리밸런싱).
- 매주 일요일 일봉 마감(= 월요일 00:00 UTC) 기준, 종목별 L일 수익률로 순위를 매긴다.
- 상위 N 롱, 하위 N 숏. 진입은 월요일 시가. 다음 주에도 같은 쪽에 남으면 그대로 보유, 빠지면 월요일 시가에 청산.
- 손절 = 진입가 ∓ 3 × ATR(20) 고정 (트레일링 없음).
종목 하나만 보고는 신호를 낼 수 없어 순위는 rank()(research 시뮬레이터)가 정한다.
signal(df) 는 side 를 주지 않으면 None 을 돌려준다 — 실전 실행기(executor)는 횡단면 선택을 아직 지원하지 않는다.
"""
from __future__ import annotations

import pandas as pd

from ..indicators import atr
from .base import Signal, Strategy


class XsMomentum(Strategy):
    name = "xs_momentum"

    def __init__(self, lookback_days=28, top_n=5, k=3.0, atr_period=20):
        self.lookback, self.top_n, self.k, self.atr_period = int(lookback_days), int(top_n), float(k), int(atr_period)
        self.warmup = max(self.lookback, self.atr_period) + 2

    def prepare(self, df: pd.DataFrame) -> pd.DataFrame:
        out = df.copy()
        out["atr"] = atr(out, self.atr_period)
        out["score"] = out["close"] / out["close"].shift(self.lookback) - 1
        return out

    def rank(self, scores: dict[str, float]) -> dict[str, str]:
        """{종목: 점수} → {종목: 'long'|'short'}. 유효 종목이 2N 보다 적으면 빈 dict."""
        s = pd.Series(scores, dtype=float).dropna()
        if len(s) < 2 * self.top_n:
            return {}
        s = s.sort_values(kind="mergesort")
        out = {sym: "short" for sym in s.index[: self.top_n]}
        out |= {sym: "long" for sym in s.index[-self.top_n:]}
        return out

    def signal_from_row(self, r, side: str | None = None) -> Signal | None:
        if side is None or pd.isna(r.atr) or r.atr <= 0:
            return None
        d = self.k * r.atr
        if side == "long":
            return Signal("long", r.close, r.close - d, None, f"{self.lookback}일 수익률 상위 {self.top_n}")
        return Signal("short", r.close, r.close + d, None, f"{self.lookback}일 수익률 하위 {self.top_n}")

    def signal(self, df: pd.DataFrame, side: str | None = None) -> Signal | None:
        if len(df) < self.warmup:
            return None
        return self.signal_from_row(self.prepare(df).iloc[-1], side)
