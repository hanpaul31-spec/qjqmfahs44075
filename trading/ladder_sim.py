"""SR 사다리(sr_ladder) 전용 계좌 시뮬레이터: 한 계좌, 한 번에 한 종목, 분할 지정가 진입·분할 익절.

portfolio.py 는 '신호 → 다음 봉 시가 시장가 1회 진입' 구조라 지정가 사다리에 맞지 않아 따로 만든다.

  python3 -m trading.ladder_sim grid --phase train                       # 학습 격자 전부 (전 종목 5배)
  python3 -m trading.ladder_sim eval --phase valid --params '{"window_days": 21, "n_splits": 4, "min_rr": 2.0}' \\
          --neighbors                                              # 고정값(과 주변 값) 1회, 레버리지 시나리오 3개

결과: data/research/sr_ladder_<phase>.json (+ 거래·자산 CSV). git 제외 폴더.

흐름
- 판단: UTC 0시(일봉 마감)마다, 걸린 계획도 포지션도 없을 때만 전 종목을 훑어 점수 1등 계획 하나를 고른다.
  종목 조건: 그 기간 종목 목록(직전 달 일평균 거래대금 ≥ 500만 달러, 회장 결정) 안이고, 전날 일봉 거래대금 ≥ 500만 달러.
- 레버리지: 기본 5배, 대형 종목(BIG) 20배 또는 30배(시나리오). 손절이 강제청산가보다 먼 계획은 포기하고 다음 점수 후보(liq_safe, [가정]).
- 크기: 증거금 = 그 시점 자산 × margin_frac(40%). 전부 체결됐을 때 명목가 = 증거금 × 레버리지.
  총 수량 = 명목가 ÷ 분할가 평균, 분할마다 수량 × 비율. 일부만 체결되면 체결분만 보유(증거금도 체결분만).
- 계획 유효 기간: plan_days 일 안에 한 분할도 안 닿으면 취소 → 다음 0시에 다시 고른다.
  체결 전에 첫 익절가에 먼저 닿으면 '기회 소멸'로 취소. 한 분할이라도 체결되면 남은 분할은 첫 익절 또는 청산 때까지 유지.
- 첫 익절 뒤: 남은 분할 지정가를 취소하고, 손절을 평균 진입가(본전)로 옮긴다(다음 봉부터).
- 보유 기간이 max_hold_days 를 넘으면 그 봉 종가에 시장가 청산('보유기간 만료').

한 4시간 봉 안의 처리 순서 (보수적)
1. 펀딩 정산(지난 봉 시가 < 정산 시각 ≤ 이번 봉 시가, 보유 수량 × 이번 봉 시가 × 펀딩률, 롱은 양수 펀딩에 냄).
2. 시가 갭: 시가가 이미 분할가를 지나 있으면 그 분할은 **시가**로 체결. 시가가 손절가(또는 강제청산가)를 넘었으면 전량 시가 청산.
3. 봉 안: 불리한 쪽이 먼저 온다고 본다 — 닿은 분할 체결 → 손절(또는 강제청산) 닿았으면 전량 청산(익절보다 먼저).
4. 손절이 없었을 때만 익절: **이 봉 시작 전(+시가 갭 체결) 보유분만** 익절할 수 있다(이 봉 안에서 새로 찬 분할은 같은 봉에서 익절 불가).
   익절이 시가 갭으로 넘어가도 익절가로 체결(유리한 갭 불인정).
- 지정가(분할 진입·익절) = 메이커 수수료, 슬리피지 없음. 손절·강제청산 외 시장가 청산 = 테이커 수수료 + 슬리피지.
- 격리 강제청산가 ≈ 평균가 × (1 ∓ 1/레버리지 ± 유지증거금률). 손절보다 먼저 닿으면 남은 수량의 증거금 전액 손실(수수료 없음으로 근사).
- 자산 = 잔고 + 미실현 손익(봉 종가, 증거금 이상 손실 없음). 낙폭·월 수익은 봉 마감 자산 기준(봉 안 순간 낙폭은 더 클 수 있다).
- 회사 위험 한도(하루 3%, 낙폭 15% 중단, 레버리지 3배, 명목 1배)는 **반영하지 않는다** — 회장 설계 그대로의 결과를 보기 위함.
"""
from __future__ import annotations

