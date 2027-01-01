"""회장 설계 전략: 지지·저항 분할 지정가 사다리 (sr_ladder).

회장 설계 요지: 몇 시간 봉이 아니라 최근 2주~한 달의 거래량·지지선·저항선을 보고 진입한다.
동시 진입 없이 전 종목 중 가장 진입에 알맞은 1종목만, 지지선(롱)·저항선(숏)에 3~5분할 지정가를 건다.
손절은 마지막 분할가 너머, 익절은 다음 반대 레벨들에서 분할, 첫 익절 뒤 손절을 본전으로.

이 파일은 '계획(LadderPlan)'까지만 만든다. 체결·계좌 시뮬레이션은 trading/ladder_sim.py.
모든 계산은 닫힌 봉만 쓴다(판단 시각 T 이전에 시작해 T 이전에 끝난 봉). 규칙 전문은 company/strategies/sr_ladder.md.

레벨 찾기 (분석 창 = 최근 window_days 일의 4시간 봉)
1. 스윙 고점·저점: 4시간 봉 j 의 고가가 앞뒤 pivot_k 봉(자기 포함 2k+1봉) 중 최고면 스윙 고점, 저가가 최저면 스윙 저점.
   앞뒤 k 봉이 모두 닫혀 있어야 하므로 마지막 k 봉은 후보가 되지 못한다(미래 정보 없음).
2. 거래량 프로파일: 창의 최저가~최고가를 vp_bins 칸으로 나누고, 봉마다 거래대금을 그 봉의 저가~고가에 고르게 나눠 칸에 더한다.
   양옆 칸 이상이고 평균의 hvn_mult 배 이상인 칸(거래량 밀집 구간)의 가운데 가격도 레벨 후보로 넣는다.
3. 후보 가격을 정렬해 이웃 간격이 tol(= tol_atr × 일봉 ATR) 이하이면 한 덩어리로 묶는다.
   레벨 가격 = 덩어리 안 스윙 가격 평균(스윙이 없으면 거래량 칸 가운데 평균).
4. 강도 = 스윙 개수(터치 수) + 거래량 비율(레벨 ± tol/2 구간 거래대금 ÷ 고르게 퍼졌을 때 기대값). 강도 ≥ min_strength 만 쓴다.

계획 만들기 (롱 — 숏은 위아래를 뒤집는다)
- 지지선 = 현재가(마지막 종가)보다 아래이고 depth_atr × ATR 안에 있는 레벨, 가까운 순.
- 가장 가까운 지지선이 현재가에서 near_atr × ATR 안이어야 한다(지지선 근처일 때만).
- 분할가 n_splits 개: 지지선이 n 개 이상이면 가까운 n 개 레벨 가격. 적으면 가장 가까운 레벨~가장 깊은 레벨
  (레벨이 1개면 그 아래 tol 까지)을 같은 간격으로 나눈다. 분할 수량은 같게.
- 손절 = 가장 깊은 분할가 − stop_atr × ATR.
- 익절 = 현재가보다 위 레벨(저항선) 가까운 순 최대 max_tps 개, 수량은 같게 나눔. 저항선이 없으면 계획 없음.
- 손익비 rr = (익절가 평균 − 분할가 평균) ÷ (분할가 평균 − 손절가). rr < min_rr 이면 계획 없음.
- 점수 = rr × S ÷ (1 + D). S = 분할에 쓴 레벨들의 평균 강도, D = 현재가~첫 분할가 거리(ATR 단위).
  롱·숏이 둘 다 되면 점수가 큰 쪽. 전 종목 중 점수가 가장 큰 계획 하나만 건다(ladder_sim).
"""
from __future__ import annotations

from dataclasses import dataclass, field

import numpy as np
import pandas as pd

from .base import Signal, Strategy

DAY_MS = 86_400_000
H4_MS = 14_400_000


@dataclass
class Levels:
    price: np.ndarray      # 오름차순
    strength: np.ndarray
    pivots: np.ndarray     # 스윙 터치 수


@dataclass
class LadderPlan:
    side: str                      # long | short
    entries: list[float]           # 분할 지정가 (가까운 것부터)
    weights: list[float]           # 분할 수량 비율 (합 1)
    stop: float                    # 손절가 (필수)
    tps: list[float]               # 익절가 (가까운 것부터)
    rr: float
    strength: float
    dist_atr: float
    score: float
    close: float
    atr: float
    symbol: str = ""
    ts: int = 0                    # 판단 시각(ms, 일봉 마감)
    info: dict = field(default_factory=dict)

    @property
    def avg_entry(self) -> float:
        return float(np.dot(self.entries, self.weights))


