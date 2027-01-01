"""포트폴리오 백테스트기: 가짜 봉·가짜 전략으로 한도·복리·중단·갭 체결·펀딩 부호를 확인한다 (네트워크 없음)."""
import io
import zipfile

import numpy as np
import pandas as pd
import pytest

from trading import portfolio as pf
from trading.strategies.base import Signal

H = 3_600_000
TF = 4 * H
T0 = 1_735_689_600_000          # 2025-01-01 00:00 UTC


class FakeStrat:
    """df 의 sig 열(+1 롱 / -1 숏 / 0 없음)과 stop_pct·tp_pct 로 신호를 낸다."""
    name = "fake"
    warmup = 0

    def __init__(self, stop_pct=0.05, tp_pct=None):
        self.stop_pct, self.tp_pct = stop_pct, tp_pct

    def prepare(self, df):
        return df

    def signal_from_row(self, r):
        if not getattr(r, "sig", 0):
            return None
        sg = 1 if r.sig > 0 else -1
        tp = None if self.tp_pct is None else r.close * (1 + sg * self.tp_pct)
        return Signal("long" if sg > 0 else "short", r.close, r.close * (1 - sg * self.stop_pct), tp, "test")


def bars(o, h=None, l=None, c=None, sig=None, qv=1e9, t0=T0):
    n = len(o)
    o = np.asarray(o, float)
    df = pd.DataFrame({"open": o, "high": o if h is None else h, "low": o if l is None else l,
                       "close": o if c is None else c, "volume": 1.0, "quote_volume": qv,
                       "sig": np.zeros(n) if sig is None else sig},
                      index=pd.Index(t0 + np.arange(n) * TF, name="ts"))
    return df


RC = {"risk_per_trade": 0.01, "max_leverage": 5, "max_notional_per_trade": 1.0, "max_open_positions": 3,
      "max_margin_usage": 0.5, "daily_loss_limit": 0.5, "max_drawdown": 0.9}


def run(data, rc=None, strat=None, **kw):
    mk = pf.prepare_market(data, strat or FakeStrat(), TF)
    kw.setdefault("fee", 0.0)
    kw.setdefault("slip_bps", 0)
    return pf.simulate(mk, {**RC, **(rc or {})}, capital=10_000, **kw)


def test_concurrent_position_and_margin_limits():
    # 6종목이 같은 시각에 롱 신호 → 동시 2개까지만, 증거금 합계 ≤ 한도
    data = {f"S{k}USDT": bars([100] * 10, sig=[1] + [0] * 9, qv=1e9 - k) for k in range(6)}
    res = run(data, {"max_open_positions": 2, "max_margin_usage": 0.3})
    assert len(res.trades) == 2
    assert res.curve.open_positions.max() == 2
    assert sum(t.margin for t in res.trades) <= 0.3 * 10_000 + 1e-6
    # 기본 순서: 24h 거래대금 큰 순 → S0, S1
    assert {t.symbol for t in res.trades} == {"S0USDT", "S1USDT"}
    assert res.skips.get("슬롯 없음") == 4


def test_volume_filter_blocks_thin_symbol():
    data = {"THINUSDT": bars([100] * 10, sig=[0] * 6 + [1] + [0] * 3, qv=1e6)}
    res = run(data, min_qv_24h=20e6)
    assert not res.trades and res.skips.get("24h 거래대금 미달") == 1


def test_compounding_sizes_from_current_equity():
    # 익절 두 번: 두 번째 거래의 계획 위험액은 늘어난 자산 기준
    o = [100, 100, 100, 100, 100, 100, 100, 100]
    h = [100, 100, 111, 100, 100, 111, 100, 100]
    sig = [1, 0, 0, 1, 0, 0, 0, 0]
    data = {"AUSDT": bars(o, h=h, sig=sig)}
    res = run(data, strat=FakeStrat(stop_pct=0.05, tp_pct=0.10), rc={"max_leverage": 20, "max_margin_usage": 1.0})
    t1, t2 = res.trades
    assert t1.why == "익절" and t2.why == "익절"
    assert t1.risk_usd == pytest.approx(100.0)                      # 10,000 × 1%
    assert t2.risk_usd == pytest.approx((10_000 + t1.pnl) * 0.01)   # 복리
    assert t2.risk_usd > t1.risk_usd
    assert res.curve.equity.iloc[-1] == pytest.approx(10_000 + t1.pnl + t2.pnl)


