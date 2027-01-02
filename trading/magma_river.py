"""MAGMAUSDT·RIVERUSDT 두 종목 분할 롱·숏 분석 (회장 지시 2027-01-02).

  python3 -m trading.magma_river            # 1부 + 2부 전부, data/research/magma_river.json 저장

1부 '사후 최적' (결과를 알고 고른 이론상 최대치, 미래에 재현 불가)
- 4시간 봉 지그재그(고가·저가 기준, 반전 30% 이상)로 스윙을 찾는다.
- 스윙마다 분할 사다리를 '결과를 알고' 놓는다. 롱(저점 L → 고점 H):
  분할가 n 개 = L×(1+z_e) ~ L×1.002 같은 간격, 손절 = 마지막 분할 × 0.97,
  익절 m 개 = H×(1−z_t) ~ H×0.998 같은 간격. 직전 반대 스윙 뒤 첫 UTC 0시에 건다. 숏은 위아래 반대.
  n∈{3,4,5}, m∈{2,3}, z_e·z_t∈{3,5,10,15,20}% 중 1배 수익이 가장 큰 것을 스윙별로 고른다.
- 체결·비용은 ladder_sim.simulate 와 같다(지정가 메이커 0.02%, 손절 테이커 0.05%+슬리피지 5bp, 실제 펀딩, 격리 강제청산).
- '스윙마다 완벽히 갈아탔다면' = 지그재그 꼭짓점에서 정확히 반대로 갈아탄 누적(메이커 수수료 양쪽 + 실제 펀딩).

2부 규칙 기반 격자 96조합 (결과 보기 전에 고정, 아래 GRID)
- 판단: 일봉 마감(UTC 0시)마다, 포지션도 걸린 계획도 없을 때만. 닫힌 일봉만 쓴다.
- 진입 기준(분석 창 30일, 회장 '2주~한 달' 지시):
  dd  : 롱 = 종가 ≤ 30일 고가 × 0.75 / 숏 = 종가 ≥ 30일 저가 × 1.25.  첫 분할 = 종가 ∓ 0.25 ATR
  sr  : 지지 = 전날까지 30일 저가, 저항 = 전날까지 30일 고가. 롱 = 지지 < 종가 ≤ 지지 + 1.5 ATR, 첫 분할 = 지지.
        숏 = 저항 − 1.5 ATR ≤ 종가 < 저항, 첫 분할 = 저항
  rsi : 롱 = RSI14 ≤ 30 / 숏 = RSI14 ≥ 70. 첫 분할 = 종가 ∓ 0.25 ATR
  ma  : 롱 = 종가 ≤ MA20 − 2 ATR / 숏 = 종가 ≥ MA20 + 2 ATR. 첫 분할 = 종가 ∓ 0.25 ATR
- 분할 n 개, 간격 spacing × ATR(일봉 ATR14), 수량 같음. 손절 = 마지막 분할 ∓ 0.5 ATR.
- 익절(평균 진입가 기준): 2분할 = +1.5, +3 ATR / 3분할 = +1, +2, +3 ATR.
- 방향 both 에서 롱·숏이 같은 날 둘 다 나오면 롱을 쓴다.
- 계획 유효 3일, 최대 보유 30일, 첫 익절 뒤 남은 분할 취소·손절 본전 (ladder_sim 규칙 그대로).
- 증거금 = 자산 × 40%(회장 규칙), 레버리지 1배·5배. 강제청산은 실제로 일어나게 둔다(liq_rule='off').
"""
from __future__ import annotations

import itertools
import json
from dataclasses import asdict

import numpy as np
import pandas as pd

from . import archive, research
from .config import DATA_DIR
from .ladder_sim import MAKER_FEE, MMR, Bars, metrics, simulate
from .strategies.sr_ladder import DAY_MS, H4_MS, LadderPlan, daily_atr

SYMBOLS = {"MAGMAUSDT": "2025-12", "RIVERUSDT": "2025-10"}   # 상장 달
END_MONTH = "2026-12"
TAKER, SLIP_BPS = 0.0005, 5          # config.yaml backtest 값과 같음
ZZ_THR = 0.30
CAPITAL = 10_000.0

