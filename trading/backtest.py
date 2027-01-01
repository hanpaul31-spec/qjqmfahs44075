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
    r = pd.Series([t.r for t in trades])
    eq = r.cumsum()
    dd = (eq - eq.cummax()).min()
    wins, losses = r[r > 0].sum(), -r[r < 0].sum()
    return {
        "trades": len(r),
        "win_rate": round((r > 0).mean(), 3),
        "avg_r": round(r.mean(), 3),
        "total_r": round(r.sum(), 2),
        "profit_factor": round(wins / losses, 2) if losses else float("inf"),
        "max_dd_r": round(dd, 2),
    }


def to_frame(trades: list[Trade]) -> pd.DataFrame:
    return pd.DataFrame([asdict(t) for t in trades])