# ---------------------------------------------------------------- 레벨

def swing_prices(high: np.ndarray, low: np.ndarray, k: int) -> np.ndarray:
    n = len(high)
    if n < 2 * k + 1:
        return np.empty(0)
    from numpy.lib.stride_tricks import sliding_window_view as sw
    hm = sw(high, 2 * k + 1).max(axis=1)
    lm = sw(low, 2 * k + 1).min(axis=1)
    mh, ml = high[k:n - k], low[k:n - k]
    return np.concatenate([mh[mh >= hm], ml[ml <= lm]])


def volume_profile(high: np.ndarray, low: np.ndarray, vol: np.ndarray, nbins: int):
    """(칸 경계, 칸별 거래대금). 봉 거래대금을 그 봉 저가~고가에 고르게 나눈다."""
    lo, hi = float(low.min()), float(high.max())
    if not hi > lo:
        return None
    edges = np.linspace(lo, hi, nbins + 1)
    e0, e1 = edges[:-1], edges[1:]
    rng = high - low
    ov = np.clip(np.minimum(high[:, None], e1) - np.maximum(low[:, None], e0), 0, None)
    frac = ov / np.where(rng > 0, rng, 1.0)[:, None]
    z = rng <= 0
    if z.any():
        frac[z] = 0.0
        idx = np.clip(np.searchsorted(edges, low[z], side="right") - 1, 0, nbins - 1)
        frac[np.nonzero(z)[0], idx] = 1.0
    return edges, vol @ frac


def vol_ratio(p: float, tol: float, edges: np.ndarray, prof: np.ndarray) -> float:
    """p ± tol/2 구간 거래대금 ÷ (전체가 고르게 퍼졌을 때 그 폭의 기대값)."""
    total = prof.sum()
    span = edges[-1] - edges[0]
    if total <= 0 or span <= 0 or tol <= 0:
        return 0.0
    a, b = p - tol / 2, p + tol / 2
    bw = edges[1] - edges[0]
    ov = np.clip(np.minimum(edges[1:], b) - np.maximum(edges[:-1], a), 0, None) / bw
    return float((prof * ov).sum() / (total * tol / span))


def find_levels(high, low, vol, atr: float, pivot_k: int = 3, tol_atr: float = 0.5, vp_bins: int = 60,
                hvn_mult: float = 1.5, min_strength: float = 2.5) -> Levels:
    high, low, vol = (np.asarray(x, float) for x in (high, low, vol))
    empty = Levels(np.empty(0), np.empty(0), np.empty(0))
    if len(high) < 2 * pivot_k + 1 or not atr > 0:
        return empty
    tol = tol_atr * atr
    vp = volume_profile(high, low, vol, vp_bins)
    if vp is None:
        return empty
    edges, prof = vp
    piv = swing_prices(high, low, pivot_k)
    centers = (edges[:-1] + edges[1:]) / 2
    left = np.concatenate([[-np.inf], prof[:-1]])
    right = np.concatenate([prof[1:], [-np.inf]])
    hvn = centers[(prof >= left) & (prof >= right) & (prof >= hvn_mult * prof.mean()) & (prof > 0)]
    cand = np.concatenate([piv, hvn])
    is_piv = np.concatenate([np.ones(len(piv), bool), np.zeros(len(hvn), bool)])
    if len(cand) == 0:
        return empty
    order = np.argsort(cand, kind="stable")
    cand, is_piv = cand[order], is_piv[order]
    groups = np.concatenate([[0], np.cumsum(np.diff(cand) > tol)])
    px, st, pv = [], [], []
    for g in range(groups[-1] + 1):
        m = groups == g
        p_sw = cand[m & is_piv]
        price = float(p_sw.mean()) if len(p_sw) else float(cand[m].mean())
        s = len(p_sw) + vol_ratio(price, tol, edges, prof)
        if s >= min_strength:
            px.append(price)
            st.append(s)
            pv.append(len(p_sw))
    return Levels(np.array(px), np.array(st), np.array(pv))


# ---------------------------------------------------------------- 계획