# 1부 사후 탐색 격자
H_N, H_M, H_Z = [3, 4, 5], [2, 3], [0.03, 0.05, 0.10, 0.15, 0.20]

# 2부 격자 (결과 보기 전 고정): 4 × 2 × 2 × 2 × 3 = 96
GRID = {"entry": ["dd", "sr", "rsi", "ma"], "n": [3, 5], "spacing": [0.5, 1.0], "tp": [2, 3],
        "direction": ["long", "short", "both"]}
LOOKBACK = 30
TP_STEPS = {2: [1.5, 3.0], 3: [1.0, 2.0, 3.0]}
STOP_ATR = 0.5
MARGIN_FRAC = 0.4
LEVS = [1, 5]


# ---------------------------------------------------------------- 데이터

def load(sym: str):
    df = archive.load_symbol(sym, "4h", archive.months(SYMBOLS[sym], END_MONTH))
    df = research.tradable(df)
    fund_raw, _, miss = research.load_funding(sym, archive.months(SYMBOLS[sym], END_MONTH))
    return df, research.daily(df), research.to_portfolio_funding({sym: fund_raw}), miss


def _d(ms) -> str:
    return pd.to_datetime(int(ms), unit="ms").strftime("%Y-%m-%d %H:%M")


# ---------------------------------------------------------------- 지그재그

def zigzag(high: np.ndarray, low: np.ndarray, thr: float = ZZ_THR) -> list[tuple[int, float, str]]:
    """[(봉 번호, 가격, 'H'|'L')]. 고가·저가 기준, 마지막 꼭짓점에서 thr 이상 반대로 가면 꼭짓점 확정.
    마지막 (확정 안 된) 꼭짓점도 넣는다."""
    n = len(high)
    if n == 0:
        return []
    piv = []
    hi_i, lo_i = 0, 0
    trend = 0   # 1 = 고점 찾는 중(상승), -1 = 저점 찾는 중
    for i in range(1, n):
        if trend >= 0 and high[i] >= high[hi_i]:
            hi_i = i
        if trend <= 0 and low[i] <= low[lo_i]:
            lo_i = i
        if trend == 0:
            if high[hi_i] >= low[lo_i] * (1 + thr) and hi_i > lo_i:
                piv.append((lo_i, low[lo_i], "L"))
                trend, lo_i = 1, i
            elif low[lo_i] <= high[hi_i] * (1 - thr) and lo_i > hi_i:
                piv.append((hi_i, high[hi_i], "H"))
                trend, hi_i = -1, i
        elif trend == 1 and low[i] <= high[hi_i] * (1 - thr):
            piv.append((hi_i, high[hi_i], "H"))
            trend, lo_i = -1, i
        elif trend == -1 and high[i] >= low[lo_i] * (1 + thr):
            piv.append((lo_i, low[lo_i], "L"))
            trend, hi_i = 1, i
    if trend == 1:
        piv.append((hi_i, high[hi_i], "H"))
    elif trend == -1:
        piv.append((lo_i, low[lo_i], "L"))
    return piv


def summary(df: pd.DataFrame, piv) -> dict:
    ts, h, l = df.index.to_numpy(np.int64), df.high.to_numpy(), df.low.to_numpy()
    swings = []
    for (i0, p0, k0), (i1, p1, k1) in zip(piv, piv[1:]):
        swings.append({"from": _d(ts[i0]), "to": _d(ts[i1]), "dir": "상승" if k1 == "H" else "하락",
                       "p0": p0, "p1": p1, "move_pct": round((p1 / p0 - 1) * 100, 1),
                       "days": round((ts[i1] - ts[i0]) / DAY_MS, 1)})
    return {"first_bar": _d(ts[0]), "listing_open": float(df.open.iloc[0]), "last_close": float(df.close.iloc[-1]),
            "last_bar": _d(ts[-1]), "ath": float(h.max()), "ath_time": _d(ts[h.argmax()]),
            "atl": float(l.min()), "atl_time": _d(ts[l.argmin()]), "bars_4h": len(df), "swings": swings}


# ---------------------------------------------------------------- 1부

