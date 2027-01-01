import numpy as np
import pandas as pd

from trading.backtest import run_symbol, summarize
from trading.strategies import TrendBreakout


def make(prices):
    p = np.asarray(prices, float)
    return pd.DataFrame({"open": p, "high": p * 1.002, "low": p * 0.998, "close": p,
                         "volume": 1.0}, index=pd.Index(np.arange(len(p)) * 1000, name="ts"))


def test_uptrend_gives_long_signal():
    s = TrendBreakout()
    df = make(100 * 1.005 ** np.arange(400))
    sig = s.signal(df)
    assert sig and sig.side == "long" and sig.stop < sig.entry < sig.take_profit


def test_downtrend_gives_short_signal():
    sig = TrendBreakout().signal(make(np.linspace(200, 100, 400)))
    assert sig and sig.side == "short" and sig.stop > sig.entry


def test_no_signal_without_warmup():
    assert TrendBreakout().signal(make(np.linspace(100, 110, 50))) is None


def test_stop_loss_costs_about_minus_one_r():
    # 상승 추세 후 급락 → 롱 진입 후 손절
    p = list(100 * 1.005 ** np.arange(400)) + [300] * 5
    t = run_symbol(make(p), TrendBreakout(), "TEST", fee=0.0, slip_bps=0)
    sl = [x for x in t if x.why == "손절"]
    assert sl and all(x.r <= -0.99 for x in sl)


def test_fees_reduce_result():
    df = make(list(100 * 1.005 ** np.arange(400)) + [300] * 5)
    a = summarize(run_symbol(df, TrendBreakout(), "T", 0.0, 0))
    b = summarize(run_symbol(df, TrendBreakout(), "T", 0.0005, 5))
    assert b["total_r"] < a["total_r"]
