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
    # 선택 기능: 트레일링 손절. True 인 전략만 trail_stop 을 쓴다(기존 backtest.py·executor 는 이 값을 보지 않음).
    trailing = False

    def signal(self, df: pd.DataFrame) -> Signal | None:
        """df: open/high/low/close/volume, 마지막 행 = 마지막으로 닫힌 봉."""
        raise NotImplementedError

    def trail_stop(self, r, side: str, stop: float, best: float) -> float:
        """선택 기능(trailing=True 인 전략만). 닫힌 봉 r 기준 새 손절가를 낸다 — 다음 봉부터 적용.
        best: 진입 뒤 가장 유리한 가격(롱은 최고가, 숏은 최저가). 기본은 손절가를 그대로 둔다.
        호출하는 쪽(research.simulate, portfolio.simulate)이 손절가를 유리한 쪽으로만 움직이게 막는다."""
        return stop
