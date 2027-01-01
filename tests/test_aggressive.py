"""공격 전략 연구: volume_surge, listing_momentum, aggressive 계산 함수 (네트워크 없음)."""
import math

import numpy as np
import pandas as pd
import pytest

from trading import aggressive, research
from trading.strategies import REGISTRY, ListingMomentum, VolumeSurge

H4 = research.H4_MS


def make(prices, qv=None, start=0, step=H4, spread=0.002):
    p = np.asarray(prices, float)
    qv = np.full(len(p), 1e7) if qv is None else np.asarray(qv, float)
    return pd.DataFrame({"open": p, "high": p * (1 + spread), "low": p * (1 - spread), "close": p,
                         "volume": 1.0, "quote_volume": qv},
                        index=pd.Index(start + np.arange(len(p)) * step, name="ts", dtype="int64"))


def test_registered_and_grids_small():
    for k in ("volume_surge", "listing_momentum"):
        assert REGISTRY[k]().name == k and REGISTRY[k].trailing
        assert research.TIMEFRAME[k] == "4h" and len(research.combos(k)) <= 20


def test_volume_surge_needs_volume_and_breakout():
    rng = np.random.default_rng(1)
    base = list(100 + rng.normal(0, 0.3, 150))
    p = base + [110.0]
    s = VolumeSurge(vol_mult=5, k=3)
    assert s.signal(make(p)) is None                                  # 돌파했지만 거래량 폭증 없음
    qv = [1e6] * 150 + [1e7]                                           # 10배 폭증
    sig = s.signal(make(p, qv))
    assert sig and sig.side == "long" and sig.stop < sig.entry and sig.take_profit is None
    sig = s.signal(make(base + [90.0], qv))
    assert sig and sig.side == "short" and sig.stop > sig.entry
    # 24시간 거래대금이 500만 달러 미만이면 진입하지 않는다
    assert s.signal(make(p, [1e4] * 150 + [1e5])) is None


def test_volume_surge_uses_only_closed_bars():
    rng = np.random.default_rng(2)
    p = list(100 + rng.normal(0, 1, 200))
    qv = list(rng.uniform(1e6, 2e6, 200))
    s = VolumeSurge()
    full = s.prepare(make(p + [300, 10], qv + [1e9, 1e9]))
    part = s.prepare(make(p, qv))
    cols = ["qv_med", "qv24", "atr", "hh", "ll"]
    pd.testing.assert_frame_equal(full[cols].iloc[:200], part[cols])


def test_listing_momentum_range_breakout_once():
    # 첫 12봉 범위 99~101, 이후 상단을 처음 넘는 봉에서만 롱
    p = [100, 101, 99, 100] * 3 + [100.5, 102, 103, 104]
    s = ListingMomentum(range_bars=12, k=3)
    d = s.prepare(make(p))
    sigs = [s.signal_from_row(r) for r in d.itertuples()]
    idx = [i for i, g in enumerate(sigs) if g]
    assert idx == [13] and sigs[13].side == "long" and sigs[13].stop < sigs[13].entry
    # 범위 안(첫 12봉)에서는 신호가 없다
    assert all(g is None for g in sigs[:12])


def test_listing_momentum_short_and_age_window():
    p = [100, 101, 99, 100] * 3 + [98.0]
    sig = ListingMomentum(range_bars=12, k=2).signal(make(p))
    assert sig and sig.side == "short" and sig.stop > sig.entry
    # 상장 뒤 30일(180봉)이 지나면 신호 없음
    p2 = [100, 101, 99, 100] * 3 + [100.0] * 200 + [98.0]
    assert ListingMomentum(range_bars=12, k=2, max_age_days=30).signal(make(p2)) is None


def test_listing_momentum_simulates_with_trailing():
    up = list(102 * 1.02 ** np.arange(30))
    p = [100, 101, 99, 100] * 3 + up + [up[-1] * 0.85] * 3
    tr = research.simulate(make(p), ListingMomentum(range_bars=12, k=3), "NEW", 0, 10 ** 15, H4, 0.0, 0)
    assert tr and tr[0].side == "long" and tr[0].r > 0


def test_compound_table():
    rows = {r["daily_pct"]: r for r in aggressive.compound_table()}
    assert rows[3.0]["year_365d_x"] == pytest.approx(1.03 ** 365)
    assert rows[5.0]["year_365d_x"] == pytest.approx(1.05 ** 365)


def test_kelly_simple_bet():
    # 승률 60%, 1:1 → 켈리 0.2
    r = np.array([1.0] * 60 + [-1.0] * 40)
    k = aggressive.kelly_from_r(r)
    assert k["kelly_f"] == pytest.approx(0.2, abs=0.002)
    assert aggressive.kelly_from_r(np.array([1.0, -1.0, -1.0]))["kelly_f"] == 0.0


def test_block_bootstrap_ruin_extremes():
    assert aggressive.block_bootstrap_ruin(np.full(100, 0.001))["p_ruin"] == 0.0
    assert aggressive.block_bootstrap_ruin(np.full(100, -0.05))["p_ruin"] == 1.0
    up = aggressive.block_bootstrap_ruin(np.full(100, 0.01), days=10)
    assert up["median_x"] == pytest.approx(1.01 ** 10, rel=1e-3)


def test_daily_equity_starts_at_capital():
    cv = pd.DataFrame({"ts": [research.DAY_MS * k for k in (1, 2, 3)], "equity": [101.0, 99.0, 103.0]})
    eq = aggressive.daily_equity(cv, 100.0)
    assert list(eq.values) == [100.0, 101.0, 99.0, 103.0]


def test_mc_empirical_no_edge_no_growth():
    out = aggressive.mc_empirical(np.array([1.0, -1.0]), 1.0, [0.5], paths=200, days=50)[0]
    assert out["p_ruin"] > 0.5 and math.isfinite(out["median_x"])
