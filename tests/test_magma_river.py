"""magma_river 분석 모듈 (가짜 데이터, 네트워크 없음)."""
import numpy as np
import pandas as pd

from trading import magma_river as mr
from trading.ladder_sim import Bars

T0 = 1_735_689_600_000          # 2025-01-01 00:00 UTC


def h4(prices, t0=T0):
    p = np.asarray(prices, float)
    return Bars(t0 + np.arange(len(p)) * mr.H4_MS, p, p * 1.001, p * 0.999, p)


def daily_df(close, t0=T0):
    c = np.asarray(close, float)
    idx = t0 + np.arange(len(c)) * mr.DAY_MS
    return pd.DataFrame({"open": c, "high": c * 1.02, "low": c * 0.98, "close": c,
                         "volume": 1.0, "quote_volume": 1e7}, index=pd.Index(idx, name="ts"))


def test_grid_has_96_combos_and_unique_labels():
    c = mr.combos()
    assert len(c) == 96
    assert len({mr.label(p) for p in c}) == 96


def test_zigzag_finds_swings_over_threshold():
    up = np.linspace(100, 200, 20)
    dn = np.linspace(200, 120, 20)
    up2 = np.linspace(120, 180, 20)
    p = np.concatenate([up, dn[1:], up2[1:]])
    piv = mr.zigzag(p, p, 0.30)
    kinds = [k for _, _, k in piv]
    assert kinds == ["L", "H", "L", "H"]
    assert piv[1][1] == 200 and piv[2][1] == 120


def test_zigzag_ignores_small_moves():
    p = 100 + 5 * np.sin(np.arange(200) / 5)
    assert len(mr.zigzag(p, p, 0.30)) <= 1


def test_make_plan_stop_beyond_last_split_and_tp_on_profit_side():
    p = {"entry": "dd", "n": 5, "spacing": 1.0, "tp": 3, "direction": "both"}
    lo = mr.make_plan("X", "long", 100.0, 2.0, p, T0)
    assert lo.entries == [100, 98, 96, 94, 92]
    assert lo.stop == 91 and all(t > lo.avg_entry for t in lo.tps)
    sh = mr.make_plan("X", "short", 100.0, 2.0, p, T0)
    assert sh.stop == 109 and all(t < sh.avg_entry for t in sh.tps)
    # 손절가가 0 이하가 되는 계획은 만들지 않는다
    assert mr.make_plan("X", "long", 3.0, 2.0, p, T0) is None


def test_rule_plans_use_only_closed_daily_bars():
    rng = np.random.default_rng(1)
    c = 100 * np.exp(np.cumsum(rng.normal(0, 0.05, 120)))
    d = daily_df(c)
    p = {"entry": "dd", "n": 3, "spacing": 0.5, "tp": 2, "direction": "both"}
    a = mr.rule_plans("X", mr.features(d), p)
    c2 = c.copy()
    c2[80:] *= 3.0                       # 80일째 이후만 바꾼다
    b = mr.rule_plans("X", mr.features(daily_df(c2)), p)
    cut = T0 + 80 * mr.DAY_MS           # 80일째 봉이 닫히는 시각 전의 판단은 같아야 한다
    ka = {k: v[0].entries for k, v in a.items() if k <= cut}
    kb = {k: v[0].entries for k, v in b.items() if k <= cut}
    assert ka == kb
    assert all(k % mr.DAY_MS == 0 for k in a)


def test_hindsight_long_fills_and_takes_profit():
    # 100 → 50 (저점) → 150 (고점)
    p = np.concatenate([np.linspace(100, 50, 30), np.linspace(50, 150, 30)[1:]])
    b = h4(p)
    piv = mr.zigzag(b.h, b.l, 0.30)
    k = next(i for i in range(len(piv) - 1) if piv[i][2] == "L" and piv[i + 1][2] == "H")
    r = mr.hindsight_swing("X", b, {}, piv, k, "long")
    assert r is not None
    assert r["ret_1x_pct"] > 100 and r["ret_5x_pct"] > r["ret_1x_pct"]
    assert r["filled"].split("/")[0] == r["filled"].split("/")[1]
    assert r["stop"] < min(r["entries"])


def test_perfect_switch_compounds_segments():
    p = np.array([100, 60, 60, 120, 120, 60], float)
    b = h4(p)
    piv = [(0, 100.0, "H"), (1, 60.0, "L"), (3, 120.0, "H"), (5, 60.0, "L")]
    out = mr.perfect_switch(b, None, piv)
    fee = 2 * mr.MAKER_FEE
    expect = (1 + 0.4 - fee) * (1 + 1.0 - fee) * (1 + 0.5 - fee)
    assert abs(out["mult_1x"] - expect) < 1e-9
