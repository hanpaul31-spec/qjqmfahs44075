"""sr_ladder 전략(레벨·계획)과 ladder_sim 시뮬레이터 (가짜 데이터, 네트워크 없음)."""
import numpy as np
import pandas as pd
import pytest

from trading import ladder_sim as ls
from trading.strategies import REGISTRY
from trading.strategies.sr_ladder import DAY_MS, H4_MS, LadderPlan, Levels, SrLadder, build_plan, find_levels

T0 = 1_735_689_600_000          # 2025-01-01 00:00 UTC


def bars(o, h=None, l=None, c=None, t0=T0):
    o = np.asarray(o, float)
    return ls.Bars(t0 + np.arange(len(o)) * H4_MS, o, o if h is None else np.asarray(h, float),
                   o if l is None else np.asarray(l, float), o if c is None else np.asarray(c, float))


def plan(sym="AAA", side="long", entries=(99, 98, 97), stop=95.0, tps=(103, 106), ts=T0):
    n = len(entries)
    return LadderPlan(side, list(entries), [1 / n] * n, stop, list(tps), 2.0, 3.0, 0.5, 1.0, 100.0, 2.0,
                      symbol=sym, ts=ts, info={"qv_day": 1e9})


def sim(plans, data, lev=5, **kw):
    kw.setdefault("maker", 0.0)
    kw.setdefault("taker", 0.0)
    kw.setdefault("slip_bps", 0)
    start = T0
    end = max(int(b.ts[-1]) for b in data.values()) + H4_MS
    return ls.simulate(plans, data, start, end, lev, capital=10_000, **kw)


# ---------------------------------------------------------------- 레벨·계획

def range_market(n_days=30, lo=100.0, hi=110.0):
    """lo~hi 사이를 여러 번 오가는 4시간 봉."""
    k = n_days * 6
    x = np.arange(k)
    mid = (lo + hi) / 2 + (hi - lo) / 2 * np.sin(2 * np.pi * x / 24)
    df = pd.DataFrame({"open": mid, "high": mid + 0.3, "low": mid - 0.3, "close": mid, "volume": 1.0,
                       "quote_volume": 1e6}, index=pd.Index(T0 + x * H4_MS, name="ts", dtype="int64"))
    return df


def test_registry_and_split_bounds():
    assert REGISTRY["sr_ladder"]().name == "sr_ladder"
    with pytest.raises(AssertionError):
        SrLadder(n_splits=6)


def test_find_levels_detects_range_edges():
    df = range_market()
    lv = find_levels(df.high.values, df.low.values, df.quote_volume.values, atr=2.0)
    assert len(lv.price) >= 2
    assert np.any(np.abs(lv.price - 110.3) < 0.5) and np.any(np.abs(lv.price - 99.7) < 0.5)
    top = lv.pivots[np.argmin(np.abs(lv.price - 110.3))]
    assert top >= 5                                   # 30일 동안 약 7번 터치


def test_volume_node_becomes_level():
    # 가격은 고르게 오르는데 105 부근 봉들만 거래량이 크다 → 스윙이 없어도 거래량 레벨이 생긴다
    p = np.linspace(100, 110, 120)
    qv = np.where(np.abs(p - 105) < 0.3, 50.0, 1.0)
    lv = find_levels(p + 0.05, p - 0.05, qv, atr=1.0)
    assert np.any(np.abs(lv.price - 105) < 0.5)


def test_build_plan_long_near_support():
    lv = Levels(np.array([90.0, 95.0, 97.0, 99.0, 104.0, 108.0]), np.full(6, 3.0), np.full(6, 2))
    p = build_plan(lv, close=100.0, atr=2.0, side="long", n_splits=3, min_rr=1.0)
    assert p.side == "long" and p.entries == [99.0, 97.0, 95.0]
    assert p.stop == pytest.approx(95.0 - 0.5 * 2.0) and p.stop < min(p.entries)
    assert p.tps == [104.0, 108.0] and all(t > 100 for t in p.tps)
    # 레벨이 분할 수보다 적으면 가장 가까운~가장 깊은 레벨 사이를 같은 간격으로
    p4 = build_plan(lv, close=100.0, atr=2.0, side="long", n_splits=5, min_rr=0.5)
    assert p4.entries[0] == 99.0 and p4.entries[-1] == 95.0 and len(p4.entries) == 5


def test_build_plan_short_and_filters():
    lv = Levels(np.array([92.0, 96.0, 100.5, 102.0, 103.0]), np.full(5, 3.0), np.full(5, 2))
    p = build_plan(lv, close=100.0, atr=2.0, side="short", n_splits=3, min_rr=1.0)
    assert p.side == "short" and p.entries == [100.5, 102.0, 103.0] and p.stop == pytest.approx(104.0)
    assert p.tps == [96.0, 92.0]
    assert build_plan(lv, 100.0, 2.0, "short", n_splits=3, min_rr=50) is None      # 손익비 미달
    assert build_plan(lv, 100.0, 0.2, "short", n_splits=3, min_rr=1.0) is None     # 레벨이 near 거리 밖


