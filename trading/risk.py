"""위험 관리: 포지션 크기 계산과 거래 중단 판단. 주문은 반드시 여기를 통과해야 한다."""
from __future__ import annotations

import json
import math
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

from .config import DATA_DIR, STOP_FILE


@dataclass
class Sizing:
    qty: float
    notional: float
    leverage: int
    margin: float
    risk_usd: float
    ok: bool
    reason: str = ""


def size_position(equity: float, entry: float, stop: float, risk_cfg: dict,
                  used_margin: float = 0.0, min_notional: float = 5.0) -> Sizing:
    """손절까지 가면 자산의 risk_per_trade 만큼만 잃도록 수량을 정한다."""
    dist = abs(entry - stop)
    if equity <= 0 or entry <= 0 or dist <= 0:
        return Sizing(0, 0, 0, 0, 0, False, "가격·손절·자산 값 오류")
    if dist / entry > 0.5:
        return Sizing(0, 0, 0, 0, 0, False, "손절 폭이 50% 초과")
    risk_usd = equity * risk_cfg["risk_per_trade"]
    qty = risk_usd / dist
    notional = qty * entry
    cap = equity * risk_cfg["max_notional_per_trade"]
    if notional > cap:                      # 명목가치 상한
        notional, qty = cap, cap / entry
    # 포지션 하나에 배정할 증거금 = 증거금 한도 ÷ 최대 포지션 수. 그 안에 들도록 레버리지를 고른다.
    slot = equity * risk_cfg["max_margin_usage"] / risk_cfg["max_open_positions"]
    lev = max(1, min(int(risk_cfg["max_leverage"]), math.ceil(notional / slot)))
    margin = notional / lev
    free = equity * risk_cfg["max_margin_usage"] - used_margin
    if margin > free:                       # 전체 증거금 사용 상한
        if free <= 0:
            return Sizing(0, 0, lev, 0, 0, False, "증거금 사용 한도 도달")
        margin = free
        notional = margin * lev
        qty = notional / entry
    if notional < min_notional:
        return Sizing(qty, notional, lev, margin, qty * dist, False, f"최소 주문금액 {min_notional} 미만")
    return Sizing(qty, notional, lev, margin, qty * dist, True)


class RiskState:
    """하루 손실 한도·최대 낙폭을 추적한다. data/state.json 에 저장."""

    def __init__(self, path: Path = DATA_DIR / "state.json"):
        self.path = path
        self.s = json.loads(path.read_text()) if path.exists() else {}

    def save(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text(json.dumps(self.s, indent=2))

    def update(self, equity: float, now: datetime | None = None):
        now = now or datetime.now(timezone.utc)
        day = now.strftime("%Y-%m-%d")
        if self.s.get("day") != day:
            self.s["day"], self.s["day_start_equity"] = day, equity
        self.s["peak_equity"] = max(self.s.get("peak_equity", equity), equity)
        self.s["last_equity"] = equity
        self.save()

    def can_open(self, risk_cfg: dict) -> tuple[bool, str]:
        if STOP_FILE.exists():
            return False, "STOP 파일 있음 — 신규 진입 중단"
        if self.s.get("halted"):
            return False, f"전면 중단 상태: {self.s['halted']} (회장 검토 후 'resume')"
        eq, start, peak = self.s.get("last_equity"), self.s.get("day_start_equity"), self.s.get("peak_equity")
        if eq is None:
            return False, "자산 정보 없음"
        if peak and eq <= peak * (1 - risk_cfg["max_drawdown"]):
            self.s["halted"] = f"최대 낙폭 {risk_cfg['max_drawdown']:.0%} 도달"
            self.save()
            return False, self.s["halted"]
        if start and eq <= start * (1 - risk_cfg["daily_loss_limit"]):
            return False, f"하루 손실 한도 {risk_cfg['daily_loss_limit']:.0%} 도달 — 내일 재개"
        return True, ""

    def resume(self):
        self.s.pop("halted", None)
        self.s["peak_equity"] = self.s.get("last_equity", self.s.get("peak_equity"))
        self.save()
