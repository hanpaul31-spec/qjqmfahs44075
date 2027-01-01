from .base import Signal, Strategy
from .trend_breakout import TrendBreakout

REGISTRY = {"trend_breakout": TrendBreakout}


def build(cfg: dict) -> Strategy:
    s = cfg["strategy"]
    return REGISTRY[s["name"]](**s.get("params", {}))