def build_plan(lv: Levels, close: float, atr: float, side: str, n_splits: int = 4, min_rr: float = 2.0,
               near_atr: float = 1.0, depth_atr: float = 3.0, stop_atr: float = 0.5, tol_atr: float = 0.5,
               max_tps: int = 3) -> LadderPlan | None:
    if len(lv.price) == 0 or not atr > 0 or not close > 0:
        return None
    sg = 1 if side == "long" else -1
    # sg=+1: 분할 레벨은 아래(지지), 익절 레벨은 위(저항). sg=-1 은 반대.
    d = sg * (close - lv.price)                       # 분할 쪽이면 양수
    ent_m = (d > 0) & (d <= depth_atr * atr)
    if not ent_m.any():
        return None
    ei = np.nonzero(ent_m)[0]
    ei = ei[np.argsort(d[ei], kind="stable")]         # 가까운 순
    dist = float(d[ei[0]] / atr)
    if dist > near_atr:
        return None
    lv_prices = lv.price[ei]
    if len(ei) >= n_splits:
        entries = lv_prices[:n_splits]
        used = ei[:n_splits]
    else:
        top = lv_prices[0]
        bottom = lv_prices[-1] if len(ei) >= 2 else top - sg * tol_atr * atr
        entries = np.linspace(top, bottom, n_splits)
        used = ei
    w = np.full(n_splits, 1.0 / n_splits)
    stop = float(entries[-1] - sg * stop_atr * atr)
    if stop <= 0:
        return None
    tp_m = sg * (lv.price - close) > 0
    if not tp_m.any():
        return None
    ti = np.nonzero(tp_m)[0]
    ti = ti[np.argsort(sg * (lv.price[ti] - close), kind="stable")][:max_tps]
    tps = lv.price[ti]
    avg = float(np.dot(entries, w))
    risk = sg * (avg - stop)
    if risk <= 0 or risk > 0.5 * avg:
        return None
    rr = float(sg * (tps.mean() - avg) / risk)
    if rr < min_rr:
        return None
    s = float(lv.strength[used].mean())
    score = rr * s / (1 + dist)
    return LadderPlan(side, [float(x) for x in entries], [float(x) for x in w], stop, [float(x) for x in tps],
                      round(rr, 4), round(s, 4), round(dist, 4), score, float(close), float(atr))


def best_side(lv: Levels, close: float, atr: float, **kw) -> LadderPlan | None:
    plans = [p for p in (build_plan(lv, close, atr, "long", **kw), build_plan(lv, close, atr, "short", **kw)) if p]
    return max(plans, key=lambda p: p.score) if plans else None


def daily_atr(high, low, close, n: int) -> np.ndarray:
    """indicators.atr 과 같은 계산(EWM alpha=1/n), 배열판."""
    prev = np.concatenate([[np.nan], close[:-1]])
    tr = np.nanmax(np.vstack([high - low, np.abs(high - prev), np.abs(low - prev)]), axis=0)
    return pd.Series(tr).ewm(alpha=1 / n, adjust=False).mean().to_numpy()


# ---------------------------------------------------------------- 전략 클래스

