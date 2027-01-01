"""바이낸스 공식 공개 과거 데이터 저장소(data.binance.vision) 로더.

- API(fapi) 없이 월별·일별 봉 zip 을 받아 data/archive/ 에 캐시한다 (git 제외 폴더).
- 대상: USDⓈ-M 선물(um) 의 USDT·USDC 무기한 종목. 분기물(이름에 '_')은 뺀다.
- CSV 열: open_time,open,high,low,close,volume,close_time,quote_volume,count,
          taker_buy_volume,taker_buy_quote_volume,ignore (옛 파일은 머리줄 없음)
"""
from __future__ import annotations

import io
import re
import time
import urllib.error
import urllib.parse
import urllib.request
import zipfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pandas as pd

from .config import DATA_DIR

BASE = "https://s3-ap-northeast-1.amazonaws.com/data.binance.vision"
PREFIX = "data/futures/um"
CACHE = DATA_DIR / "archive"
CSV_COLS = ["open_time", "open", "high", "low", "close", "volume", "close_time",
            "quote_volume", "count", "taker_buy_volume", "taker_buy_quote_volume", "ignore"]
OUT_COLS = ["open", "high", "low", "close", "volume", "quote_volume"]

# 주식·ETF·원자재(TradFi) 토큰으로 보는 기초자산 — 공개 저장소에는 종목 종류 정보가 없어
# 이름·가격대로 수동 분류한다(추정). 목록에 없으면 코인으로 본다.
TRADFI_BASES = {
    "SOXL", "SOXS", "TQQQ", "SQQQ", "UVXY", "KORU", "SKHYNIX", "SKHY", "SAMSUNG", "DRAM", "MUU",
    "SNXX", "MVLL", "INTW", "SKDD", "CSOPSKHYNIX2L", "SPCX", "ANT", "ANTHROPIC", "NBIS", "MRVL",
    "LITE", "CRWV", "ZHONGJI", "AAOI", "XAUT", "CBRS", "ZHIPU", "AXTI", "COHR", "RKLB", "IREN",
    "MINIMAX", "UNITREE", "BE",
    "XAU", "XAG", "XPT", "XPD", "PAXG", "COPPER", "NATGAS", "CL", "BZ", "WTI", "BRENT",
    "TSLA", "MSTR", "COIN", "HOOD", "NVDA", "AAPL", "AMZN", "GOOGL", "GOOG", "META", "MSFT",
    "CRCL", "PLTR", "INTC", "AMD", "QQQ", "SPY", "NFLX", "BABA", "ORCL", "AVGO", "TSM",
    "MU", "SNDK", "SMCI", "IBM", "UBER", "SHOP", "PYPL", "GME", "AMC", "RIVN", "SBET", "BMNR",
    "GLXY", "IWM", "DIA", "EWY", "EWJ",
}


def _get(url: str, tries: int = 4) -> bytes | None:
    """GET. 404 면 None. 일시 오류는 재시도."""
    for k in range(tries):
        try:
            with urllib.request.urlopen(url, timeout=60) as r:
                return r.read()
        except urllib.error.HTTPError as e:
            if e.code == 404:
                return None
            err = e
        except (urllib.error.URLError, TimeoutError, ConnectionError) as e:
            err = e
        time.sleep(1.5 * (k + 1))
    raise RuntimeError(f"다운로드 실패: {url} ({err})")


def list_symbols(quotes=("USDT", "USDC")) -> list[str]:
    """um 월별 klines 폴더의 종목 목록 (무기한만: '_' 포함 분기물 제외)."""
    out, marker = [], ""
    while True:
        url = f"{BASE}?delimiter=/&prefix={PREFIX}/monthly/klines/" + (f"&marker={marker}" if marker else "")
        xml = _get(url).decode()
        out += re.findall(r"<Prefix>" + PREFIX + r"/monthly/klines/([^/<]+)/</Prefix>", xml)
        nxt = re.search(r"<NextMarker>([^<]+)</NextMarker>", xml)
        if "<IsTruncated>true</IsTruncated>" not in xml or not nxt:
            break
        marker = nxt.group(1)
    return sorted(s for s in set(out) if "_" not in s and s.endswith(tuple(quotes)))


def parse_zip(raw: bytes) -> pd.DataFrame:
    """봉 zip(bytes) → DataFrame. 인덱스 ts = open_time(ms)."""
    with zipfile.ZipFile(io.BytesIO(raw)) as z:
        name = next(n for n in z.namelist() if n.endswith(".csv"))
        text = z.read(name).decode()
    first = text.split("\n", 1)[0]
    has_header = not first[:1].isdigit()
    df = pd.read_csv(io.StringIO(text), header=0 if has_header else None)
    if not has_header:
        df.columns = CSV_COLS[: len(df.columns)]
    df = df.rename(columns={"open_time": "ts"})
    df["ts"] = df["ts"].astype("int64")
    df = df.set_index("ts")[OUT_COLS].astype(float)
    return df[~df.index.duplicated()].sort_index()