def test_gap_through_stop_fills_at_open():
    # 롱 진입 100, 손절 95, 다음 봉 시가 90 으로 갭 → 90 에 체결
    o = [100, 100, 90, 90]
    data = {"GUSDT": bars(o, sig=[1, 0, 0, 0])}
    res = run(data, rc={"max_leverage": 20, "max_margin_usage": 1.0})
    (t,) = res.trades
    assert t.why == "손절(갭)" and t.exit == pytest.approx(90)
    assert t.r == pytest.approx(-2.0)                 # 손절폭 5 인데 10 잃음


def test_stop_inside_bar_fills_at_stop_and_stop_wins_tie():
    o = [100, 100, 100, 100]
    h = [100, 100, 120, 100]
    l = [100, 100, 80, 100]
    data = {"TUSDT": bars(o, h=h, l=l, sig=[1, 0, 0, 0])}
    res = run(data, strat=FakeStrat(0.05, 0.10), rc={"max_leverage": 20, "max_margin_usage": 1.0})
    (t,) = res.trades
    assert t.why == "손절" and t.exit == pytest.approx(95)


def test_isolated_loss_capped_at_margin_liquidation():
    # 손절 40%, 명목 2,500 / 슬롯 1,000 → 레버리지 3 → 강제청산가(≈-32%)가 손절보다 먼저. 손실 = 증거금
    o = [100, 100, 100, 100]
    l = [100, 100, 50, 100]
    data = {"LUSDT": bars(o, l=l, sig=[1, 0, 0, 0])}
    res = run(data, strat=FakeStrat(0.40), rc={"risk_per_trade": 0.10, "max_leverage": 5,
                                               "max_margin_usage": 0.1, "max_open_positions": 1})
    (t,) = res.trades
    assert t.leverage == 3 and t.why == "강제청산"
    assert t.pnl == pytest.approx(-t.margin)


def test_daily_loss_limit_blocks_rest_of_day_then_resumes():
    # 00:00 봉 신호 → 04:00 진입 → 04:00 봉에서 손절(자산 -5%) → 그날 남은 신호 차단, 다음 날 재개
    n = 12
    o = [100.0] * n
    l = [100.0] * n
    l[1] = 80
    sig = [0] * n
    sig[0] = 1
    sig[2] = 1          # 같은 날 08:00 신호 → 막혀야 함
    sig[6] = 1          # 다음 날 00:00 신호 → 허용
    data = {"DUSDT": bars(o, l=l, sig=sig)}
    res = run(data, strat=FakeStrat(0.05), rc={"risk_per_trade": 0.05, "daily_loss_limit": 0.03,
                                               "max_leverage": 20, "max_margin_usage": 1.0})
    assert res.blocked_days == ["2025-01-01"]
    assert [pd.Timestamp(t.entry_ts, unit="ms").strftime("%m-%d %H") for t in res.trades] == ["01-01 04", "01-02 04"]
    assert res.halted is None


def test_max_drawdown_halts_forever_and_records_date():
    # 손절 두 번(각 -10%)으로 낙폭 15% 넘김 → 중단, 이후 신호 무시
    n = 20
    o = [100.0] * n
    l = [100.0] * n
    l[1] = l[4] = 80
    sig = [0] * n
    sig[0] = sig[3] = sig[8] = sig[12] = 1
    data = {"MUSDT": bars(o, l=l, sig=sig)}
    res = run(data, strat=FakeStrat(0.05), rc={"risk_per_trade": 0.10, "max_drawdown": 0.15,
                                               "max_leverage": 20, "max_margin_usage": 1.0, "max_notional_per_trade": 5})
    assert len(res.trades) == 2
    assert res.halted == "2025-01-01"
    assert pf.metrics(res)["halted"] == "2025-01-01"
    assert pf.metrics(res)["longest_stop_streak"] == 2


def test_funding_sign_long_pays_short_receives():
    o = [100.0] * 6
    fund_t = np.array([T0 + 2 * TF, T0 + 3 * TF], np.int64)   # 진입(T0+TF) 뒤 두 번 정산
    fund = {"LONGUSDT": (fund_t, np.array([0.001, 0.001])), "SHORTUSDT": (fund_t, np.array([0.001, 0.001]))}
    data = {"LONGUSDT": bars(o, sig=[1, 0, 0, 0, 0, 0]), "SHORTUSDT": bars(o, sig=[-1, 0, 0, 0, 0, 0])}
    res = run(data, rc={"max_leverage": 20, "max_margin_usage": 1.0}, funding=fund)
    by = {t.symbol: t for t in res.trades}
    lt, st = by["LONGUSDT"], by["SHORTUSDT"]
    assert lt.funding == pytest.approx(-2 * 0.001 * lt.qty * 100)
    assert st.funding == pytest.approx(+2 * 0.001 * st.qty * 100)
    assert lt.pnl == pytest.approx(lt.funding) and st.pnl == pytest.approx(st.funding)


