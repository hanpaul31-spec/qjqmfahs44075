from datetime import datetime, timezone

import pytest

from trading import risk
from trading.config import load_config

RC = load_config()["risk"]


def test_risk_per_trade_is_respected():
    s = risk.size_position(10_000, entry=100, stop=98, risk_cfg=RC)
    assert s.ok
    assert s.risk_usd == pytest.approx(10_000 * RC["risk_per_trade"], rel=1e-6)
    assert s.leverage <= RC["max_leverage"]


def test_notional_cap():
    s = risk.size_position(10_000, entry=100, stop=99.99, risk_cfg=RC)   # 아주 좁은 손절
    assert s.notional <= 10_000 * RC["max_notional_per_trade"] + 1e-6
    assert s.risk_usd < 10_000 * RC["risk_per_trade"]


def test_margin_usage_limit():
    used = 10_000 * RC["max_margin_usage"]
    s = risk.size_position(10_000, 100, 98, RC, used_margin=used)
    assert not s.ok


def test_bad_inputs_rejected():
    assert not risk.size_position(10_000, 100, 100, RC).ok
    assert not risk.size_position(0, 100, 98, RC).ok
    assert not risk.size_position(10_000, 100, 40, RC).ok   # 손절 60%


def test_daily_loss_and_drawdown(tmp_path, monkeypatch):
    monkeypatch.setattr(risk, "STOP_FILE", tmp_path / "STOP")
    st = risk.RiskState(tmp_path / "s.json")
    t = datetime(2027, 1, 1, tzinfo=timezone.utc)
    st.update(10_000, t)
    assert st.can_open(RC)[0]
    st.update(10_000 * (1 - RC["daily_loss_limit"]) - 1, t)
    assert not st.can_open(RC)[0]
    st.update(9_800, datetime(2027, 1, 2, tzinfo=timezone.utc))          # 다음 날 재개
    assert st.can_open(RC)[0]
    st.update(10_000 * (1 - RC["max_drawdown"]) - 1, datetime(2027, 1, 3, tzinfo=timezone.utc))
    ok, why = st.can_open(RC)
    assert not ok and "낙폭" in why
    assert not st.can_open(RC)[0]      # 중단은 resume 전까지 유지
    st.resume()
    assert st.can_open(RC)[0]


def test_stop_file_blocks(tmp_path, monkeypatch):
    f = tmp_path / "STOP"; f.write_text("x")
    monkeypatch.setattr(risk, "STOP_FILE", f)
    st = risk.RiskState(tmp_path / "s.json"); st.update(10_000)
    assert not st.can_open(RC)[0]
