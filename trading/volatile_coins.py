"""변동성 상위 코인 5개 + BTC·ETH 에 MAGMA·RIVER 와 같은 분석(1부 사후 최적 + 2부 규칙 96조합) (회장 지시 2027-01-02).

  python3 -m trading.volatile_coins                     # 종목 자동 선정 + 분석, data/research/volatile_coins.json
  python3 -m trading.volatile_coins --symbols AAAUSDT BBBUSDT   # 종목 직접 지정(비교용 BTC·ETH 는 늘 붙는다)

magma_river.py 는 고치지 않고 그 함수(part1, part2, dist, oos_check)를 그대로 부른다.
같은 96조합 격자, 같은 비용(메이커 0.02%, 테이커 0.05%+슬리피지 5bp, 실제 펀딩), 같은 강제청산 가정,
1배·5배, 앞·뒤 절반 점검. 바뀌는 것은 종목 목록과 데이터 기간뿐이다.

종목 선정 기준 (결과 보기 전에 고정)
- 2026-11 월 파일 기준 일평균 거래대금 ≥ 500만 달러 (4시간 봉 quote_volume 합 / 30일)
- 상장 후 6개월 이상: 첫 거래 봉(거래량 > 0)이 2026-07-01 00:00 UTC 이전, 그리고 2026-12-31 20:00 봉까지 거래 중
- 코인만(주식·원자재 토큰 제외, archive.is_tradfi), USDT 무기한이 있으면 USDC 중복 제외
- MAGMA·RIVER(이미 분석), BTC·ETH(비교용으로 따로) 는 후보에서 뺀다
- 순위: 최근 6개월(2026-07-01 ~ 2026-12-31 UTC) 일봉 로그 수익률 표준편차 내림차순, 상위 5개
데이터 기간: 2025-12 ~ 2026-12 (그보다 늦게 상장했으면 상장 달부터). 처음 30일은 지표 준비 기간.
"""
from __future__ import annotations

import argparse
import json
from concurrent.futures import ProcessPoolExecutor

import numpy as np
import pandas as pd

from . import archive, research
from . import magma_river as mr
from .config import DATA_DIR

SCREEN_MONTH = "2026-11"
MIN_QV = 5_000_000
LIST_BEFORE = "2026-07-01"          # 이 시각 전에 첫 거래 봉 → 2026-12-31 기준 상장 6개월 이상
VOL_FROM, VOL_TO = "2026-07", "2026-12"
HIST_FROM = "2026-06"                # 상장 확인: 이 달부터 받아 첫 봉이 LIST_BEFORE 전이면 6개월 이상
DATA_FROM = "2025-12"
END_MONTH = mr.END_MONTH
TOP_K = 5
EXCLUDE = {"MAGMAUSDT", "RIVERUSDT", "BTCUSDT", "ETHUSDT", "BTCUSDC", "ETHUSDC"}
BENCH = ["BTCUSDT", "ETHUSDT"]
OUT = DATA_DIR / "research" / "volatile_coins.json"