import argparse
import itertools
import json
import multiprocessing as mp
from collections import Counter
from concurrent.futures import ProcessPoolExecutor
from dataclasses import asdict, dataclass, field

import numpy as np
import pandas as pd

from .strategies.sr_ladder import DAY_MS, H4_MS, LadderPlan, SrLadder, arrays

# 격자 (company/strategies/sr_ladder.md 와 같아야 한다, 결과 보기 전에 고정). 값 순서가 '한 칸'의 기준.
GRID = {"window_days": [14, 21, 30], "n_splits": [3, 4, 5], "min_rr": [1.5, 2.5]}
MAX_COMBOS = 20
MAKER_FEE = 0.0002           # [가정] config 에 메이커 수수료가 없어 0.02% (VIP0 기본값)
MMR = 0.01                   # [가정] 유지증거금률 (risk_profiles.yaml sim 과 같은 값)
MIN_QV = 5_000_000           # 회장 결정(2027-01-01): 종목 필터 = 일평균(24h) 거래대금 500만 달러 이상 전부
BASE_LEVERAGE = 5            # 회장 결정: 기본 5배
# 회장 결정: 대형 종목은 20~30배. 회장이 든 예: 비트·이더·코스피·SOXL·엔비디아.
# data.binance.vision um 에 KOSPI 토큰은 없다 → 한국 ETF EWYUSDT 를 코스피 대용으로 넣었다 [가정].
BIG_NAMED = ["BTCUSDT", "ETHUSDT", "EWYUSDT", "SOXLUSDT", "NVDAUSDT"]
# [가정] '등 대형주' 로 본 것: 미국 초대형주·지수 ETF. (KORU·TQQQ 같은 3배 ETF, 삼성·하이닉스는 넣지 않음)
BIG_ASSUMED = ["TSLAUSDT", "AAPLUSDT", "MSFTUSDT", "AMZNUSDT", "GOOGLUSDT", "METAUSDT", "SPYUSDT", "QQQUSDT"]
BIG = set(BIG_NAMED + BIG_ASSUMED)
SCENARIOS = {"all5": None, "big20": 20, "big30": 30}   # 대형 종목 레버리지(None = 전 종목 5배)
TOP_K = 30                   # 하루 후보를 점수 순으로 이만큼 보관(강제청산 규칙으로 1등을 못 쓸 때 다음 후보)


def lev_fn(scenario: str):
    big = SCENARIOS[scenario]
    return lambda s: float(big) if big and s in BIG else float(BASE_LEVERAGE)


def liq_safe(plan: LadderPlan, lev: float, mmr: float = MMR) -> bool:
    """[가정] 손절가가 강제청산가보다 안쪽이어야 건다. 가장 나쁜 경우(첫 분할만 체결, 평균가 = 첫 분할가)로 판단:
    |첫 분할가 − 손절가| ÷ 첫 분할가 < 1/레버리지 − 유지증거금률. 못 맞추면 그 계획은 포기하고 다음 점수 후보를 본다."""
    e = plan.entries[0]
    return abs(e - plan.stop) / e < 1 / lev - mmr


# ---------------------------------------------------------------- 시뮬레이션

@dataclass
class Bars:
    ts: np.ndarray
    o: np.ndarray
    h: np.ndarray
    l: np.ndarray
    c: np.ndarray

    @classmethod
    def of(cls, df: pd.DataFrame) -> "Bars":
        return cls(df.index.to_numpy(np.int64), *(df[k].to_numpy(float) for k in ("open", "high", "low", "close")))


@dataclass
class LTrade:
    symbol: str
    side: str
    plan_ts: int
    entry_ts: int          # 첫 체결 봉
    exit_ts: int
    n_splits: int
    n_filled: int
    avg_entry: float
    stop: float            # 최초 손절가
    qty: float             # 체결 수량 합
    notional: float        # 체결 명목가 합
    margin: float          # 체결분 증거금 합
    risk_usd: float        # 체결분 계획 위험(분할가~최초 손절)
    pnl: float             # 수수료·펀딩 포함 순손익
    fee: float
    funding: float
    r: float               # pnl / risk_usd
    tp_hits: int
    why: str
    leverage: float
    score: float
    equity0: float = 0.0   # 계획을 걸 때 자산


