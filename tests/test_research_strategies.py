"""새 전략 4개 + research 시뮬레이터 (네트워크 없음)."""
import numpy as np
import pandas as pd
import pytest

from trading import research
from trading.backtest import run_symbol
from trading.strategies import REGISTRY, DailyTrend, FundingReversal, SqueezeBreakout, TrendBreakout, XsMomentum
from trading.strategies.base import Strategy

DAY = research.DAY_MS


def make(prices, start=0, step=DAY, spread=0.002):
    p = np.asarray(prices, float)
    return pd.DataFrame({"open": p, "high": p * (1 + spread), "low": p * (1 - spread), "close": p,
                         "volume": 1.0, "quote_volume": p},
                        index=pd.Index(start + np.arange(len(p)) * step, name="ts", dtype="int64"))


def test_registry_has_all():
    for k in ("trend_breakout", "daily_trend", "xs_momentum", "squeeze_breakout", "funding_reversal"):
        assert k in REGISTRY and REGISTRY[k]().name == k


def test_base_trailing_is_optional_and_off_by_default():
    assert Strategy.trailing is False and TrendBreakout.trailing is False
    assert Strategy().trail_stop(None, "long", 95.0, 120.0) == 95.0


def test_grids_within_limit_and_neighbors():
    for name in research.GRIDS:
        assert len(research.combos(name)) <= 20
    nb = research.neighbors("daily_trend", {"breakout_days": 20, "k": 3.0})
    assert {"breakout_days": 35, "k": 3.0} in nb and {"breakout_days": 20, "k": 2.0} in nb and len(nb) == 3


def test_daily_trend_long_signal_has_stop():
    sig = DailyTrend(breakout_days=20, k=3).signal(make(100 * 1.01 ** np.arange(60)))
    assert sig and sig.side == "long" and sig.stop < sig.entry and sig.take_profit is None


def test_daily_trend_short_signal():
    sig = DailyTrend(breakout_days=20, k=3).signal(make(np.linspace(200, 100, 60)))
    assert sig and sig.side == "short" and sig.stop > sig.entry


def test_signals_use_only_closed_bars():
    """마지막 봉 뒤에 봉을 더 붙여도 그 시점까지의 신호는 같다(미래 정보 없음)."""
    p = list(100 * 1.01 ** np.arange(60))
    s = DailyTrend(breakout_days=20, k=3)
    full = s.prepare(make(p + [50, 300, 20]))
    part = s.prepare(make(p))
    cols = ["atr", "hh", "ll"]
    pd.testing.assert_frame_equal(full[cols].iloc[:60], part[cols])


def test_trailing_stop_locks_profit():
    # 오르다가 급락: 트레일링 손절로 이익 청산 (R > 0), 손절가는 최초보다 위
    p = list(100 * 1.02 ** np.arange(60)) + [100 * 1.02 ** 59 * 0.7] * 3
    t = research.simulate(make(p), DailyTrend(breakout_days=20, k=3), "T", 0, 10 ** 15, DAY, 0.0, 0)
    assert t and t[0].why in ("트레일링", "손절(갭)") and t[0].r > 0


def test_gap_fills_at_open_not_stop():
    # 손절가 아래로 갭 하락 → 시가 체결, -1R 보다 나쁨
    p = list(100 * 1.01 ** np.arange(40))
    df = make(p + [p[-1] * 0.5] * 2)
    s = DailyTrend(breakout_days=20, k=2)
    t = research.simulate(df, s, "T", 0, 10 ** 15, DAY, 0.0, 0)
    gap = [x for x in t if x.why == "손절(갭)"]
    assert gap and gap[-1].exit == pytest.approx(p[-1] * 0.5)


def test_entries_only_inside_period():
    p = 100 * 1.01 ** np.arange(120)
    df = make(p)
    start = int(df.index[80])
    t = research.simulate(df, DailyTrend(breakout_days=20, k=3), "T", start, 10 ** 15, DAY, 0.0005, 5)
    assert t and all(x.entry_ts >= start for x in t)


def test_squeeze_breakout_signal():
    rng = np.random.default_rng(0)
    p = list(100 + rng.normal(0, 2, 150)) + [100 + 0.01 * i for i in range(30)] + [110]
    s = SqueezeBreakout(q=0.3, k=3)
    sig = s.signal(make(p, step=research.H4_MS))
    assert sig and sig.side == "long" and sig.stop < sig.entry


