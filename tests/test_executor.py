"""가짜 거래소로 실전 주문 흐름을 확인한다 (실제 바이낸스 호출 없음)."""
from trading import executor
from trading.strategies.base import Signal
from trading.risk import Sizing

CFG = {"exchange": {"margin_mode": "isolated", "quotes": ["USDT"]}}


class FakeEx:
    def __init__(self, fail_stop=False):
        self.orders, self.fail_stop = [], fail_stop
        self.positions = []

    def set_margin_mode(self, *a): pass
    def set_leverage(self, *a): pass
    def amount_to_precision(self, s, q): return f"{q:.3f}"
    def price_to_precision(self, s, p): return f"{p:.2f}"
    def create_order(self, sym, typ, side, qty, price=None, params=None):
        params = params or {}
        if self.fail_stop and "stopLossPrice" in params:
            raise RuntimeError("stop rejected")
        self.orders.append((sym, side, qty, params))
        return {"id": str(len(self.orders))}
    def fetch_balance(self): return {"total": {"USDT": 1000}}
    def fetch_positions(self): return self.positions
    def cancel_all_orders(self, sym): self.orders.append((sym, "cancel", 0, {}))


SIG = Signal("long", 100.0, 98.0, 104.0, "test")
SZ = Sizing(1.0, 100.0, 2, 50.0, 2.0, True)


def test_entry_places_stop_and_tp(tmp_path, monkeypatch):
    monkeypatch.setattr(executor.journal, "LOG_DIR", tmp_path)
    ex = FakeEx()
    out = executor.place(ex, CFG, "X/USDT:USDT", SIG, SZ)
    assert "stop_id" in out and "tp_id" in out
    stop = [o for o in ex.orders if "stopLossPrice" in o[3]][0]
    assert stop[1] == "sell" and stop[3]["reduceOnly"]


def test_stop_failure_closes_immediately(tmp_path, monkeypatch):
    monkeypatch.setattr(executor.journal, "LOG_DIR", tmp_path)
    ex = FakeEx(fail_stop=True)
    out = executor.place(ex, CFG, "X/USDT:USDT", SIG, SZ)
    assert out.get("emergency_close")
    assert ex.orders[-1][1] == "sell" and ex.orders[-1][3].get("reduceOnly")


def test_kill_closes_all(tmp_path, monkeypatch):
    monkeypatch.setattr(executor.journal, "LOG_DIR", tmp_path)
    ex = FakeEx()
    ex.positions = [{"symbol": "A/USDT:USDT", "contracts": 2, "side": "long"},
                    {"symbol": "B/USDT:USDT", "contracts": 3, "side": "short"}]
    closed = executor.kill_all(ex, CFG)
    assert closed == ["A/USDT:USDT", "B/USDT:USDT"]
    closes = [o for o in ex.orders if o[1] in ("buy", "sell")]
    assert closes[0][1] == "sell" and closes[1][1] == "buy"
    assert all(o[3].get("reduceOnly") for o in closes)