@dataclass
class Result:
    capital: float
    leverage: float
    trades: list[LTrade]
    curve: pd.DataFrame
    plans: Counter = field(default_factory=Counter)


class _Pos:
    """걸린 계획 + 체결된 포지션 상태."""

    def __init__(self, plan: LadderPlan, equity: float, lev: float, margin_frac: float, plan_days: int, t0: int):
        self.p, self.sym, self.sg = plan, plan.symbol, (1 if plan.side == "long" else -1)
        total_qty = equity * margin_frac * lev / plan.avg_entry
        self.q_plan = [total_qty * w for w in plan.weights]
        self.filled = [False] * len(plan.entries)
        self.fill_px = [0.0] * len(plan.entries)
        self.cancelled = False               # 남은 분할 취소됨
        self.qty = self.base = self.cost = 0.0   # 보유 수량, 체결 합계, 체결 금액 합
        self.avg = 0.0
        self.stop, self.stop0 = plan.stop, plan.stop
        self.tp_done = [False] * len(plan.tps)
        self.tp_hits, self.be, self.be_pending = 0, False, False
        self.fee = self.funding = self.gross = 0.0
        self.first_fill: int | None = None
        self.expiry = t0 + plan_days * DAY_MS
        self.fi = 0
        self.lev = lev
        self.equity0 = equity

    def liq(self) -> float:
        return self.avg * (1 - self.sg * (1 / self.lev - MMR))

    def protect(self) -> tuple[float, str]:
        lq, st = self.liq(), self.stop
        if (self.sg > 0 and lq >= st) or (self.sg < 0 and lq <= st):
            return lq, "강제청산"
        return st, ("본전" if self.be else "손절")

    def margin(self, qty=None) -> float:
        return (self.qty if qty is None else qty) * self.avg / self.lev