def _next_midnight(ms: int) -> int:
    return (int(ms) // DAY_MS + 1) * DAY_MS


def mae_pct(bars: Bars, side: str, avg: float, t0: int, t1: int) -> float:
    """첫 체결 봉 ~ 청산 봉 사이 평균 진입가 대비 최대 역행(%, 음수)."""
    m = (bars.ts >= t0) & (bars.ts < t1)
    if not m.any():
        m = bars.ts == t0
    if side == "long":
        return round((bars.l[m].min() / avg - 1) * 100, 2)
    return round((1 - bars.h[m].max() / avg) * 100, 2)


def hindsight_plan(sym, side, start_ms, lo, hi, n, ze, m, zt) -> LadderPlan:
    if side == "long":
        entries = list(np.linspace(lo * (1 + ze), lo * 1.002, n))
        stop = entries[-1] * 0.97
        tps = list(np.linspace(hi * (1 - zt), hi * 0.998, m))
    else:
        entries = list(np.linspace(hi * (1 - ze), hi * 0.998, n))
        stop = entries[-1] * 1.03
        tps = list(np.linspace(lo * (1 + zt), lo * 1.002, m))
    return LadderPlan(side, entries, [1 / n] * n, stop, tps, 0, 0, 0, 0, 0, 0, symbol=sym, ts=start_ms)


def run_plan(plan, bars, fund, end_ms, lev, margin_frac=1.0, plan_days=3, max_hold=30):
    return simulate({plan.ts: [plan]}, {plan.symbol: bars}, plan.ts, end_ms, lev, capital=CAPITAL,
                    margin_frac=margin_frac, maker=MAKER_FEE, taker=TAKER, slip_bps=SLIP_BPS, funding=fund,
                    plan_days=plan_days, max_hold_days=max_hold, liq_rule="off")


def hindsight_swing(sym, bars, fund, piv, k, side):
    """piv[k] → piv[k+1] 스윙을 side 로 잡는 사후 최적 사다리. 롱은 k+1 이 고점, k 가 저점."""
    (i0, p0, _), (i1, p1, _) = piv[k], piv[k + 1]
    lo, hi = (p0, p1) if side == "long" else (p1, p0)
    # 사다리를 거는 시각 후보(UTC 0시만): 직전 반대 꼭짓점(piv[k-1]) 뒤 첫 0시, 이번 꼭짓점 봉이 있는 날 0시.
    # 직전 꼭짓점과 같은 날이면 그날 0시만 가능하다(이때는 더 낮은/높은 가격을 먼저 지나 손절될 수 있다
    # → '0시 사다리로 잡을 수 없는 스윙', 결과가 0 이하로 나온다).
    prev_t = bars.ts[piv[k - 1][0]] if k >= 1 else bars.ts[0]
    day0 = (int(bars.ts[i0]) // DAY_MS) * DAY_MS
    starts = sorted({s for s in (_next_midnight(prev_t), day0) if s <= bars.ts[i0]})
    t_end = int(bars.ts[i1]) + H4_MS
    end_ms = t_end + H4_MS
    best = None
    for start in starts:
        days = int((t_end - start) / DAY_MS) + 2
        for n, ze, m, zt in itertools.product(H_N, H_Z, H_M, H_Z):
            pl = hindsight_plan(sym, side, start, lo, hi, n, ze, m, zt)
            res = run_plan(pl, bars, fund, end_ms, 1, plan_days=days, max_hold=days + 1)
            if not res.trades:
                continue
            ret = res.curve.equity.iloc[-1] / CAPITAL - 1
            if best is None or ret > best[0]:
                best = (ret, pl, res, (n, ze, m, zt), start, days)
    if best is None:
        return None
    ret1, pl, res, (n, ze, m, zt), start, days = best
    res5 = run_plan(pl, bars, fund, end_ms, 5, plan_days=days, max_hold=days + 1)
    t, t5 = res.trades[0], res5.trades[0]
    return {"side": side, "swing_from": _d(bars.ts[i0]), "swing_to": _d(bars.ts[i1]), "lo": lo, "hi": hi,
            "swing_pct": round(abs(p1 / p0 - 1) * 100, 1), "placed": _d(start), "n": n, "z_entry": ze, "m": m,
            "z_tp": zt, "entries": [round(x, 6) for x in pl.entries], "tps": [round(x, 6) for x in pl.tps],
            "stop": round(pl.stop, 6), "avg_entry": round(t.avg_entry, 6), "filled": f"{t.n_filled}/{n}",
            "tp_hits": t.tp_hits, "first_fill": _d(t.entry_ts), "exit": _d(t.exit_ts), "why": t.why,
            "ret_1x_pct": round(ret1 * 100, 2),
            "ret_5x_pct": round((res5.curve.equity.iloc[-1] / CAPITAL - 1) * 100, 2), "why_5x": t5.why,
            "fee_pct": round(t.fee / CAPITAL * 100, 3), "funding_pct": round(t.funding / CAPITAL * 100, 3),
            "mae_pct": mae_pct(bars, side, t.avg_entry, t.entry_ts, t.exit_ts)}


def perfect_switch(bars: Bars, fund, piv) -> dict:
    """꼭짓점에서 정확히 갈아탐(메이커 수수료 진입·청산 각 1회, 실제 펀딩). 1배·5배 복리."""
    ft = fund
    e1 = e5 = 1.0
    rows = []
    for (i0, p0, k0), (i1, p1, k1) in zip(piv, piv[1:]):
        side = 1 if k1 == "H" else -1
        r = side * (p1 / p0 - 1)
        t0, t1 = bars.ts[i0], bars.ts[i1]
        fr = 0.0
        if ft:
            tt, rr = ft
            msk = (tt > t0) & (tt <= t1)
            fr = float(-side * rr[msk].sum())     # 명목가(진입가 기준) 대비 근사
        net = r + fr - 2 * MAKER_FEE    # 수수료: 진입·청산 각 명목가(진입가 기준 근사) × 0.02%
        e1 *= 1 + net
        e5 *= max(1 + 5 * net, 0.0)
        rows.append(net)
    return {"segments": len(rows), "mult_1x": e1, "mult_5x": e5, "avg_seg_pct": round(float(np.mean(rows)) * 100, 1)
            if rows else None}


def part1(sym, df, fund):
    bars = Bars.of(df)
    piv = zigzag(bars.h, bars.l)
    f = fund.get(sym)
    out = {"summary": summary(df, piv), "perfect": perfect_switch(bars, f, piv), "long": [], "short": []}
    for k in range(len(piv) - 1):
        side = "long" if piv[k + 1][2] == "H" else "short"
        r = hindsight_swing(sym, bars, fund, piv, k, side)
        if r:
            out[side].append(r)
    for s in ("long", "short"):
        out[s].sort(key=lambda x: -x["ret_1x_pct"])
    return out


# ---------------------------------------------------------------- 2부

def rsi(close: np.ndarray, n: int = 14) -> np.ndarray:
    d = np.diff(close, prepend=np.nan)
    up = pd.Series(np.where(d > 0, d, 0.0)).ewm(alpha=1 / n, adjust=False).mean()
    dn = pd.Series(np.where(d < 0, -d, 0.0)).ewm(alpha=1 / n, adjust=False).mean()
    rs = up / dn.replace(0, np.nan)
    out = (100 - 100 / (1 + rs)).to_numpy().copy()
    out[:n] = np.nan
    return out


def features(d1: pd.DataFrame) -> dict:
    h, l, c = (d1[k].to_numpy(float) for k in ("high", "low", "close"))
    s = lambda a: pd.Series(a)
    return {"ts": d1.index.to_numpy(np.int64), "close": c,
            "atr": daily_atr(h, l, c, 14),
            "hi_n": s(h).rolling(LOOKBACK).max().to_numpy(),          # 오늘 포함 30일
            "lo_n": s(l).rolling(LOOKBACK).min().to_numpy(),
            "res": s(h).shift(1).rolling(LOOKBACK).max().to_numpy(),  # 전날까지 30일
            "sup": s(l).shift(1).rolling(LOOKBACK).min().to_numpy(),
            "ma20": s(c).rolling(20).mean().to_numpy(), "rsi": rsi(c)}


def _first(entry: str, side: str, F: dict, i: int) -> float | None:
    """진입 기준이 맞으면 첫 분할가, 아니면 None."""
    c, a = F["close"][i], F["atr"][i]
    sg = 1 if side == "long" else -1
    if entry == "dd":
        ok = c <= F["hi_n"][i] * 0.75 if sg > 0 else c >= F["lo_n"][i] * 1.25
        return c - sg * 0.25 * a if ok else None
    if entry == "sr":
        if sg > 0:
            return F["sup"][i] if F["sup"][i] < c <= F["sup"][i] + 1.5 * a else None
        return F["res"][i] if F["res"][i] - 1.5 * a <= c < F["res"][i] else None
    if entry == "rsi":
        ok = F["rsi"][i] <= 30 if sg > 0 else F["rsi"][i] >= 70
        return c - sg * 0.25 * a if ok else None
    if entry == "ma":
        ok = c <= F["ma20"][i] - 2 * a if sg > 0 else c >= F["ma20"][i] + 2 * a
        return c - sg * 0.25 * a if ok else None
    raise ValueError(entry)


def make_plan(sym, side, e1, a, p, ts) -> LadderPlan | None:
    sg = 1 if side == "long" else -1
    entries = [e1 - sg * k * p["spacing"] * a for k in range(p["n"])]
    stop = entries[-1] - sg * STOP_ATR * a
    if min(entries) <= 0 or stop <= 0:
        return None
    avg = float(np.mean(entries))
    tps = [avg + sg * s * a for s in TP_STEPS[p["tp"]]]
    if min(tps) <= 0:
        return None
    return LadderPlan(side, entries, [1 / p["n"]] * p["n"], stop, tps, 0, 0, 0, 0, 0, a, symbol=sym, ts=ts)


def rule_plans(sym: str, F: dict, p: dict) -> dict[int, list[LadderPlan]]:
    """{판단 시각(일봉 마감 ms): [계획]}. 일봉 i 는 ts+1일에 닫힌다 → 그 시각에 판단."""
    sides = ["long", "short"] if p["direction"] == "both" else [p["direction"]]
    out = {}
    for i in range(LOOKBACK, len(F["ts"])):
        a = F["atr"][i]
        if not np.isfinite(a) or a <= 0:
            continue
        C = int(F["ts"][i]) + DAY_MS
        for side in sides:
            e1 = _first(p["entry"], side, F, i)
            if e1 is None or not np.isfinite(e1):
                continue
            pl = make_plan(sym, side, e1, a, p, C)
            if pl:
                out[C] = [pl]
                break
    return out


def combos() -> list[dict]:
    keys = list(GRID)
    return [dict(zip(keys, v)) for v in itertools.product(*GRID.values())]


def label(p: dict) -> str:
    return f"{p['entry']}/n{p['n']}/sp{p['spacing']}/tp{p['tp']}/{p['direction']}"


def run_rule(sym, bars, fund, plans, start, end, lev) -> dict:
    res = simulate(plans, {sym: bars}, start, end, lev, capital=CAPITAL, margin_frac=MARGIN_FRAC,
                   maker=MAKER_FEE, taker=TAKER, slip_bps=SLIP_BPS, funding=fund, plan_days=3,
                   max_hold_days=30, liq_rule="off")
    m = metrics(res)
    keep = ["trades", "total_return_pct", "max_dd_pct", "win_rate", "avg_r", "pf_r", "max_dd_r", "liquidations",
            "funding", "fees"]
    return {k: m.get(k) for k in keep}


def part2(sym, df, d1, fund) -> dict:
    bars = Bars.of(df)
    F = features(d1)
    start = int(d1.index[LOOKBACK]) + DAY_MS
    end = int(df.index[-1]) + H4_MS
    mid = _next_midnight(start + (end - start) // 2) - DAY_MS
    rows = []
    for p in combos():
        plans = rule_plans(sym, F, p)
        row = {"label": label(p), "params": p, "plan_days": len(plans)}
        for lev in LEVS:
            row[f"full_{lev}x"] = run_rule(sym, bars, fund, plans, start, end, lev)
            row[f"h1_{lev}x"] = run_rule(sym, bars, fund, plans, start, mid, lev)
            row[f"h2_{lev}x"] = run_rule(sym, bars, fund, plans, mid, end, lev)
        rows.append(row)
    return {"start": _d(start), "mid": _d(mid), "end": _d(end), "rows": rows}


def dist(rows, key) -> dict:
    v = np.array([r[key]["total_return_pct"] if r[key].get("total_return_pct") is not None else 0.0 for r in rows])
    tr = np.array([r[key]["trades"] for r in rows])
    return {"combos": len(v), "with_trades": int((tr > 0).sum()), "profitable": int((v > 0).sum()),
            "profitable_share": round(float((v > 0).mean()), 3), "median_ret_pct": round(float(np.median(v)), 2),
            "mean_ret_pct": round(float(v.mean()), 2), "best": round(float(v.max()), 2),
            "worst": round(float(v.min()), 2)}


def oos_check(rows, lev=1, k=10, min_trades=3) -> dict:
    """앞 절반 1x 수익 상위 k(거래 min_trades 이상) → 뒤 절반 성과·순위. 전 조합 앞·뒤 순위 상관."""
    ret = lambda r, h: r[f"{h}_{lev}x"].get("total_return_pct") or 0.0
    ok = [r for r in rows if r[f"h1_{lev}x"]["trades"] >= min_trades]
    top = sorted(ok, key=lambda r: -ret(r, "h1"))[:k]
    h2 = sorted(rows, key=lambda r: -ret(r, "h2"))
    rank2 = {r["label"]: i + 1 for i, r in enumerate(h2)}
    a = pd.Series([ret(r, "h1") for r in rows]).rank()
    b = pd.Series([ret(r, "h2") for r in rows]).rank()
    return {"top": [{"label": r["label"], "h1_ret": ret(r, "h1"), "h1_trades": r[f"h1_{lev}x"]["trades"],
                     "h2_ret": ret(r, "h2"), "h2_trades": r[f"h2_{lev}x"]["trades"], "h2_rank": rank2[r["label"]]}
                    for r in top],
            "top_h2_profitable": sum(ret(r, "h2") > 0 for r in top), "top_n": len(top),
            "spearman_h1_h2": round(float(a.corr(b)), 3)}


def main(argv=None):
    out = {}
    for sym in SYMBOLS:
        df, d1, fund, miss = load(sym)
        print(f"== {sym} 4h {len(df)}봉, 일봉 {len(d1)}개, 펀딩 빠진 달 {miss}")
        p1 = part1(sym, df, fund)
        p2 = part2(sym, df, d1, fund)
        rows = p2["rows"]
        out[sym] = {"part1": p1, "part2": p2,
                    "dist": {k: dist(rows, k) for k in ("full_1x", "full_5x", "h1_1x", "h2_1x")},
                    "oos_1x": oos_check(rows, 1), "oos_5x": oos_check(rows, 5)}
        s = p1["summary"]
        print(f"상장 {s['first_bar']} 시가 {s['listing_open']} 최고 {s['ath']}({s['ath_time']}) "
              f"최저 {s['atl']}({s['atl_time']}) 스윙 {len(s['swings'])}개 완벽갈아타기 1x ×{p1['perfect']['mult_1x']:.3g}")
        for side in ("long", "short"):
            for r in p1[side][:3]:
                print(f"  {side} {r['swing_from']}→{r['swing_to']} 평단 {r['avg_entry']} 1x {r['ret_1x_pct']}% "
                      f"5x {r['ret_5x_pct']}% MAE {r['mae_pct']}%")
        top = sorted(rows, key=lambda r: -(r["full_1x"]["total_return_pct"] or 0))[:10]
        for r in top:
            print(f"  {r['label']:32s} 1x {r['full_1x']} | 5x {r['full_5x']['total_return_pct']}")
        print("  분포", out[sym]["dist"]["full_1x"], "앞→뒤", out[sym]["oos_1x"]["top_h2_profitable"],
              "/", out[sym]["oos_1x"]["top_n"], "상관", out[sym]["oos_1x"]["spearman_h1_h2"])
    path = DATA_DIR / "research" / "magma_river.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(out, ensure_ascii=False, indent=1, default=float))
    print("저장:", path)
    return out


if __name__ == "__main__":
    main()
