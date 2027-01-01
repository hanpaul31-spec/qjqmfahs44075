"""전략 공통 규격. 모든 전략은 '마지막으로 닫힌 봉' 기준 신호만 낸다(미래 정보 금지)."""
from __future__ import annotations

from dataclasses import dataclass

import pandas as pd


@dataclass
class Signal:
    side: str          # "long" | "short"
    entry: float       # 기준 가격(마지막 종가)
    stop: float        # 손절가 — 반드시 있어야 한다
    take_profit: float | None
    reason: str


class Strategy:
    name = "base"
    warmup = 0  # 신호 계산에 필요한 최소 봉 수

    def signal(self, df: pd.DataFrame) -> Signal | None:
        """df: open/high/low/close/volume, 마지막 행 = 마지막으로 닫힌 봉."""
        raise NotImplementedError