def simulate(plans: dict[int, list[LadderPlan]], bars: dict[str, Bars], start_ms: int, end_ms: int, lev,
             capital: float = 10_000.0, margin_frac: float = 0.4, maker: float = MAKER_FEE, taker: float = 0.0005,
             slip_bps: float = 5, funding: dict | None = None, plan_days: int = 3, max_hold_days: int = 30,
             liq_rule: str = "skip") -> Result:
    """plans: {판단 시각(UTC 0시 ms): 그날 후보 계획들(점수 내림차순, 또는 계획 하나)}. bars: 종목별 4시간 봉(거래량 0 봉 제외).
    lev: 숫자(전 종목 같은 배수) 또는 종목 → 배수 함수.
    liq_rule: 'skip' = 손절이 강제청산보다 먼 계획은 포기하고 다음 후보(liq_safe). 'off' = 그대로 건다(참고용)."""
    slip = slip_bps / 10_000
    lev_of = lev if callable(lev) else (lambda s, v=float(lev): v)
    funding = funding or {}
    bal = float(capital)
    trades: list[LTrade] = []
    curve = []
    stats = Counter()
    P: _Pos | None = None
    last_c = None

    def fill(k, px, T):
        nonlocal bal
        q = P.q_plan[k]
        P.filled[k], P.fill_px[k] = True, px
        P.cost += q * px
        P.qty += q
        P.base += q
        P.avg = P.cost / P.base
        f = maker * q * px
        P.fee += f
        bal -= f
        if P.first_fill is None:
            P.first_fill = T
            ft = funding.get(P.sym)
            P.fi = int(np.searchsorted(ft[0], T, side="right")) if ft else 0

    def close_part(q, px, kind):
        """q 만큼 px 에 닫는다. kind: maker | taker | liq."""
        nonlocal bal
        if kind == "liq":
            g = -P.margin(q)
            f = 0.0
        else:
            if kind == "taker":
                px = px * (1 - P.sg * slip)
            g = P.sg * q * (px - P.avg)
            f = (maker if kind == "maker" else taker) * q * px
            if g < -P.margin(q):          # 격리: 증거금 이상 잃지 않음(그 전에 강제청산)
                g, f = -P.margin(q), 0.0
        bal += g - f
        P.gross += g
        P.fee += f
        P.qty -= q
        if P.qty < 1e-12 * max(P.base, 1e-300):
            P.qty = 0.0

    def finish(T_exit, why):
        nonlocal P
        risk = sum(q * abs(e - P.stop0) for q, e, f in zip(P.q_plan, P.p.entries, P.filled) if f)
        pnl = P.gross - P.fee + P.funding
        nf = sum(P.filled)
        trades.append(LTrade(P.sym, P.p.side, P.p.ts, int(P.first_fill), int(T_exit), len(P.p.entries), nf,
                             P.avg, P.stop0, P.base, P.cost, P.cost / P.lev, risk, pnl, P.fee, P.funding,
                             pnl / risk if risk > 0 else 0.0, P.tp_hits, why, P.lev, P.p.score, P.equity0))
        stats["체결된 계획"] += 1
        P = None

    def cancel(why):
        nonlocal P
        stats[why] += 1
        P = None

    T = start_ms - H4_MS
    while T < end_ms:
        C = T + H4_MS
        if P is not None:
            b = bars[P.sym]
            i = int(np.searchsorted(b.ts, T))
            has = i < len(b.ts) and b.ts[i] == T
            if P.base > 0 and (i >= len(b.ts)):
                # 상장폐지 등으로 봉이 끝남 → 마지막 종가 정리
                close_part(P.qty, b.c[-1], "taker")
                finish(int(b.ts[-1]) + H4_MS, "데이터 끝")
            elif has:
                o, h, l, c = b.o[i], b.h[i], b.l[i], b.c[i]
                sg = P.sg
                done = False
                # 1) 펀딩
                ft = funding.get(P.sym)
                if ft and P.qty > 0:
                    while P.fi < len(ft[0]) and ft[0][P.fi] <= T:
                        amt = -sg * ft[1][P.fi] * P.qty * o
                        P.funding += amt
                        bal += amt
                        P.fi += 1
                # 2) 시가 갭
                if not P.cancelled:
                    for k, e in enumerate(P.p.entries):
                        if not P.filled[k] and sg * (o - e) <= 0:
                            fill(k, o, T)
                if P.qty > 0:
                    prot, why = P.protect()
                    if sg * (o - prot) <= 0:
                        if why == "강제청산":
                            close_part(P.qty, prot, "liq")
                        else:
                            close_part(P.qty, o, "taker")
                            why = why + "(갭)"
                        finish(T, why)
                        done = True
                if not done:
                    eligible = P.qty
                    adverse, fav = (l, h) if sg > 0 else (h, l)
                    # 3) 봉 안 불리한 쪽 먼저: 분할 체결 → 손절/강제청산
                    if not P.cancelled:
                        for k, e in enumerate(P.p.entries):
                            if not P.filled[k] and sg * (adverse - e) <= 0:
                                fill(k, e, T)
                    if P.qty > 0:
                        prot, why = P.protect()
                        if sg * (adverse - prot) <= 0:
                            close_part(P.qty, prot, "liq" if why == "강제청산" else "taker")
                            finish(C, why)
                            done = True
                if not done:
                    # 4) 익절 (이 봉 전 보유분만)
                    ntp = len(P.p.tps)
                    if P.qty > 0 and eligible > 0:
                        for k, tp in enumerate(P.p.tps):
                            if P.tp_done[k]:
                                continue
                            if sg * (fav - tp) < 0:
                                break
                            last = k == ntp - 1
                            want = P.qty if last else min(P.base / ntp, P.qty)
                            q = min(want, eligible)
                            if q <= 0:
                                break
                            close_part(q, tp, "maker")
                            eligible -= q
                            P.tp_hits += 1
                            if not last or P.qty == 0:
                                P.tp_done[k] = True
                            if k == 0:
                                P.cancelled = True
                                P.be_pending = True
                            if P.qty == 0:
                                break
                        if P.qty == 0:
                            finish(C, "익절")
                            done = True
                if not done:
                    if P.base == 0:
                        if sg * (fav - P.p.tps[0]) >= 0:
                            cancel("기회 소멸(첫 익절가 먼저)")
                        elif C >= P.expiry:
                            cancel("유효기간 만료")
                    else:
                        if P.be_pending and not P.be:
                            P.stop, P.be = P.avg, True    # 다음 봉부터 본전 손절
                        if C - P.first_fill >= max_hold_days * DAY_MS:
                            close_part(P.qty, c, "taker")
                            finish(C, "보유기간 만료")
                        elif i == len(b.ts) - 1 and C < end_ms:
                            close_part(P.qty, c, "taker")
                            finish(C, "데이터 끝")
                last_c = c
            elif P.base == 0 and C >= P.expiry:
                cancel("유효기간 만료")
        # 자산(봉 마감)
        unreal = 0.0
        if P is not None and P.qty > 0:
            b = bars[P.sym]
            j = int(np.searchsorted(b.ts, T, side="right")) - 1
            px = b.c[j] if j >= 0 else P.avg
            unreal = max(P.sg * P.qty * (px - P.avg), -P.margin())
        if C > start_ms:
            curve.append((C, bal + unreal, bal, P.sym if P is not None and P.qty > 0 else ""))
        # 새 계획 (UTC 0시, 비어 있을 때)
        if P is None and C % DAY_MS == 0 and start_ms <= C < end_ms and C in plans and bal > 0:
            cands = plans[C] if isinstance(plans[C], list) else [plans[C]]
            for rank, pl in enumerate(cands):
                lv = lev_of(pl.symbol)
                if liq_rule == "skip" and not liq_safe(pl, lv):
                    stats["강제청산 위험으로 포기한 후보"] += 1
                    continue
                P = _Pos(pl, bal, lv, margin_frac, plan_days, C)
                stats["계획"] += 1
                if rank:
                    stats["2등 이하 후보로 건 계획"] += 1
                break
        T = C
    if P is not None:
        if P.base > 0:
            b = bars[P.sym]
            j = int(np.searchsorted(b.ts, end_ms, side="left")) - 1
            close_part(P.qty, b.c[j], "taker")
            finish(end_ms, "기간 종료")
        else:
            cancel("기간 종료(미체결)")
        if curve:
            curve[-1] = (curve[-1][0], bal, bal, "")
    cv = pd.DataFrame(curve, columns=["ts", "equity", "balance", "holding"])
    return Result(capital, lev if not callable(lev) else -1, trades, cv, stats)


