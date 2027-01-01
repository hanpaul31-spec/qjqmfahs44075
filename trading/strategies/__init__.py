from .base import Signal, Strategy
from .daily_trend import DailyTrend
from .funding_reversal import FundingReversal
from .sr_ladder import SrLadder
from .squeeze_breakout import SqueezeBreakout
from .trend_breakout import TrendBreakout
from .xs_momentum import XsMomentum

REGISTRY = {
    "trend_breakout": TrendBreakout,
    "daily_trend": DailyTrend,
    "xs_momentum": XsMomentum,
    "squeeze_breakout": SqueezeBreakout,
    "funding_reversal": FundingReversal,
    "sr_ladder": SrLadder,
}


def build(cfg: dict) -> Strategy:
    s = cfg["strategy"]
    return REGISTRY[s["name"]](**s.get("params", {}))
