"""백테스트: 종목별로 봉을 하나씩 넘기며 전략을 실행한다.
- 신호는 봉 마감 기준, 진입은 다음 봉 시가
- 한 봉에서 손절·익절이 모두 닿으면 손절로 본다 (보수적)
- 수수료·슬리피지 반영, 펀딩비는 반영하지 않음 (결과를 실제보다 좋게 볼 수 있음)
결과는 R(1R = 한 번 거래의 계획 손실액) 단위로 낸다.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass

import pandas as pd


@dataclass
class Trade:
    symbol: str
    side: str
    entry_ts: int
    exit_ts: int
    entry: float
    exit: float
    stop: float
    r: float          # 수수료 포함 손익 (R 단위)
    why: str


def run_symbol(df: pd.DataFrame, strat, symbol: str, fee: float, slip_bps: float) -> list[Trade]:
    d = strat.prepare(df).reset_index()
    slip = slip_bps / 10000
    trades, pos = [], None
    for i in range(strat.warmup, len(d) - 1):
        bar = d.iloc[i]
        if pos:
            hit_sl = bar.low <= pos["stop"] if pos["side"] == "long" else bar.high >= pos["stop"]
            hit_tp = pos["tp"] is not None and (bar.high >= pos["tp"] if pos["side"] == "long" else bar.low <= pos["tp"])
            px, why = (pos["stop"], "손절") if hit_sl else ((pos["tp"], "익절") if hit_tp else (None, ""))
            if px is not None:
                trades.append(_close(symbol, pos, bar.ts, px, why, fee, slip))
                pos = None
        if pos is None:
            sig = strat.signal_from_row(bar)
            if sig:
                nxt = d.iloc[i + 1]
                entry = nxt.open
                shift = entry - sig.entry            # 다음 봉 시가 기준으로 손절·익절을 평행이동
                pos = {"side": sig.side, "entry": entry, "stop": sig.stop + shift,
                       "tp": None if sig.take_profit is None else sig.take_profit + shift,
                       "ts": nxt.ts}
    if pos:
        last = d.iloc[-1]
        trades.append(_close(symbol, pos, last.ts, last.close, "기간 종료", fee, slip))
    return trades


def _close(symbol, pos, ts, px, why, fee, slip) -> Trade:
    sgn = 1 if pos["side"] == "long" else -1
    entry = pos["entry"] * (1 + sgn * slip)
    exit_ = px * (1 - sgn * slip)
    risk = abs(pos["entry"] - pos["stop"])
    pnl = sgn * (exit_ - entry) - fee * (entry + exit_)
    return Trade(symbol, pos["side"], int(pos["ts"]), int(ts), entry, exit_, pos["stop"], pnl / risk, why)


def summarize(trades: list[Trade]) -> dict:
    if not trades:
        return {"trades": 0}
    trades = sorted(trades, key=lambda t: (t.exit_ts, t.entry_ts))   # 여러 종목을 합칠 때 낙폭은 시간순으로 계산
    r = pd.Series([t.r for t in trades])
    eq = r.cumsum()
    dd = (eq - eq.cummax()).min()
    wins, losses = r[r > 0].sum(), -r[r < 0].sum()
    return {
        "trades": len(r),
        "win_rate": round(float((r > 0).mean()), 3),
        "avg_r": round(float(r.mean()), 3),
        "total_r": round(float(r.sum()), 2),
        "profit_factor": round(float(wins / losses), 2) if losses else float("inf"),
        "max_dd_r": round(float(dd), 2),
    }


def to_frame(trades: list[Trade]) -> pd.DataFrame:
    return pd.DataFrame([asdict(t) for t in trades])


def report(trades: list[Trade], group=None, risk_pct: float = 0.5) -> dict:
    """승인 기준 점검용 분해: 전체·앞뒤 절반·롱숏·그룹(예: 코인/TradFi)·종목 상하위·연도별.
    group: symbol → 그룹 이름 함수 (없으면 생략)."""
    if not trades:
        return {"전체": {"trades": 0}}
    df = to_frame(trades)
    t0, t1 = int(df.entry_ts.min()), int(df.exit_ts.max())
    mid = (t0 + t1) // 2
    pick = lambda mask: summarize([t for t, m in zip(trades, mask) if m])
    out = {"전체": summarize(trades) | {"symbols": df.symbol.nunique(),
                                       "from": str(pd.to_datetime(t0, unit="ms").date()),
                                       "to": str(pd.to_datetime(t1, unit="ms").date())}}
    out["앞절반"] = pick(df.entry_ts < mid)
    out["뒤절반"] = pick(df.entry_ts >= mid)
    out["절반기준일"] = str(pd.to_datetime(mid, unit="ms").date())
    out["롱"] = pick(df.side == "long")
    out["숏"] = pick(df.side == "short")
    if group:
        g = df.symbol.map(group)
        for name in sorted(g.unique()):
            out[f"그룹:{name}"] = pick(g == name) | {"symbols": df.symbol[g == name].nunique()}
    by = df.groupby("symbol").r.agg(trades="count", total_r="sum").sort_values("total_r")
    by["total_r"] = by.total_r.round(2)
    out["종목상위5"] = by.tail(5)[::-1].reset_index().to_dict("records")
    out["종목하위5"] = by.head(5).reset_index().to_dict("records")
    yr = pd.to_datetime(df.exit_ts, unit="ms").dt.year
    out["연도별"] = {int(y): summarize([t for t, m in zip(trades, yr == y) if m]) for y in sorted(yr.unique())}
    o = out["전체"]
    out["자산%근사"] = {"risk_per_trade_pct": risk_pct, "total_pct": round(o["total_r"] * risk_pct, 1),
                      "max_dd_pct": round(o["max_dd_r"] * risk_pct, 1),
                      "note": "단순 합산(복리·동시 포지션 3개 한도 미반영) 근사"}
    return out