def _file(symbol: str, tf: str, period: str, daily: bool) -> tuple[str, Path]:
    kind = "daily" if daily else "monthly"
    name = f"{symbol}-{tf}-{period}.zip"
    q = urllib.parse.quote
    return f"{BASE}/{PREFIX}/{kind}/klines/{q(symbol)}/{tf}/{q(name)}", CACHE / kind / symbol / tf / name


def load_period(symbol: str, tf: str, period: str, daily: bool = False) -> pd.DataFrame | None:
    """월('2026-11') 또는 일('2026-12-31') 파일 하나. 없으면 None. 캐시 사용(없음도 .missing 으로 기억)."""
    url, path = _file(symbol, tf, period, daily)
    miss = path.with_suffix(".missing")
    if path.exists():
        return parse_zip(path.read_bytes())
    if miss.exists():
        return None
    raw = _get(url)
    path.parent.mkdir(parents=True, exist_ok=True)
    if raw is None:
        miss.touch()
        return None
    path.write_bytes(raw)
    return parse_zip(raw)


def months(start: str, end: str) -> list[str]:
    return [p.strftime("%Y-%m") for p in pd.period_range(start, end, freq="M")]


def days(start: str, end: str) -> list[str]:
    return [d.strftime("%Y-%m-%d") for d in pd.date_range(start, end, freq="D")]


def month_days(month: str) -> list[str]:
    p = pd.Period(month, freq="M")
    return days(p.start_time.strftime("%Y-%m-%d"), p.end_time.strftime("%Y-%m-%d"))


def load_symbol(symbol: str, tf: str, month_list: list[str], daily_fallback_last: bool = True) -> pd.DataFrame:
    """월 파일을 이어 붙인다. 마지막 달의 월 파일이 아직 없으면 그 달은 일별 파일로 채운다."""
    parts = [load_period(symbol, tf, m) for m in month_list]
    if daily_fallback_last and month_list and parts[-1] is None:
        parts += [load_period(symbol, tf, d, daily=True) for d in month_days(month_list[-1])]
    parts = [p for p in parts if p is not None and len(p)]
    if not parts:
        return pd.DataFrame(columns=OUT_COLS, index=pd.Index([], name="ts", dtype="int64"))
    df = pd.concat(parts)
    df = df[~df.index.duplicated()].sort_index()
    df.index.name = "ts"
    return df


def screen(symbols: list[str], tf: str, month: str, min_daily_qv: float, workers: int = 16) -> list[tuple[str, float]]:
    """month 월 파일이 있는(상장 유지) 종목 중 일평균 거래대금 ≥ min_daily_qv. 거래대금 내림차순 [(종목, 일평균)]."""
    ndays = pd.Period(month).days_in_month

    def one(s):
        df = load_period(s, tf, month)
        return s, (None if df is None or df.empty else df["quote_volume"].sum() / ndays)

    with ThreadPoolExecutor(workers) as pool:
        res = list(pool.map(one, symbols))
    keep = [(s, v) for s, v in res if v is not None and v >= min_daily_qv]
    return sorted(keep, key=lambda x: -x[1])


def load_many(symbols: list[str], tf: str, month_list: list[str], workers: int = 16) -> dict[str, pd.DataFrame]:
    """여러 종목을 병렬로 받는다 (캐시 사용)."""
    with ThreadPoolExecutor(workers) as pool:
        dfs = list(pool.map(lambda s: load_symbol(s, tf, month_list), symbols))
    return dict(zip(symbols, dfs))


def latest_month(tf: str = "4h", ref: str = "BTCUSDT", start: str = "2025-01", end: str | None = None) -> str:
    """ref 종목의 월 파일이 있는 가장 최근 달 (종목 선정 기준 달)."""
    end = end or pd.Timestamp.now("UTC").strftime("%Y-%m")
    for m in reversed(months(start, end)):
        if load_period(ref, tf, m) is not None:
            return m
    raise RuntimeError("월 파일을 찾지 못했습니다")


def base_of(symbol: str) -> str:
    for q in ("USDT", "USDC"):
        if symbol.endswith(q):
            return symbol[: -len(q)]
    return symbol


def is_tradfi(symbol: str) -> bool:
    return base_of(symbol) in TRADFI_BASES