def test_fees_and_slippage_reduce_equity():
    o = [100.0] * 6
    data = {"FUSDT": bars(o, sig=[1, 0, 0, 0, 0, 0])}
    a = run(data)
    b = run(data, fee=0.0005, slip_bps=5)
    assert a.curve.equity.iloc[-1] == pytest.approx(10_000)
    assert b.curve.equity.iloc[-1] < 10_000
    assert pf.metrics(b)["fees"] > 0


def test_same_side_risk_limit_optional():
    data = {f"S{k}USDT": bars([100] * 6, sig=[1, 0, 0, 0, 0, 0], qv=1e9 - k) for k in range(3)}
    rc = {"max_leverage": 20, "max_margin_usage": 1.0}
    assert len(run(data, rc).trades) == 3                          # 기본: 꺼짐
    assert len(run(data, rc, same_side_risk=0.02).trades) == 2     # 1% × 2 까지만


def test_metrics_and_monthly_table():
    o = list(np.linspace(100, 130, 200))
    data = {"XUSDT": bars(o, sig=[1] + [0] * 199)}
    res = run(data, strat=FakeStrat(0.05))
    m = pf.metrics(res)
    assert m["final_equity"] > 10_000 and m["total_return_pct"] > 0 and m["max_dd_pct"] <= 0
    tbl = pf.monthly_returns(res)
    assert list(tbl.index) == [2025] and 1 in tbl.columns


def test_profiles_file_has_requested_values():
    base = {"risk_per_trade": 0.005, "max_leverage": 3, "max_notional_per_trade": 1.0, "max_open_positions": 3,
            "max_margin_usage": 0.5, "daily_loss_limit": 0.03, "max_drawdown": 0.15}
    profs, sim = pf.load_profiles(base)
    want = {"conservative": (0.005, 3, 3, 0.5, 0.03, 0.15), "aggressive_a": (0.01, 5, 5, 0.7, 0.06, 0.30),
            "aggressive_b": (0.02, 10, 5, 0.8, 0.10, 0.50), "aggressive_c": (0.03, 20, 8, 0.9, 0.15, 1.0)}
    keys = ("risk_per_trade", "max_leverage", "max_open_positions", "max_margin_usage", "daily_loss_limit", "max_drawdown")
    for k, v in want.items():
        assert tuple(profs[k][x] for x in keys) == v
        assert profs[k]["max_notional_per_trade"] == 1.0
    assert sim["same_side_risk_limit"] is None


def test_parse_funding_zip_rounds_time():
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("X-fundingRate-2026-11.csv",
                   "calc_time,funding_interval_hours,last_funding_rate\n1793491200000,8,0.0001\n1793520000003,8,-0.0002\n")
    df = pf.parse_funding_zip(buf.getvalue())
    assert list(df.ts) == [1793491200000, 1793520000000]
    assert list(df.rate) == [0.0001, -0.0002]
    assert pf.funding_label(None) == "펀딩 미반영"
    assert pf.funding_label({"symbol_months": 2, "with_funding": 2}) == "펀딩 반영"


def test_random_order_is_reproducible_and_respects_limits():
    data = {f"S{k}USDT": bars([100] * 10, sig=[1] + [0] * 9, qv=1e9 - k) for k in range(6)}
    a = run(data, {"max_open_positions": 2}, order_seed=1)
    b = run(data, {"max_open_positions": 2}, order_seed=1)
    assert [t.symbol for t in a.trades] == [t.symbol for t in b.trades] and len(a.trades) == 2


# ---------------------------------------------------------------- 트레일링·일봉·거래량 0·기간 시작 (2027-01-01 추가)

from trading import research  # noqa: E402
from trading.strategies import DailyTrend, TrendBreakout  # noqa: E402

DAY = pf.DAY_MS


def _synth(seed, n=900):
    rng = np.random.default_rng(seed)
    c = 100 * np.exp(np.cumsum(rng.normal(0, 0.02, n)))
    o = np.r_[c[0], c[:-1]] * (1 + rng.normal(0, 0.003, n))
    h = np.maximum(o, c) * (1 + rng.uniform(0, 0.015, n))
    l = np.minimum(o, c) * (1 - rng.uniform(0, 0.015, n))
    return pd.DataFrame({"open": o, "high": h, "low": l, "close": c, "volume": 1.0,
                         "quote_volume": rng.uniform(1e7, 1e8, n)}, index=pd.Index(T0 + np.arange(n) * TF, name="ts"))