class SrLadder(Strategy):
    """계획형 전략. signal() 은 규격 호환용(첫 분할가·손절·첫 익절)이고, 실제 시뮬레이션은 plan()/ladder_sim 을 쓴다."""
    name = "sr_ladder"

    def __init__(self, window_days: int = 21, n_splits: int = 4, min_rr: float = 2.0, pivot_k: int = 3,
                 tol_atr: float = 0.5, near_atr: float = 1.0, depth_atr: float = 3.0, stop_atr: float = 0.5,
                 max_tps: int = 3, atr_period: int = 14, vp_bins: int = 60, hvn_mult: float = 1.5,
                 min_strength: float = 2.5, min_bars_frac: float = 0.8, plan_days: int = 3,
                 max_hold_days: int = 30):
        assert 3 <= int(n_splits) <= 5, "회장 설계: 3~5분할"
        self.window_days, self.n_splits, self.min_rr = int(window_days), int(n_splits), float(min_rr)
        self.pivot_k, self.tol_atr, self.near_atr = int(pivot_k), float(tol_atr), float(near_atr)
        self.depth_atr, self.stop_atr, self.max_tps = float(depth_atr), float(stop_atr), int(max_tps)
        self.atr_period, self.vp_bins, self.hvn_mult = int(atr_period), int(vp_bins), float(hvn_mult)
        self.min_strength, self.min_bars_frac = float(min_strength), float(min_bars_frac)
        self.plan_days, self.max_hold_days = int(plan_days), int(max_hold_days)
        self.warmup = (self.window_days + self.atr_period + 1) * 6   # 4시간 봉 기준

    def level_kw(self) -> dict:
        return dict(pivot_k=self.pivot_k, tol_atr=self.tol_atr, vp_bins=self.vp_bins, hvn_mult=self.hvn_mult,
                    min_strength=self.min_strength)

    def plan_kw(self) -> dict:
        return dict(n_splits=self.n_splits, min_rr=self.min_rr, near_atr=self.near_atr, depth_atr=self.depth_atr,
                    stop_atr=self.stop_atr, tol_atr=self.tol_atr, max_tps=self.max_tps)

    def window_levels(self, h4: dict, d1: dict, t_ms: int):
        """t_ms(UTC 0시) 판단용 (레벨, 현재가, ATR, 전날 거래대금). 자료가 모자라면 None. 닫힌 봉만 쓴다.
        h4·d1 = {'ts','high','low','close','qv'} 배열(d1 에는 'atr' 도)."""
        j = int(np.searchsorted(d1["ts"], t_ms, side="left")) - 1   # t_ms 이전에 끝난 마지막 일봉
        if j < self.atr_period or d1["ts"][j] != t_ms - DAY_MS:
            return None
        atr = float(d1["atr"][j])
        a = int(np.searchsorted(h4["ts"], t_ms - self.window_days * DAY_MS, side="left"))
        b = int(np.searchsorted(h4["ts"], t_ms, side="left"))
        if b - a < self.min_bars_frac * self.window_days * 6:
            return None
        lv = find_levels(h4["high"][a:b], h4["low"][a:b], h4["qv"][a:b], atr, **self.level_kw())
        return lv, float(h4["close"][b - 1]), atr, float(d1["qv"][j])

    def plan_at(self, h4: dict, d1: dict, t_ms: int, symbol: str = "") -> LadderPlan | None:
        w = self.window_levels(h4, d1, t_ms)
        if w is None:
            return None
        return self.plan_from_levels(*w, t_ms=t_ms, symbol=symbol)

    def plan_from_levels(self, lv: Levels, close: float, atr: float, qv_day: float, t_ms: int = 0,
                         symbol: str = "") -> LadderPlan | None:
        p = best_side(lv, close, atr, **self.plan_kw())
        if p:
            p.symbol, p.ts = symbol, int(t_ms)
            p.info = {"levels": int(len(lv.price)), "qv_day": qv_day}
        return p

    def plan(self, df4h: pd.DataFrame, symbol: str = "") -> LadderPlan | None:
        """df4h: 닫힌 4시간 봉(마지막 행 = 마지막으로 닫힌 봉). 마지막 봉이 UTC 20:00 봉(일봉 마감)일 때 판단한다."""
        from ..research import daily, tradable
        df = tradable(df4h)
        if len(df) < self.warmup:
            return None
        t_ms = int(df.index[-1]) + H4_MS
        if t_ms % DAY_MS:
            return None
        h4, d1 = arrays(df, self.atr_period)
        return self.plan_at(h4, d1, t_ms, symbol)

    def signal(self, df: pd.DataFrame) -> Signal | None:
        p = self.plan(df)
        if not p:
            return None
        return Signal(p.side, p.close, p.stop, p.tps[0],
                      f"SR 사다리 {self.n_splits}분할 첫 지정가 {p.entries[0]:.6g}, rr {p.rr:.2f}")


def arrays(df4h: pd.DataFrame, atr_period: int) -> tuple[dict, dict]:
    """4시간 봉(거래량 0 봉 제외된 것) → (4h 배열 dict, 일봉 배열 dict + ATR)."""
    from ..research import daily
    d = daily(df4h)
    h4 = {"ts": df4h.index.to_numpy(np.int64), "high": df4h["high"].to_numpy(float),
          "low": df4h["low"].to_numpy(float), "close": df4h["close"].to_numpy(float),
          "qv": df4h["quote_volume"].to_numpy(float)}
    d1 = {"ts": d.index.to_numpy(np.int64), "high": d["high"].to_numpy(float), "low": d["low"].to_numpy(float),
          "close": d["close"].to_numpy(float), "qv": d["quote_volume"].to_numpy(float)}
    d1["atr"] = daily_atr(d1["high"], d1["low"], d1["close"], atr_period) if len(d) else np.empty(0)
    return h4, d1