# ---------------------------------------------------------------- 지표

def _max_streak(flags) -> int:
    best = cur = 0
    for f in flags:
        cur = cur + 1 if f else 0
        best = max(best, cur)
    return best


def metrics(res: Result) -> dict:
    cv, tr = res.curve, res.trades
    out = {"leverage": res.leverage, "trades": len(tr), "plans": dict(res.plans)}
    if cv.empty:
        return out
    eq = cv.equity.to_numpy()
    final = float(eq[-1])
    years = (cv.ts.iloc[-1] - cv.ts.iloc[0] + H4_MS) / DAY_MS / 365.25
    peak = np.maximum.accumulate(np.concatenate([[res.capital], eq]))[1:]
    out |= {"final_equity": round(final, 2), "total_return_pct": round((final / res.capital - 1) * 100, 2),
            "cagr_pct": round(((final / res.capital) ** (1 / years) - 1) * 100, 2) if final > 0 and years > 0
            else -100.0,
            "max_dd_pct": round(float(((eq - peak) / peak).min()) * 100, 2)}
    if not tr:
        return out
    r = np.array([t.r for t in tr])
    pnl = np.array([t.pnl for t in tr])
    win, loss = r[r > 0], r[r <= 0]
    cum = np.cumsum(r)
    ddr = float((cum - np.maximum.accumulate(np.concatenate([[0.0], cum]))[1:]).min())
    half = tr[0].entry_ts + (tr[-1].entry_ts - tr[0].entry_ts) / 2
    h1 = [t.r for t in tr if t.entry_ts < half]
    h2 = [t.r for t in tr if t.entry_ts >= half]
    out |= {
        "symbols": len({t.symbol for t in tr}),
        "win_rate": round(float((pnl > 0).mean()), 3),
        "avg_r": round(float(r.mean()), 3),
        "pf_r": round(float(win.sum() / -loss.sum()), 2) if loss.sum() < 0 else float("inf"),
        "pf_usd": round(float(pnl[pnl > 0].sum() / -pnl[pnl <= 0].sum()), 2) if pnl[pnl <= 0].sum() < 0 else float("inf"),
        "payoff": round(float(win.mean() / -loss.mean()), 2) if len(win) and len(loss) and loss.mean() < 0 else None,
        "total_r": round(float(r.sum()), 2),
        "max_dd_r": round(ddr, 2),
        "max_loss_streak": _max_streak(pnl <= 0),
        "liquidations": sum(t.why == "강제청산" for t in tr),
        "liquidation_pnl": round(float(sum(t.pnl for t in tr if t.why == "강제청산")), 2),
        "big_trades": {"n": sum(t.symbol in BIG for t in tr),
                       "pnl": round(float(sum(t.pnl for t in tr if t.symbol in BIG)), 2),
                       "avg_r": round(float(np.mean([t.r for t in tr if t.symbol in BIG] or [0])), 3)},
        "worst_trade_pct_of_equity": round(float(min(t.pnl / t.equity0 for t in tr)) * 100, 2),
        "best_trade_pct_of_equity": round(float(max(t.pnl / t.equity0 for t in tr)) * 100, 2),
        "fills": dict(sorted(Counter(f"{t.n_filled}/{t.n_splits}" for t in tr).items())),
        "exits": dict(Counter(t.why for t in tr)),
        "tp_hits": dict(sorted(Counter(t.tp_hits for t in tr).items())),
        "long": {"n": sum(t.side == "long" for t in tr), "avg_r": round(float(np.mean([t.r for t in tr if t.side == "long"] or [0])), 3)},
        "short": {"n": sum(t.side == "short" for t in tr), "avg_r": round(float(np.mean([t.r for t in tr if t.side == "short"] or [0])), 3)},
        "half1_avg_r": round(float(np.mean(h1)), 3) if h1 else None,
        "half2_avg_r": round(float(np.mean(h2)), 3) if h2 else None,
        "avg_hold_days": round(float(np.mean([(t.exit_ts - t.entry_ts) / DAY_MS for t in tr])), 2),
        "fees": round(float(sum(t.fee for t in tr)), 2),
        "funding": round(float(sum(t.funding for t in tr)), 2),
        "r_nofund_avg": round(float(np.mean([(t.pnl - t.funding) / t.risk_usd for t in tr if t.risk_usd > 0])), 3),
    }
    return out


