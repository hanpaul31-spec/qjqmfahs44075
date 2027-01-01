from .base import Signal, Strategy
from .daily_trend import DailyTrend
from .funding_reversal import FundingReversal
from .listing_momentum import ListingMomentum
from .sr_ladder import SrLadder
from .squeeze_breakout import SqueezeBreakout
from .trend_breakout import TrendBreakout
from .volume_surge import VolumeSurge
from .xs_momentum import XsMomentum

REGISTRY = {
    "trend_breakout": TrendBreakout,
    "daily_trend": DailyTrend,
    "xs_momentum": XsMomentum,
    "squeeze_breakout": SqueezeBreakout,
    "funding_reversal": FundingReversal,
    "sr_ladder": SrLadder,
    "volume_surge": VolumeSurge,
    "listing_momentum": ListingMomentum,
}


def build(cfg: dict) -> Strategy:
    s = cfg["strategy"]
    return REGISTRY[s["name"]](**s.get("params", {}))