def _ms(day: str) -> int:
    return int(pd.Timestamp(day, tz="UTC").value // 1_000_000)


# ---------------------------------------------------------------- 종목 선정

def daily_vol(d1: pd.DataFrame, t0: int, t1: int) -> tuple[float, int]:
    """[t0, t1) 일봉의 로그 수익률 표준편차와 일봉 수."""
    c = d1.close[(d1.index >= t0) & (d1.index < t1)]
    r = np.diff(np.log(c.to_numpy(float)))
    return (float(np.std(r, ddof=1)) if len(r) > 1 else float("nan")), len(c)


def eligible(df4h: pd.DataFrame, list_before_ms: int, last_bar_ms: int) -> bool:
    """상장 6개월 이상 + 마지막 봉까지 거래 중."""
    df = research.tradable(df4h)
    return bool(len(df)) and int(df.index[0]) < list_before_ms and int(df.index[-1]) >= last_bar_ms


def rank_candidates(frames: dict[str, pd.DataFrame], qv: dict[str, float], t0: int, t1: int,
                    list_before_ms: int, last_bar_ms: int) -> list[dict]:
    """자격 있는 종목을 일간 변동성 내림차순으로."""
    rows = []
    for s, df in frames.items():
        if not eligible(df, list_before_ms, last_bar_ms):
            continue
        d1 = research.daily(research.tradable(df))
        v, nd = daily_vol(d1, t0, t1)
        if not np.isfinite(v):
            continue
        first = int(research.tradable(df).index[0])
        rows.append({"symbol": s, "daily_vol_pct": round(v * 100, 2), "vol_days": nd,
                     "qv_2026_11_musd": round(qv[s] / 1e6, 2), "first_bar_since_hist": mr._d(first)})
    return sorted(rows, key=lambda r: -r["daily_vol_pct"])


def select(k: int = TOP_K) -> dict:
    syms = archive.list_symbols()
    keep = research.dedupe_usdc(archive.screen(syms, "4h", SCREEN_MONTH, MIN_QV))
    n_qv = len(keep)
    coins = [(s, v) for s, v in keep if not archive.is_tradfi(s)]
    cand = [(s, v) for s, v in coins if s not in EXCLUDE]
    frames = archive.load_many([s for s, _ in cand], "4h", archive.months(HIST_FROM, END_MONTH))
    t0, _ = research.period_ms(VOL_FROM, VOL_FROM)
    _, t1 = research.period_ms(VOL_TO, VOL_TO)
    ranked = rank_candidates(frames, dict(cand), t0, t1, _ms(LIST_BEFORE), t1 - mr.H4_MS)
    return {"listed_um_perps": len(syms), "qv_ge_5m": n_qv, "qv_ge_5m_coins": len(coins),
            "candidates_after_exclude": len(cand), "eligible": len(ranked), "ranked": ranked,
            "picked": [r["symbol"] for r in ranked[:k]]}


# ---------------------------------------------------------------- 분석 (magma_river 재사용)

def first_month(sym: str) -> str:
    """DATA_FROM 과 상장 달 중 늦은 달."""
    for m in archive.months(DATA_FROM, END_MONTH):
        if archive.load_period(sym, "4h", m) is not None:
            return m
    return DATA_FROM


def load(sym: str, start_month: str):
    ms = archive.months(start_month, END_MONTH)
    df = research.tradable(archive.load_symbol(sym, "4h", ms))
    fund_raw, _, miss = research.load_funding(sym, ms)
    return df, research.daily(df), research.to_portfolio_funding({sym: fund_raw}), miss


def analyze(sym: str) -> dict:
    """magma_river.main 의 종목 하나 분량과 같은 구조."""
    start = first_month(sym)
    df, d1, fund, miss = load(sym, start)
    p1 = mr.part1(sym, df, fund)
    p2 = mr.part2(sym, df, d1, fund)
    rows = p2["rows"]
    return {"data_from": start, "funding_missing_months": miss, "part1": p1, "part2": p2,
            "dist": {k: mr.dist(rows, k) for k in ("full_1x", "full_5x", "h1_1x", "h2_1x")},
            "oos_1x": mr.oos_check(rows, 1), "oos_5x": mr.oos_check(rows, 5)}


# ---------------------------------------------------------------- 종목 간 공통 상위

def _ret(r: dict, key: str) -> float:
    return r[key].get("total_return_pct") or 0.0


def ranks(rows: list[dict], key: str = "full_1x") -> dict[str, int]:
    """조합 이름 → 순위(1 = 수익 최고). 같은 값은 먼저 나온 조합이 앞."""
    order = sorted(rows, key=lambda r: -_ret(r, key))
    return {r["label"]: i + 1 for i, r in enumerate(order)}


def common_top(per_sym: dict[str, list[dict]], key: str = "full_1x", top: int = 10) -> list[dict]:
    """조합마다: 상위 top 안에 든 종목 수, 수익 난 종목 수, 평균 순위, 수익 중앙값. 상위 횟수·평균 순위 순."""
    rk = {s: ranks(rows, key) for s, rows in per_sym.items()}
    ret = {s: {r["label"]: _ret(r, key) for r in rows} for s, rows in per_sym.items()}
    labels = list(next(iter(rk.values())))
    out = []
    for lb in labels:
        rr = [rk[s][lb] for s in rk]
        vv = [ret[s][lb] for s in ret]
        out.append({"label": lb, "in_top": sum(x <= top for x in rr), "profitable": sum(v > 0 for v in vv),
                    "mean_rank": round(float(np.mean(rr)), 1), "median_ret_pct": round(float(np.median(vv)), 2),
                    "ranks": dict(zip(rk, rr))})
    return sorted(out, key=lambda x: (-x["in_top"], x["mean_rank"]))


# ---------------------------------------------------------------- 실행

def _print(sym: str, o: dict) -> None:
    p1, rows = o["part1"], o["part2"]["rows"]
    s = p1["summary"]
    print(f"== {sym} 데이터 {o['data_from']}~ 4h {s['bars_4h']}봉 스윙 {len(s['swings'])}개 펀딩 빠진 달 "
          f"{o['funding_missing_months']} 평가 {o['part2']['start']}~{o['part2']['end']}")
    for side in ("long", "short"):
        for r in p1[side][:3]:
            print(f"  {side} {r['swing_from']}→{r['swing_to']} 1x {r['ret_1x_pct']}% 5x {r['ret_5x_pct']}%")
    top = sorted(rows, key=lambda r: -_ret(r, "full_1x"))[:3]
    for r in top:
        print(f"  {r['label']:32s} 1x {r['full_1x']['total_return_pct']} | 5x {r['full_5x']['total_return_pct']}")
    print("  분포1x", o["dist"]["full_1x"], "앞→뒤", o["oos_1x"]["top_h2_profitable"], "/", o["oos_1x"]["top_n"])


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--symbols", nargs="*")
    ap.add_argument("--workers", type=int, default=7)
    a = ap.parse_args(argv)
    if a.symbols:
        sel = {"picked": a.symbols, "manual": True}
    else:
        sel = select()
        print(f"선정: 500만$ 이상 {sel['qv_ge_5m']}개(코인 {sel['qv_ge_5m_coins']}), 자격 {sel['eligible']}개 → "
              f"{sel['picked']}")
        for r in sel["ranked"][:15]:
            print("  ", r)
    syms = list(sel["picked"]) + [b for b in BENCH if b not in sel["picked"]]
    with ProcessPoolExecutor(a.workers) as pool:
        res = dict(zip(syms, pool.map(analyze, syms)))
    for s in syms:
        _print(s, res[s])
    per = {s: res[s]["part2"]["rows"] for s in syms}
    vol5 = {s: per[s] for s in sel["picked"]}
    out = {"selection": sel, "symbols": syms, "results": res,
           "common_all_1x": common_top(per, "full_1x"), "common_vol5_1x": common_top(vol5, "full_1x"),
           "common_all_5x": common_top(per, "full_5x"), "common_vol5_h2_1x": common_top(vol5, "h2_1x")}
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps(out, ensure_ascii=False, indent=1, default=float))
    print("저장:", OUT)
    return out


if __name__ == "__main__":
    main()