def monthly_returns(res: Result) -> dict:
    cv = res.curve
    if cv.empty:
        return {}
    s = pd.Series(cv.equity.to_numpy(), index=pd.to_datetime(cv.ts - 1, unit="ms"))
    m = s.resample("ME").last().dropna()
    prev = m.shift(1)
    prev.iloc[0] = res.capital
    r = (m / prev - 1) * 100
    return {k.strftime("%Y-%m"): round(float(v), 2) for k, v in r.items()}


def trades_frame(res: Result) -> pd.DataFrame:
    df = pd.DataFrame([asdict(t) for t in res.trades])
    if len(df):
        for k in ("plan_ts", "entry_ts", "exit_ts"):
            df[k.replace("_ts", "_time")] = pd.to_datetime(df[k], unit="ms")
    return df


# ---------------------------------------------------------------- 계획 미리 계산 (계좌 상태와 무관)

_G: dict = {}


def _key(p: dict) -> tuple:
    return tuple(sorted(p.items()))


def _symbol_plans(sym: str) -> dict:
    """한 종목: {조합 키: {판단 시각: 계획}}. 분석 창별로 레벨은 한 번만 찾는다."""
    df, days, param_sets, min_qv = _G["data"][sym], _G["days"], _G["params"], _G["min_qv"]
    base = SrLadder(**param_sets[0])
    h4, d1 = arrays(df, base.atr_period)
    out = {_key(p): {} for p in param_sets}
    by_w: dict[int, list[dict]] = {}
    for p in param_sets:
        by_w.setdefault(SrLadder(**p).window_days, []).append(p)
    if len(h4["ts"]) == 0:
        return out
    for w, ps in by_w.items():
        strats = [(SrLadder(**p), _key(p)) for p in ps]
        s0 = strats[0][0]
        for t in days:
            if t <= h4["ts"][0] or t > h4["ts"][-1] + H4_MS:
                continue
            wl = s0.window_levels(h4, d1, t)
            if wl is None or wl[3] < min_qv:
                continue
            for st, k in strats:
                pl = st.plan_from_levels(*wl, t_ms=t, symbol=sym)
                if pl:
                    out[k][t] = pl
    return out


