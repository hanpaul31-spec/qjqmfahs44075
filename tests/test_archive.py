"""공개 저장소 로더: 네트워크 없이 가짜 zip 으로 CSV→DataFrame 변환을 검사한다."""
import io
import zipfile

import pytest

from trading import archive
from trading.backtest import report, run_symbol
from trading.strategies import TrendBreakout

ROWS = [
    "1735689600000,100.0,110.0,95.0,105.0,10.0,1735703999999,1050.0,5,4.0,420.0,0",
    "1735704000000,105.0,108.0,101.0,102.0,20.0,1735718399999,2040.0,7,9.0,918.0,0",
]
HEADER = ",".join(archive.CSV_COLS)


def fake_zip(lines):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("BTCUSDT-4h-2025-01.csv", "\n".join(lines) + "\n")
    return buf.getvalue()


@pytest.mark.parametrize("lines", [[HEADER] + ROWS, ROWS], ids=["머리줄있음", "머리줄없음"])
def test_parse_zip(lines):
    df = archive.parse_zip(fake_zip(lines))
    assert list(df.columns) == ["open", "high", "low", "close", "volume", "quote_volume"]
    assert df.index.name == "ts" and df.index.dtype == "int64"
    assert list(df.index) == [1735689600000, 1735704000000]
    assert df.loc[1735689600000, "high"] == 110.0
    assert df.loc[1735704000000, "quote_volume"] == 2040.0


def test_parse_zip_drops_duplicate_and_sorts():
    df = archive.parse_zip(fake_zip([HEADER, ROWS[1], ROWS[0], ROWS[0]]))
    assert list(df.index) == [1735689600000, 1735704000000]


def test_load_period_uses_cache(tmp_path, monkeypatch):
    monkeypatch.setattr(archive, "CACHE", tmp_path)
    calls = []
    monkeypatch.setattr(archive, "_get", lambda url: calls.append(url) or fake_zip(ROWS))
    a = archive.load_period("BTCUSDT", "4h", "2025-01")
    b = archive.load_period("BTCUSDT", "4h", "2025-01")
    assert len(calls) == 1 and a.equals(b)
    monkeypatch.setattr(archive, "_get", lambda url: calls.append(url) or None)
    assert archive.load_period("OLDUSDT", "4h", "2025-01") is None
    assert archive.load_period("OLDUSDT", "4h", "2025-01") is None   # 없음도 캐시
    assert len(calls) == 2


def test_tradfi_classification():
    assert archive.is_tradfi("TSLAUSDT") and archive.is_tradfi("XAUUSDT")
    assert not archive.is_tradfi("BTCUSDT") and not archive.is_tradfi("ETHUSDC")


def test_report_sections():
    import numpy as np
    from tests.test_strategy_backtest import make
    t = run_symbol(make(list(100 * 1.005 ** np.arange(400)) + [300] * 5), TrendBreakout(), "T", 0.0005, 5)
    rep = report(t, lambda s: "코인")
    for k in ("전체", "앞절반", "뒤절반", "롱", "숏", "그룹:코인", "연도별", "자산%근사"):
        assert k in rep
    assert rep["전체"]["trades"] == len(t)