def test_plan_uses_only_closed_bars():
    df = range_market(40)
    s = SrLadder(window_days=14, min_rr=0.5)
    cut = df[df.index < T0 + 35 * DAY_MS]
    p1 = s.plan(cut)
    extra = df[df.index >= T0 + 35 * DAY_MS].copy()
    extra[["open", "high", "low", "close"]] *= 3          # 미래 봉이 크게 달라도
    p2 = s.plan_at(*__import__("trading.strategies.sr_ladder", fromlist=["arrays"]).arrays(
        pd.concat([cut, extra]), s.atr_period), T0 + 35 * DAY_MS)
    assert (p1 is None and p2 is None) or (p1.entries == p2.entries and p1.stop == p2.stop)


# ---------------------------------------------------------------- 시뮬레이터

def test_limit_fills_only_when_touched_and_at_limit_price():
    # 분할 99·98·97. 봉 저가 98.5 → 첫 분할만 99 에 체결
    b = bars([100, 99.5, 100], l=[100, 98.5, 100])
    r = sim({T0: plan()}, {"AAA": b})
    t = r.trades[0]
    assert t.n_filled == 1 and t.avg_entry == 99.0 and t.why == "기간 종료"


def test_gap_fills_at_open_and_gap_stop_at_open():
    # 시가가 97.5 로 갭 하락 → 99·98 분할은 시가 97.5 로 체결. 다음 봉 시가 94 (손절 95 아래)
    # → 남은 97 분할도 시가 94 로 체결된 뒤 전량 시가 청산
    b = bars([100, 97.5, 94], h=[100, 97.5, 94], l=[100, 97.5, 94])
    r = sim({T0: plan()}, {"AAA": b})
    t = r.trades[0]
    q = 10_000 * 0.4 * 5 / 98.0 / 3
    assert t.n_filled == 3 and t.avg_entry == pytest.approx((97.5 * 2 + 94) / 3)
    assert t.why == "손절(갭)" and t.pnl == pytest.approx(2 * q * (94 - 97.5))


def test_partial_fill_then_stop_loses_only_filled_qty_and_stop_beats_tp():
    # 한 봉에 99·98 체결 후 손절 95 도 닿음(고가는 익절가 103 도 닿음) → 손절 우선, 체결분만 손실
    b = bars([100, 100, 100], h=[100, 104, 100], l=[100, 94.9, 100])
    r = sim({T0: plan()}, {"AAA": b})
    t = r.trades[0]
    assert t.why == "손절" and t.n_filled == 3
    q_each = 10_000 * 0.4 * 5 / 98.0 / 3
    assert t.pnl == pytest.approx(q_each * ((95 - 99) + (95 - 98) + (95 - 97)))
    assert t.r == pytest.approx(-1.0)


def test_new_fill_cannot_take_profit_in_same_bar():
    b = bars([100, 100, 100], h=[100, 104, 100], l=[100, 98.9, 100])     # 99 체결 + 고가 104
    r = sim({T0: plan()}, {"AAA": b})
    assert r.trades[0].tp_hits == 0 and r.trades[0].why == "기간 종료"


def test_split_take_profit_then_breakeven_from_next_bar():
    # 봉1: 99 체결. 봉2: 103 닿음 → 절반 익절, 남은 분할 취소, 같은 봉에서 저가 98.5 여도 본전은 다음 봉부터.
    # 봉3: 저가 98.9 → 본전(99) 손절
    b = bars([100, 100, 101, 100], h=[100, 100, 103.5, 100], l=[100, 98.9, 98.5, 98.9])
    r = sim({T0: plan()}, {"AAA": b})
    t = r.trades[0]
    q = 10_000 * 0.4 * 5 / 98.0 / 3
    assert t.n_filled == 1 and t.tp_hits == 1 and t.why == "본전"
    assert t.pnl == pytest.approx(q / 2 * (103 - 99))            # 남은 절반은 본전
    # 98 분할은 첫 익절 뒤 취소돼서 봉2 저가 98.5 에도, 봉3 에도 체결되지 않는다(98.5 > 98 이기도 함)


def test_all_take_profits_close_trade():
    b = bars([100, 100, 104, 107], h=[100, 100, 104, 107], l=[100, 98.9, 103.5, 106])
    r = sim({T0: plan()}, {"AAA": b})
    t = r.trades[0]
    q = 10_000 * 0.4 * 5 / 98.0 / 3
    assert t.why == "익절" and t.tp_hits == 2
    assert t.pnl == pytest.approx(q / 2 * (103 - 99) + q / 2 * (106 - 99))