def best_plans(data: dict[str, pd.DataFrame], param_sets: list[dict], start_ms: int, end_ms: int,
               min_qv: float, workers: int = 4) -> dict[tuple, dict[int, LadderPlan]]:
    """조합마다 {판단 시각: 점수 내림차순 후보 목록(최대 TOP_K)}. 동점이면 전날 거래대금이 큰 종목."""
    days = list(range(start_ms, end_ms, DAY_MS))
    _G.update(data=data, days=days, params=param_sets, min_qv=min_qv)
    syms = list(data)
    if workers > 1:
        with ProcessPoolExecutor(workers, mp_context=mp.get_context("fork")) as ex:
            res = list(ex.map(_symbol_plans, syms, chunksize=4))
    else:
        res = [_symbol_plans(s) for s in syms]
    out = {_key(p): {} for p in param_sets}
    for r in res:
        for k, d in r.items():
            cur = out[k]
            for t, pl in d.items():
                cur.setdefault(t, []).append(pl)
    for k, cur in out.items():
        for t in cur:
            cur[t] = sorted(cur[t], key=lambda pl: (-pl.score, -pl.info["qv_day"], pl.symbol))[:TOP_K]
    return out


# ---------------------------------------------------------------- 실행

def combos() -> list[dict]:
    keys = list(GRID)
    out = [dict(zip(keys, v)) for v in itertools.product(*(GRID[k] for k in keys))]
    assert len(out) <= MAX_COMBOS, "격자 20조합 초과"
    return out


def neighbors(params: dict) -> list[dict]:
    out = []
    for k, vals in GRID.items():
        i = vals.index(params[k])
        for j in (i - 1, i + 1):
            if 0 <= j < len(vals):
                out.append(params | {k: vals[j]})
    return out


def pick_best(rows: list[dict]) -> dict:
    """검증규칙 5절: 학습 거래 100회 이상 중 평균R 최대(동률 PF). 없으면 거래 수 최대(동률이면 평균R)."""
    ok = [r for r in rows if r["m"].get("trades", 0) >= 100]
    if ok:
        return max(ok, key=lambda r: (r["m"]["avg_r"], r["m"]["pf_r"]))
    return max(rows, key=lambda r: (r["m"].get("trades", 0), r["m"].get("avg_r", -1e9)))


def load(phase: str, cfg: dict, add_big: bool = False):
    from . import archive, research
    ph = research.PHASES[phase]
    u = cfg["universe"]
    syms = [s for s in archive.list_symbols(cfg["exchange"]["quotes"]) if s not in set(u.get("exclude", []))]
    keep = research.dedupe_usdc(archive.screen(syms, "4h", ph["screen"], MIN_QV))   # 500만 달러 (회장 결정)
    syms = [s for s, _ in keep]
    if add_big:   # 참고용: 선정 달 뒤에 상장한 대형 종목도 넣는다(상장 사실을 미리 아는 셈이라 판정에 쓰지 않음)
        syms += sorted(b for b in BIG if b not in syms and b in set(archive.list_symbols(cfg["exchange"]["quotes"])))
    warm = (pd.Period(ph["start"], "M") - 2).strftime("%Y-%m")   # 분석 창 30일 + ATR 준비에 충분
    months = archive.months(warm, ph["end"])
    data = {s: research.tradable(df) for s, df in archive.load_many(syms, "4h", months).items()}
    data = {s: df for s, df in data.items() if len(df)}
    from concurrent.futures import ThreadPoolExecutor
    with ThreadPoolExecutor(16) as pool:
        fl = list(pool.map(lambda s: research.load_funding(s, months), syms))
    fund = research.to_portfolio_funding({s: f[0] for s, f in zip(syms, fl)})
    miss = sum(f[2] for f in fl)
    s_ms, e_ms = research.period_ms(ph["start"], ph["end"])
    data = {s: df[df.index < e_ms] for s, df in data.items()}
    return keep, data, fund, miss, s_ms, e_ms


def _row(p, scen, rule, res, with_detail=False) -> dict:
    row = {"params": p, "scenario": scen, "liq_rule": rule, "m": metrics(res)}
    if with_detail:
        row["monthly"] = monthly_returns(res)
    return row


def _print(row):
    m = row["m"]
    keys = ("trades", "symbols", "win_rate", "avg_r", "pf_r", "payoff", "max_dd_r", "final_equity", "cagr_pct",
            "max_dd_pct", "liquidations", "liquidation_pnl", "max_loss_streak", "worst_trade_pct_of_equity",
            "fills", "exits", "big_trades", "plans")
    print(json.dumps({"params": row["params"], "scen": row["scenario"], "rule": row["liq_rule"],
                      **{k: m.get(k) for k in keys}}, ensure_ascii=False, default=str))