def test_funding_reversal_needs_funding_column():
    df = make(np.linspace(100, 120, 60), step=research.H4_MS)
    s = FundingReversal(x=0.0005, k=2, confirm=0)
    assert s.signal(df) is None                       # 펀딩 열 없으면 신호 없음(실전 실행기 안전)
    df["funding8h"] = 0.001
    sig = s.signal(df)
    assert sig.side == "short" and sig.stop > sig.entry > sig.take_profit
    df["funding8h"] = -0.001
    assert s.signal(df).side == "long"
    assert FundingReversal(x=0.0005, confirm=1).signal(df.assign(funding8h=0.001)) is None  # 상승 중엔 숏 확인 실패


def test_attach_funding_uses_only_settled_rates():
    df = make([100.0] * 4, step=research.H4_MS)
    rate = pd.Series([0.001, 0.002, 0.003], index=[0, 8 * 3600_000, 16 * 3600_000])
    out = research.attach_funding(df, rate, research.H4_MS, n=1)
    # 봉0 마감 4h → 0시 정산분, 봉1 마감 8h → 8시 정산분까지
    assert list(out.funding8h.round(6)) == [0.001, 0.002, 0.002, 0.003]


def test_funding_r_sign():
    f = pd.Series([0.001, 0.001], index=[10, 20])
    assert research.funding_r("long", 100, 10, 0, 30, f) == pytest.approx(-0.02)
    assert research.funding_r("short", 100, 10, 0, 30, f) == pytest.approx(0.02)
    assert research.funding_r("long", 100, 10, 15, 30, f) == pytest.approx(-0.01)


def test_daily_resample_drops_partial_days():
    df = make(np.arange(1, 14, dtype=float), step=research.H4_MS)   # 13봉 = 2일 + 1봉
    d = research.daily(df)
    assert len(d) == 2 and d.iloc[0].open == 1 and d.iloc[0].close == 6 and d.iloc[1].high == pytest.approx(12 * 1.002)


def test_xs_rank_and_simulation():
    s = XsMomentum(lookback_days=7, top_n=1, k=3)
    r = s.rank({"A": 0.5, "B": -0.2, "C": 0.1})
    assert r == {"A": "long", "B": "short"}
    assert s.rank({"A": 0.1}) == {}
    assert s.signal(make(np.linspace(100, 120, 40))) is None          # side 없으면 신호 없음
    # 2025-01-06 은 월요일
    t0 = int(pd.Timestamp("2025-01-06").value // 1_000_000) - 30 * DAY
    frames = {"UP": make(100 * 1.01 ** np.arange(80), t0), "DN": make(100 * 0.99 ** np.arange(80), t0),
              "FL": make(np.full(80, 100.0), t0)}
    tr = research.simulate_xs(frames, s, t0 + 30 * DAY, t0 + 80 * DAY, 0.0005, 5, {})
    sides = {(x.symbol, x.side) for x in tr}
    assert ("UP", "long") in sides and ("DN", "short") in sides and all(x.symbol != "FL" for x in tr)
    assert all(pd.Timestamp(x.entry_ts, unit="ms").weekday() == 0 for x in tr)


def test_trend_breakout_unchanged_with_run_symbol():
    # 기존 backtest.run_symbol 은 trailing 을 보지 않는다 — 기존 동작 유지
    p = list(100 * 1.005 ** np.arange(400)) + [300] * 5
    t = run_symbol(make(p, step=1000), TrendBreakout(), "T", 0.0, 0)
    assert t and all(x.r <= -0.99 for x in t if x.why == "손절")


def test_dedupe_usdc():
    keep = [("BTCUSDT", 1e9), ("BTCUSDC", 5e7), ("FOOUSDC", 3e7)]
    assert research.dedupe_usdc(keep) == [("BTCUSDT", 1e9), ("FOOUSDC", 3e7)]


def test_zero_volume_bars_dropped():
    df = make([1.0, 1.0, 1.0])
    df.loc[df.index[1], "volume"] = 0.0
    assert len(research.tradable(df)) == 2