def test_short_ladder_mirror():
    p = plan(side="short", entries=(101, 102, 103), stop=105.0, tps=(97, 94))
    b = bars([100, 100, 98, 95], h=[100, 101.2, 99, 95], l=[100, 100, 96.5, 93])
    r = sim({T0: p}, {"AAA": b})
    t = r.trades[0]
    q = 10_000 * 0.4 * 5 / 102.0 / 3
    assert t.side == "short" and t.why == "익절" and t.n_filled == 1
    assert t.pnl == pytest.approx(q / 2 * (101 - 97) + q / 2 * (101 - 94))


def test_only_one_symbol_at_a_time():
    a = bars([100] * 20, l=[100] + [98.9] * 19)                  # AAA 99 체결 뒤 계속 보유
    bb = bars([50] * 20, l=[50] + [40] * 19)
    plans = {T0: plan("AAA"), T0 + DAY_MS: plan("BBB", entries=(49, 48, 47), stop=45, tps=(55,)),
             T0 + 2 * DAY_MS: plan("BBB", entries=(49, 48, 47), stop=45, tps=(55,))}
    r = sim(plans, {"AAA": a, "BBB": bb})
    assert {t.symbol for t in r.trades} == {"AAA"} and len(r.trades) == 1
    assert set(r.curve.holding) <= {"AAA", ""}


def test_expiry_and_opportunity_gone():
    # 분할에 안 닿고 3일 → 취소. 다음 계획은 첫 익절가에 먼저 닿아 취소
    n = 6 * 8
    b = bars([100] * n, h=[100] * 20 + [104] * (n - 20), l=[100] * n)
    plans = {T0: plan(), T0 + 3 * DAY_MS: plan(ts=T0 + 3 * DAY_MS)}
    r = sim(plans, {"AAA": b})
    assert r.trades == []
    assert r.plans["유효기간 만료"] == 1 and r.plans["기회 소멸(첫 익절가 먼저)"] == 1


def test_liquidation_before_far_stop_and_skip_rule():
    # 30배: 첫 분할 99 에서 손절 90 은 9% 밖 → 강제청산(99 × (1 − 1/30 + 0.01) ≈ 96.7)이 먼저
    p = plan(entries=(99, 98, 97), stop=90.0)
    b = bars([100, 100, 100], l=[100, 98.9, 95])
    r = sim({T0: p}, {"AAA": b}, lev=30, liq_rule="off")
    t = r.trades[0]
    assert t.why == "강제청산" and t.pnl == pytest.approx(-t.margin)
    r2 = sim({T0: [p]}, {"AAA": b}, lev=30, liq_rule="skip")
    assert r2.trades == [] and r2.plans["강제청산 위험으로 포기한 후보"] == 1
    # 5배면 손절이 안쪽이라 그대로 건다
    assert ls.liq_safe(p, 5) and not ls.liq_safe(p, 30)


def test_skip_rule_falls_back_to_next_candidate_and_big_leverage():
    far = plan("BTCUSDT", entries=(99, 98, 97), stop=90.0)
    ok = plan("AAA")
    fn = ls.lev_fn("big30")
    assert fn("BTCUSDT") == 30 and fn("AAA") == 5 and ls.lev_fn("all5")("BTCUSDT") == 5
    b = bars([100, 100, 100], l=[100, 98.9, 100])
    r = sim({T0: [far, ok]}, {"AAA": b, "BTCUSDT": b}, lev=fn)
    assert r.trades[0].symbol == "AAA" and r.trades[0].leverage == 5 and r.plans["2등 이하 후보로 건 계획"] == 1


def test_fees_and_funding():
    b = bars([100, 100, 100], l=[100, 98.9, 100])
    fund = {"AAA": (np.array([T0 + 2 * H4_MS]), np.array([0.001]))}
    r = sim({T0: plan()}, {"AAA": b}, maker=0.0002, taker=0.0005, slip_bps=5, funding=fund)
    t = r.trades[0]
    q = 10_000 * 0.4 * 5 / 98.0 / 3
    assert t.funding == pytest.approx(-0.001 * q * 100)           # 롱은 양수 펀딩에 낸다
    exit_px = 100 * (1 - 0.0005)
    assert t.fee == pytest.approx(0.0002 * q * 99 + 0.0005 * q * exit_px)
    assert r.curve.equity.iloc[-1] == pytest.approx(10_000 + t.pnl)


def test_sizing_uses_40pct_margin_of_current_equity():
    b = bars([100, 100, 100, 100], l=[100, 96.9, 100, 100])       # 3분할 모두 체결
    r = sim({T0: plan()}, {"AAA": b}, lev=5)
    t = r.trades[0]
    assert t.notional == pytest.approx(10_000 * 0.4 * 5)
    assert t.margin == pytest.approx(10_000 * 0.4)


def test_grid_within_limit_and_neighbors():
    assert len(ls.combos()) <= 20
    nb = ls.neighbors({"window_days": 21, "n_splits": 4, "min_rr": 1.5})
    assert len(nb) == 5 and {"window_days": 14, "n_splits": 4, "min_rr": 1.5} in nb