def main(argv=None):
    from .config import DATA_DIR, load_config
    ap = argparse.ArgumentParser(prog="trading.ladder_sim")
    ap.add_argument("cmd", choices=["grid", "eval"])
    ap.add_argument("--phase", choices=["train", "valid"], default="train")
    ap.add_argument("--params", default=None)
    ap.add_argument("--neighbors", action="store_true")
    ap.add_argument("--capital", type=float, default=10_000.0)
    ap.add_argument("--workers", type=int, default=4)
    ap.add_argument("--add-big", action="store_true", help="참고용: 선정 달 뒤 상장한 대형 종목(BIG)도 종목에 넣음")
    a = ap.parse_args(argv)
    cfg = load_config()
    bt = cfg["backtest"]
    taker, slip = bt["taker_fee"], bt["slippage_bps"]
    keep, data, fund, miss, s_ms, e_ms = load(a.phase, cfg, a.add_big)
    big_in = sorted(s for s in data if s in BIG)
    print(f"[sr_ladder / {a.phase}] 종목 {len(keep)}개(봉 있음 {len(data)}), 대형 종목 {big_in}, "
          f"펀딩 파일 빠진 종목·달 {miss}개, 메이커 {MAKER_FEE}, 테이커 {taker}, 슬리피지 {slip}bp, 거래대금 필터 {MIN_QV:,}")
    if a.cmd == "grid":
        sets, runs = combos(), [("all5", "skip")]
    else:
        base = json.loads(a.params)
        sets = [base] + (neighbors(base) if a.neighbors else [])
        runs = [(sc, "skip") for sc in SCENARIOS] + [(sc, "off") for sc in SCENARIOS]
    plans = best_plans(data, sets, s_ms, e_ms, MIN_QV, a.workers)
    bars = {s: Bars.of(df) for s, df in data.items()}
    rows = []
    d = DATA_DIR / "research"
    d.mkdir(parents=True, exist_ok=True)
    for i, p in enumerate(sets):
        st = SrLadder(**p)
        for sc, rule in runs:
            if a.cmd == "eval" and i > 0 and rule == "off":
                continue
            res = simulate(plans[_key(p)], bars, s_ms, e_ms, lev_fn(sc), capital=a.capital, taker=taker,
                           slip_bps=slip, funding=fund, plan_days=st.plan_days, max_hold_days=st.max_hold_days,
                           liq_rule=rule)
            role = "grid" if a.cmd == "grid" else ("best" if i == 0 else "neighbor")
            row = _row(p, sc, rule, res, with_detail=(a.cmd == "eval" and i == 0)) | {"role": role}
            rows.append(row)
            _print(row)
            if a.cmd == "eval" and i == 0:
                tag = f"sr_ladder_{a.phase}{'_addbig' if a.add_big else ''}_{sc}_{rule}"
                trades_frame(res).to_csv(d / f"{tag}_trades.csv", index=False)
                res.curve.assign(time=pd.to_datetime(res.curve.ts, unit="ms")).to_csv(d / f"{tag}_equity.csv",
                                                                                      index=False)
    out = {"phase": a.phase, "universe": len(keep), "big_in_universe": big_in, "funding_missing": miss,
           "maker_fee": MAKER_FEE, "taker_fee": taker, "slippage_bps": slip, "min_qv": MIN_QV, "rows": rows}
    if a.cmd == "grid":
        out["best"] = pick_best(rows)["params"]
        print("학습 최적값(검증규칙 5절):", out["best"])
    if a.cmd == "eval":
        for r in rows:
            if r["role"] == "best":
                print(f"\n=== 고정값 {r['scenario']} / {r['liq_rule']} ===")
                print(json.dumps({k: r[k] for k in ("m", "monthly")}, ensure_ascii=False, indent=1, default=str))
    (d / f"sr_ladder_{a.phase}{'' if a.cmd == 'grid' else '_eval'}{'_addbig' if a.add_big else ''}.json").write_text(
        json.dumps(out, ensure_ascii=False, indent=1, default=str))


if __name__ == "__main__":
    main()