@pytest.mark.parametrize("seed,equity,n,exits,funding", [
    (None, 9151.922958423398, 111, {"손절": 70, "익절": 36, "손절(갭)": 2, "기간 종료": 3}, 45.611258210385536),
    (3, 14356.790437049214, 106, {"손절": 61, "익절": 41, "손절(갭)": 1, "기간 종료": 3}, 161.56337523467306),
])
def test_trend_breakout_regression_unchanged(seed, equity, n, exits, funding):
    """트레일링·일봉 지원 추가 전 코드로 뽑은 값과 같아야 한다(trend_breakout 은 trailing=False)."""
    data = {f"S{k}USDT": _synth(k) for k in range(8)}
    ft = T0 + np.arange(0, 900 * TF, 8 * H, dtype=np.int64)
    fund = {s: (ft, np.full(len(ft), 0.0001)) for s in data}
    strat = TrendBreakout(ema_fast=10, ema_slow=30, breakout_lookback=10, atr_period=14, stop_atr=2.0, take_profit_atr=4.0)
    mk = pf.prepare_market(data, strat, TF)
    assert mk.strat is None and not mk.rows
    rc = {"risk_per_trade": 0.02, "max_leverage": 10, "max_notional_per_trade": 1.0, "max_open_positions": 3,
          "max_margin_usage": 0.8, "daily_loss_limit": 0.1, "max_drawdown": 0.9}
    r = pf.simulate(mk, rc, 10_000, 0.0005, 5, fund, 2e7, None, 0.01, 5.0, order_seed=seed)
    assert r.curve.equity.iloc[-1] == pytest.approx(equity, rel=1e-12)
    assert len(r.trades) == n and pf.metrics(r)["exits"] == exits
    assert sum(t.funding for t in r.trades) == pytest.approx(funding, rel=1e-12)


def dbars(p, spread=0.002, t0=T0, qv=1e9):
    p = np.asarray(p, float)
    return pd.DataFrame({"open": p, "high": p * (1 + spread), "low": p * (1 - spread), "close": p,
                         "volume": 1.0, "quote_volume": qv},
                        index=pd.Index(t0 + np.arange(len(p)) * DAY, name="ts", dtype="int64"))


RC_BIG = {"max_leverage": 20, "max_margin_usage": 1.0, "max_open_positions": 1}


def drun(data, strat, **kw):
    mk = pf.prepare_market(data, strat, DAY, start_ms=kw.pop("start_ms", None))
    kw.setdefault("fee", 0.0)
    kw.setdefault("slip_bps", 0)
    return pf.simulate(mk, {**RC, **RC_BIG}, capital=10_000, **kw)


def test_daily_trend_trailing_locks_profit_without_take_profit():
    p = list(100 * 1.02 ** np.arange(60)) + [100 * 1.02 ** 59 * 0.7] * 3
    res = drun({"AUSDT": dbars(p)}, DailyTrend(breakout_days=20, k=3))
    t = res.trades[0]
    assert t.why in ("트레일링", "손절(갭)") and t.r > 0 and t.pnl > 0
    assert t.stop < t.entry                      # 기록은 최초 손절(R 기준)


def test_trailing_matches_research_simulator():
    """시가 = 직전 종가인 봉(평행이동 0)에서 portfolio 와 research 시뮬레이터의 청산 가격·시각·사유가 같다."""
    rng = np.random.default_rng(7)
    p = list(100 * np.exp(np.cumsum(rng.normal(0.004, 0.03, 400))))
    df = dbars(p, spread=0.01)
    s = DailyTrend(breakout_days=20, k=3)
    rt = research.simulate(df, s, "AUSDT", 0, 10 ** 15, DAY, 0.0, 0)
    res = drun({"AUSDT": df}, s)
    assert len(rt) >= 3
    got = [(t.entry_ts, round(t.exit, 8), t.why) for t in res.trades]
    # research 는 봉 안 청산 시각을 봉 끝으로, portfolio 는 봉 시작으로 기록한다 → 봉 시작으로 맞춤
    want = [(x.entry_ts, round(x.exit, 8), x.why if x.why != "기간 종료" else "기간 종료")
            for x in rt]
    want_ts = [x.exit_ts - (0 if x.why in ("손절(갭)", "익절(갭)") else DAY) for x in rt]
    assert got == want
    assert [t.exit_ts for t in res.trades][:-1] == want_ts[:-1]


