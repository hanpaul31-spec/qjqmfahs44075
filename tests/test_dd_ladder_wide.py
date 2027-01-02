"""dd_ladder_wide (가짜 데이터, 네트워크 없음)."""
import numpy as np
import pandas as pd

from trading import dd_ladder_wide as dw
from trading import magma_river as mr
from trading.ladder_sim import Bars, simulate

T0 = 1_735_689_600_000          # 2025-01-01 00:00 UTC


def daily_df(close, t0=T0, qv=1e7):
    c = np.asarray(close, float)
    idx = t0 + np.arange(len(c)) * mr.DAY_MS
    return pd.DataFrame({"open": c, "high": c * 1.02, "low": c * 0.98, "close": c,
                         "volume": 1.0, "quote_volume": qv}, index=pd.Index(idx, name="ts"))


def test_variants_main_and_neighbors():
    v = dw.variants()
    assert len(v) == 4 + 16
    labels = {dw.label(p) for p in dw.MAIN}
    assert labels == {"dd25/n3/sp0.5/tp2/both", "dd25/n3/sp0.5/tp2/long", "dd25/n3/sp0.5/tp3/both",
                      "dd25/n3/sp0.5/tp3/long"}
    for p in dw.MAIN:
        for q in dw.neighbors(p):
            diff = [k for k in ("drop", "n", "spacing", "tp", "direction") if q[k] != p[k]]
            assert len(diff) == 1 and diff[0] in ("drop", "spacing")


def test_plans_match_magma_river_rule_at_base_params():
    rng = np.random.default_rng(3)
    c = 100 * np.exp(np.cumsum(rng.normal(0, 0.06, 200)))
    d = daily_df(c)
    F = mr.features(d)
    for direction in ("long", "both"):
        for tp in (2, 3):
            p_mr = {"entry": "dd", "n": 3, "spacing": 0.5, "tp": tp, "direction": direction}
            ref = mr.rule_plans("X", F, p_mr)
            mine = dw.symbol_plans("X", d, dw.BASE | {"tp": tp, "direction": direction})
            assert sorted(ref) == sorted(mine) and len(ref) > 0
            for t, pls in ref.items():
                a, b = pls[0], mine[t]
                assert a.side == b.side and np.allclose(a.entries, b.entries)
                assert a.stop == b.stop and np.allclose(a.tps, b.tps)


def test_first_dd_drop_parameter():
    F = {"close": np.array([74.0]), "atr": np.array([4.0]), "hi_n": np.array([100.0]), "lo_n": np.array([60.0])}
    assert dw.first_dd(F, 0, "long", 0.25) == 73.0       # 74 ≤ 75
    assert dw.first_dd(F, 0, "long", 0.30) is None       # 74 > 70
    assert dw.first_dd(F, 0, "short", 0.20) == 75.0      # 74 ≥ 72
    assert dw.first_dd(F, 0, "short", 0.25) is None      # 74 < 75


def _plan(stop=90.0):
    return mr.LadderPlan("long", [100.0, 99.0, 98.0], [1 / 3] * 3, stop, [130.0, 140.0], 0, 0, 0, 0, 0, 1.0,
                         symbol="X", ts=T0)


def test_risk_sized_plan_loses_one_percent_on_full_stop():
    pl = dw.risk_sized(_plan(), lev=1)
    assert np.isclose(pl.size_mult, 0.01 * 99 / 9)
    p = np.r_[np.full(6, 100.5), np.full(6, 95.0)]       # 봉 안에서 손절 90 에 닿음(갭 아님)
    bars = Bars(T0 + np.arange(12) * mr.H4_MS, p, p + 0.5, np.r_[np.full(6, 97.5), np.full(6, 89.0)], p)
    res = simulate({T0: [pl]}, {"X": bars}, T0, T0 + 12 * mr.H4_MS, 1, capital=10_000, margin_frac=1.0,
                   taker=0.0, slip_bps=0, maker=0.0, liq_rule="off")
    t = res.trades[0]
    assert t.n_filled == 3
    assert np.isclose(t.risk_usd, 100.0) and np.isclose(t.pnl, -100.0)


def test_risk_sized_caps_margin_at_equity():
    pl = dw.risk_sized(_plan(stop=98.9), lev=1)    # 손절 아주 가까움 → 자산 1배 명목가로 제한
    assert pl.size_mult == 1.0


def test_merge_fixed_order_by_prev_day_volume_and_random_is_deterministic():
    def mk(s, qv):
        pl = _plan()
        pl.symbol, pl.info = s, {"qv_day": qv}
        return pl
    per = {"A": {T0: mk("A", 1.0)}, "B": {T0: mk("B", 5.0)}, "C": {T0: mk("C", 3.0)}}
    assert [p.symbol for p in dw.merge(per)[T0]] == ["B", "C", "A"]
    r1 = [p.symbol for p in dw.merge(per, seed=1)[T0]]
    assert r1 == [p.symbol for p in dw.merge(per, seed=1)[T0]] and sorted(r1) == ["A", "B", "C"]


def test_pooled_stats():
    tr = [{"symbol": "A", "side": "long", "r": 2.0, "pnl": 2.0, "r_nofund": 2.0, "entry_ts": 0, "exit_ts": 1, "why": "익절"},
          {"symbol": "A", "side": "long", "r": -1.0, "pnl": -1.0, "r_nofund": -1.0, "entry_ts": 1, "exit_ts": 2, "why": "손절"},
          {"symbol": "B", "side": "short", "r": -1.5, "pnl": -1.5, "r_nofund": -1.0, "entry_ts": 2, "exit_ts": 3, "why": "강제청산"}]
    s = dw.pooled(tr)
    assert s["trades"] == 3 and s["symbols"] == 2
    assert np.isclose(s["pf"], 2 / 2.5) and s["max_dd_r"] == -2.5
    assert s["profitable_symbols"] == 1 and s["liquidations"] == 1
    v = dw.verdict(s, [s] * 4)
    assert not v["pass"] and not v["checks"]["pf>=1.3"]
