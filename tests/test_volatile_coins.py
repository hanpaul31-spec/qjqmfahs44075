"""volatile_coins 래퍼 (가짜 데이터, 네트워크 없음)."""
import numpy as np
import pandas as pd

from trading import magma_river as mr
from trading import volatile_coins as vc

T0 = 1_735_689_600_000          # 2025-01-01 00:00 UTC


def h4_df(close, t0=T0, vol=1.0):
    c = np.asarray(close, float)
    idx = pd.Index(t0 + np.arange(len(c)) * mr.H4_MS, name="ts")
    return pd.DataFrame({"open": c, "high": c * 1.01, "low": c * 0.99, "close": c,
                         "volume": vol, "quote_volume": 1e7}, index=idx)


def test_magma_river_module_untouched():
    # 래퍼가 기존 분석의 종목·격자를 바꾸지 않는다
    assert mr.SYMBOLS == {"MAGMAUSDT": "2025-12", "RIVERUSDT": "2025-10"}
    assert len(mr.combos()) == 96 and mr.MARGIN_FRAC == 0.4 and mr.LEVS == [1, 5]


def test_eligible_needs_listing_before_cutoff_and_trading_at_end():
    n = 6 * 40
    df = h4_df(np.full(n, 10.0))
    last = int(df.index[-1])
    assert vc.eligible(df, T0 + mr.DAY_MS, last)
    assert not vc.eligible(df, T0, last)                 # 기준 시각 뒤 상장
    dead = df.copy()
    dead.iloc[-6:, dead.columns.get_loc("volume")] = 0.0  # 마지막 하루 거래 없음(상장폐지)
    assert not vc.eligible(dead, T0 + mr.DAY_MS, last)


def test_rank_candidates_sorts_by_daily_volatility():
    rng = np.random.default_rng(0)
    n = 6 * 60
    calm = h4_df(100 * np.exp(np.cumsum(rng.normal(0, 0.005, n))))
    wild = h4_df(100 * np.exp(np.cumsum(rng.normal(0, 0.05, n))))
    late = h4_df(100 * np.exp(np.cumsum(rng.normal(0, 0.2, n))), t0=T0 + 10 * mr.DAY_MS)
    frames = {"CALM": calm, "WILD": wild, "LATE": late}
    t1 = T0 + 60 * mr.DAY_MS
    out = vc.rank_candidates(frames, {k: 1e7 for k in frames}, T0, t1, T0 + mr.DAY_MS, int(calm.index[-1]))
    assert [r["symbol"] for r in out] == ["WILD", "CALM"]
    assert out[0]["daily_vol_pct"] > out[1]["daily_vol_pct"]


def _rows(rets):
    return [{"label": lb, "full_1x": {"total_return_pct": v}} for lb, v in rets.items()]


def test_common_top_counts_symbols_in_top():
    a = _rows({"x": 10.0, "y": 5.0, "z": -1.0})
    b = _rows({"x": 3.0, "y": 8.0, "z": None})
    out = vc.common_top({"A": a, "B": b}, top=1)
    by = {r["label"]: r for r in out}
    assert by["x"]["in_top"] == 1 and by["y"]["in_top"] == 1 and by["z"]["in_top"] == 0
    assert by["x"]["ranks"] == {"A": 1, "B": 2} and by["x"]["mean_rank"] == 1.5
    assert by["z"]["profitable"] == 0 and by["x"]["profitable"] == 2
    assert out[-1]["label"] == "z"
