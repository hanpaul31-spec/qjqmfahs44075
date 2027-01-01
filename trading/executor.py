"""실전 운영: 종목 훑기 → 신호 → 위험 검사 → 주문(진입 + 거래소 손절·익절).
live=False 이면 주문을 내지 않고 계획만 기록한다."""
from __future__ import annotations

from . import journal
from .data import fetch_ohlcv
from .risk import RiskState, size_position
from .strategies import build
from .universe import select


def equity_and_positions(ex, quotes):
    bal = ex.fetch_balance()
    equity = sum(float((bal.get("total") or {}).get(q) or 0) for q in quotes)
    positions = [p for p in ex.fetch_positions() if abs(float(p.get("contracts") or 0)) > 0]
    used = sum(float(p.get("initialMargin") or 0) for p in positions)
    return equity, positions, used


def run_once(ex, cfg: dict, live: bool) -> list[dict]:
    rc, quotes = cfg["risk"], cfg["exchange"]["quotes"]
    strat = build(cfg)
    equity, positions, used = equity_and_positions(ex, quotes)
    state = RiskState()
    state.update(equity)
    journal.log("cycle", equity=equity, open_positions=len(positions), live=live)
    ok, why = state.can_open(rc)
    if not ok:
        journal.log("blocked", reason=why)
        return []
    held = {p["symbol"] for p in positions}
    if live:
        cleanup_orphans(ex, held)
    slots = rc["max_open_positions"] - len(positions)
    actions = []
    for sym in select(ex, cfg):
        if slots <= 0:
            break
        if sym in held:
            continue
        df = fetch_ohlcv(ex, sym, cfg["strategy"]["timeframe"], strat.warmup + 50)
        sig = strat.signal(df)
        if not sig:
            continue
        m = ex.market(sym)
        min_cost = ((m.get("limits") or {}).get("cost") or {}).get("min") or 5.0
        sz = size_position(equity, sig.entry, sig.stop, rc, used, min_cost)
        plan = {"symbol": sym, "side": sig.side, "entry": sig.entry, "stop": sig.stop,
                "tp": sig.take_profit, "qty": sz.qty, "lev": sz.leverage, "reason": sig.reason}
        if not sz.ok:
            journal.log("skip", **plan, why=sz.reason)
            continue
        if live:
            plan["orders"] = place(ex, cfg, sym, sig, sz)
        journal.log("entry" if live else "plan", **plan)
        actions.append(plan)
        used += sz.margin
        slots -= 1
    return actions


def place(ex, cfg, sym, sig, sz) -> dict:
    """진입 시장가 + 거래소에 손절(필수)·익절 예약. 손절 예약이 실패하면 즉시 청산한다."""
    try:
        ex.set_margin_mode(cfg["exchange"]["margin_mode"], sym)
    except Exception as e:  # 이미 같은 모드면 오류가 날 수 있음
        journal.log("warn", symbol=sym, msg=f"margin_mode: {e}")
    ex.set_leverage(sz.leverage, sym)
    qty = float(ex.amount_to_precision(sym, sz.qty))
    side = "buy" if sig.side == "long" else "sell"
    exit_side = "sell" if side == "buy" else "buy"
    entry = ex.create_order(sym, "market", side, qty)
    out = {"entry_id": entry.get("id")}
    try:
        sl = ex.create_order(sym, "market", exit_side, qty, None,
                             {"stopLossPrice": float(ex.price_to_precision(sym, sig.stop)),
                              "reduceOnly": True, "workingType": "MARK_PRICE"})
        out["stop_id"] = sl.get("id")
    except Exception as e:
        journal.log("error", symbol=sym, msg=f"손절 예약 실패 → 즉시 청산: {e}")
        ex.create_order(sym, "market", exit_side, qty, None, {"reduceOnly": True})
        out["emergency_close"] = True
        return out
    if sig.take_profit:
        try:
            tp = ex.create_order(sym, "market", exit_side, qty, None,
                                 {"takeProfitPrice": float(ex.price_to_precision(sym, sig.take_profit)),
                                  "reduceOnly": True, "workingType": "MARK_PRICE"})
            out["tp_id"] = tp.get("id")
        except Exception as e:
            journal.log("warn", symbol=sym, msg=f"익절 예약 실패(손절은 걸려 있음): {e}")
    return out


def kill_all(ex, cfg) -> list[str]:
    """비상 정지: 모든 미체결 주문 취소 + 모든 포지션 시장가 청산."""
    done = []
    _, positions, _ = equity_and_positions(ex, cfg["exchange"]["quotes"])
    for p in positions:
        sym = p["symbol"]
        try:
            ex.cancel_all_orders(sym)
        except Exception as e:
            journal.log("warn", symbol=sym, msg=f"주문 취소 실패: {e}")
        qty = abs(float(p["contracts"]))
        side = "sell" if p.get("side") == "long" else "buy"
        ex.create_order(sym, "market", side, qty, None, {"reduceOnly": True})
        done.append(sym)
    journal.log("kill", closed=done)
    return done


def cleanup_orphans(ex, held: set[str]):
    """포지션이 끝났는데 남아 있는 손절·익절 예약 주문을 취소한다."""
    try:
        orders = ex.fetch_open_orders()
    except Exception as e:
        journal.log("warn", msg=f"미체결 조회 실패: {e}")
        return
    for sym in {o["symbol"] for o in orders} - held:
        try:
            ex.cancel_all_orders(sym)
            journal.log("cleanup", symbol=sym)
        except Exception as e:
            journal.log("warn", symbol=sym, msg=f"남은 주문 취소 실패: {e}")