class WobbleTrail(FakeStrat):
    """트레일링 규칙 점검용: 봉 마감 때 손절 후보 = 그 봉 종가 × 0.99 (불리한 값도 섞임)."""
    trailing = True

    def trail_stop(self, r, side, stop, best):
        return r.close * 0.99 if side == "long" else r.close * 1.01


def test_trailing_applies_from_next_bar_and_only_moves_favorably():
    # 0: 신호(100, 손절 95) → 1: 진입. 1봉 종가 110 → 손절 108.9 (2봉부터).
    # 1봉 저가 100 은 108.9 아래지만 같은 봉에는 적용 안 됨. 2봉 종가 109 → 후보 107.91 (불리) → 108.9 유지.
    # 3봉 저가 105 → 108.9 에 트레일링 청산.
    o = [100, 100, 110, 110, 105]
    c = [100, 110, 109, 106, 105]
    h = [100, 110, 110, 110, 105]
    l = [100, 100, 109, 105, 105]
    sig = [1, 0, 0, 0, 0]
    data = {"WUSDT": bars(o, h=h, l=l, c=c, sig=sig)}
    mk = pf.prepare_market(data, WobbleTrail(0.05), TF)
    res = pf.simulate(mk, {**RC, **RC_BIG}, 10_000, fee=0.0, slip_bps=0)
    (t,) = res.trades
    assert t.why == "트레일링" and t.exit == pytest.approx(108.9)
    assert t.exit_ts == T0 + 3 * TF and t.stop == pytest.approx(95)


def test_trailing_short_side_and_nan_keeps_stop():
    class NanTrail(FakeStrat):
        trailing = True

        def trail_stop(self, r, side, stop, best):
            return float("nan")

    o = [100, 100, 100, 100]
    h = [100, 100, 104, 100]
    data = {"NUSDT": bars(o, h=h, sig=[-1, 0, 0, 0])}
    mk = pf.prepare_market(data, NanTrail(0.05), TF)
    res = pf.simulate(mk, {**RC, **RC_BIG}, 10_000, fee=0.0, slip_bps=0)
    (t,) = res.trades
    assert t.why == "기간 종료"                     # 손절 105 그대로, 104 는 안 닿음
    # 숏 트레일링: 종가 90 → 후보 90.9 로 내려감 → 다음 봉 고가 92 에 청산
    o = [100, 100, 90, 90]
    c = [100, 90, 90, 90]
    h = [100, 100, 92, 90]
    l = [100, 90, 90, 90]
    mk = pf.prepare_market({"SUSDT": bars(o, h=h, l=l, c=c, sig=[-1, 0, 0, 0])}, WobbleTrail(0.05), TF)
    (t,) = pf.simulate(mk, {**RC, **RC_BIG}, 10_000, fee=0.0, slip_bps=0).trades
    assert t.why == "트레일링" and t.exit == pytest.approx(90.9) and t.pnl > 0


def test_zero_volume_bars_dropped():
    df = bars([100] * 10, sig=[0] * 5 + [1] + [0] * 4)
    df.loc[df.index[5:], "volume"] = 0.0              # 신호 봉부터 거래 정지
    res = run({"ZUSDT": df})
    assert not res.trades
    mk = pf.prepare_market({"ZUSDT": df}, FakeStrat(), TF)
    assert len(mk.bars["ZUSDT"].ts) == 5
    mk2 = pf.prepare_market({"ZUSDT": df}, FakeStrat(), TF, drop_zero_volume=False)
    assert len(mk2.bars["ZUSDT"].ts) == 10


def test_start_ms_uses_earlier_bars_only_for_indicators():
    p = 100 * 1.01 ** np.arange(120)
    df = dbars(p)
    start = int(df.index[80])
    res = drun({"AUSDT": df}, DailyTrend(breakout_days=20, k=3), start_ms=start)
    assert res.trades and all(t.entry_ts >= start for t in res.trades)
    assert res.trades[0].entry_ts == start            # 시작 직전 봉의 신호 → 시작 봉 시가 진입
    assert res.curve.ts.iloc[0] == start              # 자산 곡선은 시작 시각부터(직전 봉 마감)


def test_to_portfolio_funding_rounds_and_dedupes():
    f = pd.Series([0.0001, 0.0001, -0.0002], index=pd.Index([1793491200000, 1793491200002, 1793520000003]))
    out = research.to_portfolio_funding({"XUSDT": f, "EMPTY": pd.Series(dtype=float)})
    t, r = out["XUSDT"]
    assert list(t) == [1793491200000, 1793520000000] and list(r) == [0.0001, -0.0002]
    assert "EMPTY" not in out
