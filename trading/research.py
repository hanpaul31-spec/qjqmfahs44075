"""전략 연구용 백테스트 (학습/검증 분리, 격자, 펀딩비 반영).

규칙은 company/strategies/검증규칙.md 에 고정돼 있다. 기존 backtest.py·archive.py 는 고치지 않고 가져다 쓴다.

  python3 -m trading.research grid <전략> --phase train            # 학습 기간 격자 전부
  python3 -m trading.research eval <전략> --phase valid --params '{"k": 3}' [--neighbors]
                                                                   # 고정한 값(과 주변 값) 1회 실행
  python3 -m trading.research portfolio <전략> --phase valid --params '{"k": 3}' [--seeds 10] [--exclude RAVEUSDT]
                                                                   # 같은 데이터·종목으로 한 계좌 포트폴리오 백테스트
                                                                   # (config/risk_profiles.yaml 프로필 전부, portfolio.py)

결과는 data/research/<전략>_<phase>.json 에 저장(git 제외 폴더).
종목별 독립 시뮬레이션이며 포트폴리오 한도는 반영하지 않는다.
"""
from __future__ import annotations

import argparse
import itertools
import json
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, replace

import numpy as np
import pandas as pd

from . import archive
from .backtest import Trade, _close, report, summarize
from .config import DATA_DIR, load_config
from .strategies import REGISTRY

DAY_MS = 86_400_000
H4_MS = 4 * 3_600_000

PHASES = {   # 종목 선정 달, 지표 준비 시작 달, 평가 시작·끝 달
    "train": {"screen": "2024-12", "warm": "2024-07", "start": "2025-01", "end": "2025-12"},
    "valid": {"screen": "2025-12", "warm": "2025-07", "start": "2026-01", "end": "2026-12"},
}

# 격자 (검증규칙.md 7절과 같아야 한다). 값 순서가 '한 칸'의 기준.
GRIDS = {
    "daily_trend": {"breakout_days": [20, 35, 55, 80], "k": [2.0, 3.0, 4.0, 5.0]},
    "xs_momentum": {"lookback_days": [7, 14, 28, 56], "top_n": [3, 5, 10]},
    "squeeze_breakout": {"q": [0.10, 0.20, 0.30], "k": [2.0, 3.0, 4.0, 5.0]},
    "funding_reversal": {"x": [0.0003, 0.0005, 0.0010], "k": [2.0, 3.0], "confirm": [0, 1]},
    # 검증규칙 변경 기록 4 (공격 전략 연구, 결과 보기 전 고정)
    "volume_surge": {"vol_mult": [3.0, 5.0, 8.0], "k": [2.0, 3.0, 4.0]},
    "listing_momentum": {"range_bars": [6, 12, 18], "k": [2.0, 3.0, 4.0]},
}
TIMEFRAME = {"daily_trend": "1d", "xs_momentum": "1d", "squeeze_breakout": "4h", "funding_reversal": "4h",
             "volume_surge": "4h", "listing_momentum": "4h"}
AGGR_MIN_QV = 5_000_000    # 회장 결정: 일 거래대금 500만 달러 (volume_surge 종목 선정)
MAX_COMBOS = 20


@dataclass
class RTrade(Trade):
    r_nofund: float = 0.0   # 수수료·슬리피지만 반영한 R
    fund_r: float = 0.0     # 펀딩비 R (양수 = 받음)
    cost_r: float = 0.0     # 수수료·슬리피지 R (양수 = 비용)


# ───────────── 데이터 ─────────────

def period_ms(month_start: str, month_end: str) -> tuple[int, int]:
    """[시작, 끝) 밀리초. 끝은 month_end 다음 달 1일."""
    a = pd.Period(month_start, "M").start_time
    b = (pd.Period(month_end, "M") + 1).start_time
    return int(a.value // 1_000_000), int(b.value // 1_000_000)


def daily(df4h: pd.DataFrame) -> pd.DataFrame:
    """4시간 봉 → UTC 일봉. 4시간 봉 6개가 다 있는 날만."""
    if df4h.empty:
        return df4h.copy()
    day = (df4h.index.values // DAY_MS) * DAY_MS
    g = df4h.groupby(day)
    out = pd.DataFrame({"open": g["open"].first(), "high": g["high"].max(), "low": g["low"].min(),
                        "close": g["close"].last(), "volume": g["volume"].sum(),
                        "quote_volume": g["quote_volume"].sum()})
    out = out[g.size() == 6]
    out.index = out.index.astype("int64")
    out.index.name = "ts"
    return out


def tradable(df: pd.DataFrame) -> pd.DataFrame:
    """거래량 0 인 봉(거래 정지·상장폐지 뒤 가격만 이어지는 봉)은 버린다. 검증규칙 변경 기록 1 참고."""
    return df[df["volume"] > 0]


def dedupe_usdc(keep: list[tuple[str, float]]) -> list[tuple[str, float]]:
    bases_usdt = {archive.base_of(s) for s, _ in keep if s.endswith("USDT")}
    return [(s, v) for s, v in keep if not (s.endswith("USDC") and archive.base_of(s) in bases_usdt)]


def universe(phase: str, cfg: dict) -> list[tuple[str, float]]:
    u = cfg["universe"]
    syms = [s for s in archive.list_symbols(cfg["exchange"]["quotes"]) if s not in set(u.get("exclude", []))]
    keep = archive.screen(syms, "4h", PHASES[phase]["screen"], u["min_quote_volume_24h"])
    return dedupe_usdc(keep)


def listing_universe(phase: str, cfg: dict) -> list[tuple[str, float]]:
    """신규 상장 종목: 지표 준비 시작 달 첫날 + 1일 뒤 ~ 평가 끝 사이에 첫 봉(거래량 > 0)이 생긴 종목.
    USDT 무기한이 있는(있었던) 기초자산의 USDC 는 뺀다(새 코인이 아니라 새 증거금 통화라서). → [(종목, 0.0)]"""
    p = PHASES[phase]
    u = cfg["universe"]
    syms = [s for s in archive.list_symbols(cfg["exchange"]["quotes"]) if s not in set(u.get("exclude", []))]
    usdt_bases = {archive.base_of(s) for s in syms if s.endswith("USDT")}
    syms = [s for s in syms if not (s.endswith("USDC") and archive.base_of(s) in usdt_bases)]
    warm_ms, end_ms = period_ms(p["warm"], p["end"])
    data = archive.load_many(syms, "4h", archive.months(p["warm"], p["end"]))
    out = []
    for s, df in data.items():
        df = tradable(df)
        if len(df) and warm_ms + DAY_MS <= int(df.index[0]) < end_ms:
            out.append((s, 0.0))
    return sorted(out)


def universe_for(name: str, phase: str, cfg: dict) -> list[tuple[str, float]]:
    """전략별 종목 선정. 기본은 검증규칙 2절(2천만 달러). 변경 기록 4의 두 전략만 다르다."""
    if name == "listing_momentum":
        return listing_universe(phase, cfg)
    if name == "volume_surge":
        cfg = cfg | {"universe": cfg["universe"] | {"min_quote_volume_24h": AGGR_MIN_QV}}
    return universe(phase, cfg)


def _funding_file(symbol: str, month: str):
    name = f"{symbol}-fundingRate-{month}.zip"
    from urllib.parse import quote
    url = f"{archive.BASE}/{archive.PREFIX}/monthly/fundingRate/{quote(symbol)}/{quote(name)}"
    return url, archive.CACHE / "funding" / symbol / name


def parse_funding(raw: bytes) -> pd.Series:
    """fundingRate zip → 8시간 환산 펀딩률 Series (인덱스 calc_time ms). 정산 주기 열이 없으면 8시간으로 본다."""
    import io
    import zipfile
    with zipfile.ZipFile(io.BytesIO(raw)) as z:
        text = z.read(next(n for n in z.namelist() if n.endswith(".csv"))).decode()
    first = text.split("\n", 1)[0]
    df = pd.read_csv(io.StringIO(text), header=0 if not first[:1].isdigit() else None)
    if first[:1].isdigit():
        df.columns = ["calc_time", "funding_interval_hours", "last_funding_rate"][: len(df.columns)]
    hours = df["funding_interval_hours"].astype(float) if "funding_interval_hours" in df else 8.0
    s = pd.Series((df["last_funding_rate"].astype(float) * 8.0 / hours).values,
                  index=df["calc_time"].astype("int64").values, name="rate8h")
    return s[~s.index.duplicated()].sort_index()


def parse_funding_raw(raw: bytes) -> pd.Series:
    """정산 1회당 실제 펀딩률(환산 없음). 손익 계산용."""
    import io
    import zipfile
    with zipfile.ZipFile(io.BytesIO(raw)) as z:
        text = z.read(next(n for n in z.namelist() if n.endswith(".csv"))).decode()
    first = text.split("\n", 1)[0]
    df = pd.read_csv(io.StringIO(text), header=0 if not first[:1].isdigit() else None)
    if first[:1].isdigit():
        df.columns = ["calc_time", "funding_interval_hours", "last_funding_rate"][: len(df.columns)]
    s = pd.Series(df["last_funding_rate"].astype(float).values, index=df["calc_time"].astype("int64").values)
    return s[~s.index.duplicated()].sort_index()


def _funding_raw_bytes(symbol: str, month: str) -> bytes | None:
    url, path = _funding_file(symbol, month)
    miss = path.with_suffix(".missing")
    if path.exists():
        return path.read_bytes()
    if miss.exists():
        return None
    raw = archive._get(url)
    path.parent.mkdir(parents=True, exist_ok=True)
    if raw is None:
        miss.touch()
        return None
    path.write_bytes(raw)
    return raw


def load_funding(symbol: str, month_list: list[str]) -> tuple[pd.Series, pd.Series, int]:
    """(정산 1회 펀딩률, 8시간 환산 펀딩률, 빠진 달 수)."""
    raws = [_funding_raw_bytes(symbol, m) for m in month_list]
    missing = sum(r is None for r in raws)
    raws = [r for r in raws if r is not None]
    if not raws:
        e = pd.Series(dtype=float, index=pd.Index([], dtype="int64"))
        return e, e, missing
    a = pd.concat([parse_funding_raw(r) for r in raws])
    b = pd.concat([parse_funding(r) for r in raws])
    return a[~a.index.duplicated()].sort_index(), b[~b.index.duplicated()].sort_index(), missing


def attach_funding(df: pd.DataFrame, rate8h: pd.Series, bar_ms: int, n: int = 3) -> pd.DataFrame:
    """봉 마감 시각(ts + bar_ms)까지 정산된 최근 n회 펀딩률(8시간 환산) 평균을 'funding8h' 열로 붙인다."""
    out = df.copy()
    if rate8h.empty:
        out["funding8h"] = np.nan
        return out
    avg = rate8h.rolling(n).mean().values
    close_ts = out.index.values + bar_ms
    idx = np.searchsorted(rate8h.index.values, close_ts, side="right") - 1
    vals = np.where(idx >= 0, avg[np.clip(idx, 0, None)], np.nan)
    out["funding8h"] = vals
    return out


def funding_r(side: str, entry: float, risk: float, t0: int, t1: int, fund: pd.Series) -> float:
    """보유 중(t0 ≤ 정산 < t1) 펀딩 손익을 R 로. 롱은 양수 펀딩에 낸다."""
    if fund is None or fund.empty or risk <= 0:
        return 0.0
    v = fund.values[(fund.index.values >= t0) & (fund.index.values < t1)]
    sgn = 1 if side == "long" else -1
    return float(-sgn * v.sum() * entry / risk)


# ───────────── 시뮬레이션 ─────────────

def _make_trade(symbol, pos, exit_ts, px, why, fee, slip, fund) -> RTrade:
    t = _close(symbol, pos, exit_ts, px, why, fee, slip)
    risk = abs(pos["entry"] - pos["stop"])
    sgn = 1 if pos["side"] == "long" else -1
    gross = sgn * (px - pos["entry"]) / risk
    fr = funding_r(pos["side"], pos["entry"], risk, int(pos["ts"]), int(exit_ts), fund)
    return RTrade(t.symbol, t.side, t.entry_ts, t.exit_ts, t.entry, t.exit, t.stop, t.r + fr, t.why,
                  r_nofund=t.r, fund_r=fr, cost_r=gross - t.r)


def _check_exit(pos, o, h, l):
    """이번 봉에서 청산되면 (가격, 사유, 시가체결여부)."""
    st, tp = pos["cur_stop"], pos["tp"]
    if pos["side"] == "long":
        if o <= st:
            return o, "손절(갭)", True
        if tp is not None and o >= tp:
            return o, "익절(갭)", True
        if l <= st:
            return st, "손절" if st <= pos["stop"] + 1e-12 else "트레일링", False
        if tp is not None and h >= tp:
            return tp, "익절", False
    else:
        if o >= st:
            return o, "손절(갭)", True
        if tp is not None and o <= tp:
            return o, "익절(갭)", True
        if h >= st:
            return st, "손절" if st >= pos["stop"] - 1e-12 else "트레일링", False
        if tp is not None and l <= tp:
            return tp, "익절", False
    return None


def simulate(df: pd.DataFrame, strat, symbol: str, start_ms: int, end_ms: int, bar_ms: int,
             fee: float, slip_bps: float, fund: pd.Series | None = None) -> list[RTrade]:
    """종목 하나. df 는 지표 준비 봉 포함, end_ms 이전 봉만 쓴다. 진입이 [start_ms, end_ms) 인 거래만 만든다."""
    df = df[df.index < end_ms]
    if len(df) <= strat.warmup + 1:
        return []
    d = strat.prepare(df)
    rows = list(d.itertuples())
    ts = d.index.values
    o, h, l, c = (d[k].values for k in ("open", "high", "low", "close"))
    slip = slip_bps / 10000
    trades, pos = [], None
    for i in range(len(d)):
        if pos is not None and i > pos["i"] - 1:
            hit = _check_exit(pos, o[i], h[i], l[i])
            if hit:
                px, why, at_open = hit
                trades.append(_make_trade(symbol, pos, ts[i] if at_open else ts[i] + bar_ms, px, why, fee, slip, fund))
                pos = None
            elif strat.trailing:
                pos["best"] = max(pos["best"], h[i]) if pos["side"] == "long" else min(pos["best"], l[i])
                new = strat.trail_stop(rows[i], pos["side"], pos["cur_stop"], pos["best"])
                if new == new:   # NaN 아님
                    pos["cur_stop"] = max(pos["cur_stop"], new) if pos["side"] == "long" else min(pos["cur_stop"], new)
        if pos is None and i >= strat.warmup and i + 1 < len(d) and start_ms <= ts[i + 1] < end_ms:
            sig = strat.signal_from_row(rows[i])
            if sig:
                entry = o[i + 1]
                shift = entry - sig.entry
                stop = sig.stop + shift
                if entry > 0 and 0 < abs(entry - stop) <= 0.5 * entry:
                    pos = {"side": sig.side, "entry": entry, "stop": stop, "cur_stop": stop,
                           "tp": None if sig.take_profit is None else sig.take_profit + shift,
                           "ts": int(ts[i + 1]), "i": i + 1, "best": entry}
    if pos is not None:
        trades.append(_make_trade(symbol, pos, int(ts[-1]) + bar_ms, c[-1], "기간 종료", fee, slip, fund))
    return trades


def simulate_xs(frames: dict[str, pd.DataFrame], strat, start_ms: int, end_ms: int,
                fee: float, slip_bps: float, funds: dict[str, pd.Series]) -> list[RTrade]:
    """횡단면 모멘텀: 일봉 여러 종목을 함께 본다. 매주 월요일 시가에 리밸런싱."""
    slip = slip_bps / 10000
    prep = {s: strat.prepare(df[df.index < end_ms]) for s, df in frames.items() if len(df) > strat.warmup}
    panel = {k: pd.DataFrame({s: d[k] for s, d in prep.items()}).sort_index() for k in
             ("open", "high", "low", "close", "atr", "score")}
    days = panel["close"].index.values
    nbar = pd.DataFrame({s: pd.Series(np.arange(len(d)), index=d.index) for s, d in prep.items()}).reindex(days)
    pos: dict[str, dict] = {}
    trades = []
    last_seen: dict[str, tuple[int, float]] = {}

    for j, t in enumerate(days):
        O, H, L, C = (panel[k].loc[t] for k in ("open", "high", "low", "close"))
        # 1) 리밸런싱: 오늘이 월요일이면 어제(일요일) 마감 기준 순위로 교체
        weekday = pd.Timestamp(int(t), unit="ms").weekday()
        if weekday == 0 and j > 0 and start_ms <= t < end_ms:
            prev = days[j - 1]
            ok = (nbar.loc[prev] >= strat.warmup) & panel["open"].loc[t].notna()
            scores = panel["score"].loc[prev][ok].to_dict()
            target = strat.rank(scores)
            for s in list(pos):
                if target.get(s) != pos[s]["side"] and not np.isnan(O.get(s, np.nan)):
                    trades.append(_make_trade(s, pos[s], int(t), O[s], "리밸런싱", fee, slip, funds.get(s)))
                    del pos[s]
            for s, side in target.items():
                if s in pos:
                    continue
                row = prep[s].loc[prev]
                sig = strat.signal_from_row(row, side)
                if not sig:
                    continue
                entry = O[s]
                stop = sig.stop + (entry - sig.entry)
                if entry > 0 and 0 < abs(entry - stop) <= 0.5 * entry:
                    pos[s] = {"side": side, "entry": entry, "stop": stop, "cur_stop": stop, "tp": None,
                              "ts": int(t), "i": 0, "best": entry}
        # 2) 손절 점검 (오늘 봉)
        for s in list(pos):
            if np.isnan(O.get(s, np.nan)):
                continue
            hit = _check_exit(pos[s], O[s], H[s], L[s])
            if hit:
                px, why, at_open = hit
                trades.append(_make_trade(s, pos[s], int(t) if at_open else int(t) + DAY_MS, px, why, fee, slip,
                                          funds.get(s)))
                del pos[s]
        for s in pos:
            if not np.isnan(C.get(s, np.nan)):
                last_seen[s] = (int(t), float(C[s]))
    for s, p in pos.items():
        lt, lc = last_seen.get(s, (p["ts"], p["entry"]))
        trades.append(_make_trade(s, p, lt + DAY_MS, lc, "기간 종료", fee, slip, funds.get(s)))
    return trades


# ───────────── 실행 ─────────────

def combos(name: str) -> list[dict]:
    g = GRIDS[name]
    keys = list(g)
    out = [dict(zip(keys, v)) for v in itertools.product(*(g[k] for k in keys))]
    assert len(out) <= MAX_COMBOS, "격자 20조합 초과"
    return out


def neighbors(name: str, params: dict) -> list[dict]:
    g, out = GRIDS[name], []
    for k, vals in g.items():
        i = vals.index(params[k])
        for j in (i - 1, i + 1):
            if 0 <= j < len(vals):
                out.append(params | {k: vals[j]})
    return out


def load_phase(name: str, phase: str, cfg: dict):
    """(종목 목록, 봉 dict, 펀딩(1회) dict, 펀딩(8h) dict, 빠진 펀딩 달 수, 시작ms, 끝ms, 봉ms)."""
    p = PHASES[phase]
    keep = universe_for(name, phase, cfg)
    syms = [s for s, _ in keep]
    data = {s: tradable(df) for s, df in archive.load_many(syms, "4h", archive.months(p["warm"], p["end"])).items()}
    tf = TIMEFRAME[name]
    bar_ms = DAY_MS if tf == "1d" else H4_MS
    frames = {s: (daily(df) if tf == "1d" else df) for s, df in data.items()}
    fmonths = archive.months(p["warm"], p["end"])
    with ThreadPoolExecutor(16) as pool:
        fl = list(pool.map(lambda s: load_funding(s, fmonths), syms))
    fund = {s: f[0] for s, f in zip(syms, fl)}
    fund8 = {s: f[1] for s, f in zip(syms, fl)}
    start_ms, end_ms = period_ms(p["start"], p["end"])
    miss = sum(f[2] for f in fl)
    if name == "funding_reversal":
        frames = {s: attach_funding(df, fund8[s], bar_ms) for s, df in frames.items()}
    return keep, frames, fund, miss, start_ms, end_ms, bar_ms


def run_one(name, params, frames, fund, start_ms, end_ms, bar_ms, fee, slip) -> list[RTrade]:
    strat = REGISTRY[name](**params)
    if name == "xs_momentum":
        return simulate_xs(frames, strat, start_ms, end_ms, fee, slip, fund)
    out = []
    for s, df in frames.items():
        out += simulate(df, strat, s, start_ms, end_ms, bar_ms, fee, slip, fund.get(s))
    return out


def stats(trades: list[RTrade]) -> dict:
    """전 비용(펀딩 포함) 요약 + 펀딩 제외 요약 + 비용 분해."""
    if not trades:
        return {"trades": 0}
    s = summarize(trades) | {"symbols": len({t.symbol for t in trades})}
    nf = summarize([replace(t, r=t.r_nofund) for t in trades])
    s["nofund"] = {k: nf[k] for k in ("avg_r", "profit_factor", "total_r")}
    s["avg_cost_r"] = round(float(np.mean([t.cost_r for t in trades])), 4)
    s["avg_fund_r"] = round(float(np.mean([t.fund_r for t in trades])), 4)
    s["avg_hold_days"] = round(float(np.mean([(t.exit_ts - t.entry_ts) / DAY_MS for t in trades])), 2)
    return s


def pick_best(rows: list[dict]) -> dict:
    """검증규칙 5절: 학습 100회 이상 중 평균R 최대, 동률이면 PF. 없으면 거래 수 최대."""
    ok = [r for r in rows if r["stats"].get("trades", 0) >= 100]
    if ok:
        return max(ok, key=lambda r: (r["stats"]["avg_r"], r["stats"]["profit_factor"]))
    return max(rows, key=lambda r: r["stats"].get("trades", 0))


def _save(name, phase, obj):
    d = DATA_DIR / "research"
    d.mkdir(parents=True, exist_ok=True)
    (d / f"{name}_{phase}.json").write_text(json.dumps(obj, ensure_ascii=False, indent=1, default=str))


def to_portfolio_funding(fund: dict[str, pd.Series]) -> dict[str, tuple[np.ndarray, np.ndarray]]:
    """research 펀딩(정산 1회 비율, 인덱스 calc_time ms) → portfolio 형식(분 단위 반올림 시각 배열, 비율 배열)."""
    out = {}
    for s, f in fund.items():
        if f is None or f.empty:
            continue
        t = (f.index.values.astype(np.int64) + 30_000) // 60_000 * 60_000
        keep = ~pd.Index(t).duplicated()
        out[s] = (t[keep], f.values.astype(float)[keep])
    return out


def portfolio_runs(mk, profiles: dict, sim: dict, fee: float, slip: float, funding: dict, min_qv: float,
                   capital: float = 10_000.0, seeds: int = 10) -> dict:
    """프로필마다 기본 순서(24h 거래대금 순) 1회 + 무작위 순서 seeds 회. → {키: {"base": Result, "random": [metrics]}}"""
    from . import portfolio as pf
    out = {}
    for key, rc in profiles.items():
        kw = dict(capital=capital, fee=fee, slip_bps=slip, funding=funding, min_qv_24h=min_qv,
                  same_side_risk=sim.get("same_side_risk_limit"), mmr=sim.get("maintenance_margin_rate", 0.01),
                  min_notional=sim.get("min_notional", 5.0))
        base = pf.simulate(mk, rc, **kw)
        rnd = [pf.metrics(pf.simulate(mk, rc, **kw, order_seed=k)) for k in range(seeds)]
        out[key] = {"base": base, "random": rnd}
    return out


def _spread(ms: list[dict], k: str) -> dict:
    v = [m[k] for m in ms]
    return {"median": round(float(np.median(v)), 2), "min": round(float(min(v)), 2), "max": round(float(max(v)), 2)}


def portfolio_main(a, cfg):
    from . import portfolio as pf
    bt = cfg["backtest"]
    fee, slip = bt["taker_fee"], bt["slippage_bps"]
    params = json.loads(a.params) if a.params else {}
    keep, frames, fund, miss, s_ms, e_ms, bar_ms = load_phase(a.name, a.phase, cfg)
    frames = {s: df[df.index < e_ms] for s, df in frames.items()}
    funding = to_portfolio_funding(fund)
    strat = REGISTRY[a.name](**params)
    profiles, sim = pf.load_profiles(cfg["risk"])
    excl = [x for x in (a.exclude or "").split(",") if x]
    variants = {"all": frames}
    if excl:
        variants["excl_" + "_".join(excl)] = {s: df for s, df in frames.items() if s not in excl}
    min_qv = 0.0 if a.no_qv_filter else cfg["universe"]["min_quote_volume_24h"]
    print(f"[{a.name} / {a.phase} / 포트폴리오] 종목 {len(keep)}개, 펀딩 파일 빠진 달 {miss}개, 파라미터 {params}, "
          f"24h 거래대금 필터 {min_qv:,.0f}, 무작위 {a.seeds}회")
    out = {"name": a.name, "phase": a.phase, "params": params, "universe": len(keep), "funding_missing_months": miss,
           "min_qv_24h": min_qv, "seeds": a.seeds, "variants": {}}
    tag = f"{a.name}_{a.phase}" + ("_noqv" if a.no_qv_filter else "")
    for vname, fr in variants.items():
        mk = pf.prepare_market(fr, strat, bar_ms, start_ms=s_ms)
        runs = portfolio_runs(mk, profiles, sim, fee, slip, funding, min_qv, seeds=a.seeds)
        vo = {}
        for key, r in runs.items():
            m = pf.metrics(r["base"])
            rnd = r["random"]
            top = sorted(r["base"].trades, key=lambda t: -t.pnl)[:3]
            vo[key] = {"label": profiles[key].get("label", key), "base": m,
                       "random": {k: _spread(rnd, k) for k in ("final_equity", "cagr_pct", "max_dd_pct", "trades")}
                       | {"halted": [x["halted"] for x in rnd]},
                       "top_trades": [{"symbol": t.symbol, "side": t.side, "pnl": round(t.pnl, 2), "r": round(t.r, 2),
                                       "entry": str(pd.Timestamp(t.entry_ts, unit="ms").date()), "why": t.why} for t in top],
                       "monthly": pf.monthly_returns(r["base"]).round(2).to_dict(orient="index")}
            print(f"\n=== {vname} / {vo[key]['label']} ({key}) ===")
            print(json.dumps(vo[key], ensure_ascii=False, indent=1, default=str))
            if vname == "all":
                d = DATA_DIR / "research"
                d.mkdir(parents=True, exist_ok=True)
                pf.trades_frame(r["base"]).to_csv(d / f"{tag}_portfolio_{key}_trades.csv", index=False)
                r["base"].curve.assign(time=pd.to_datetime(r["base"].curve.ts, unit="ms")).to_csv(
                    d / f"{tag}_portfolio_{key}_equity.csv", index=False)
        out["variants"][vname] = vo
    _save(a.name, a.phase + ("_noqv" if a.no_qv_filter else "") + "_portfolio", out)


def main(argv=None):
    ap = argparse.ArgumentParser(prog="trading.research")
    ap.add_argument("cmd", choices=["grid", "eval", "universe", "portfolio"])
    ap.add_argument("name", nargs="?", choices=list(GRIDS))
    ap.add_argument("--phase", choices=list(PHASES), default="train")
    ap.add_argument("--params", default=None, help='고정 파라미터 JSON, 예: {"k": 3}')
    ap.add_argument("--neighbors", action="store_true", help="주변 값도 함께 실행")
    ap.add_argument("--seeds", type=int, default=10, help="portfolio: 신호 순서 무작위 점검 횟수")
    ap.add_argument("--exclude", default=None, help="portfolio: 뺀 결과도 함께 낼 종목(쉼표)")
    ap.add_argument("--no-qv-filter", action="store_true", help="portfolio: 진입 때 24h 거래대금 필터 끔(참고용)")
    a = ap.parse_args(argv)
    cfg = load_config()
    if a.cmd == "portfolio":
        return portfolio_main(a, cfg)
    bt = cfg["backtest"]
    fee, slip = bt["taker_fee"], bt["slippage_bps"]

    if a.cmd == "universe":
        for ph in PHASES:
            keep = universe(ph, cfg)
            tf = sum(archive.is_tradfi(s) for s, _ in keep)
            print(f"{ph}: 선정 달 {PHASES[ph]['screen']} → {len(keep)}개 (TradFi {tf}개, USDC 중복 제외 후)")
        return

    keep, frames, fund, miss, s_ms, e_ms, bar_ms = load_phase(a.name, a.phase, cfg)
    print(f"[{a.name} / {a.phase}] 종목 {len(keep)}개, 펀딩 파일 빠진 달 {miss}개")
    if a.cmd == "grid":
        sets = combos(a.name)
    else:
        base = json.loads(a.params)
        sets = [base] + (neighbors(a.name, base) if a.neighbors else [])
    rows = []
    for i, p in enumerate(sets):
        tr = run_one(a.name, p, frames, fund, s_ms, e_ms, bar_ms, fee, slip)
        st = stats(tr)
        row = {"params": p, "role": "grid" if a.cmd == "grid" else ("best" if i == 0 else "neighbor"), "stats": st}
        if a.cmd == "eval" and i == 0 and tr:
            grp = lambda s: "TradFi" if archive.is_tradfi(s) else "코인"
            rep = report(tr, grp, cfg["risk"]["risk_per_trade"] * 100)
            row["report"] = {k: rep[k] for k in ("앞절반", "뒤절반", "절반기준일", "롱", "숏", "종목상위5", "종목하위5")
                             if k in rep} | {k: v for k, v in rep.items() if k.startswith("그룹:")}
            why = pd.Series([t.why for t in tr]).value_counts().to_dict()
            row["exit_reasons"] = why
        rows.append(row)
        print(json.dumps({"params": p, **{k: st.get(k) for k in ("trades", "symbols", "win_rate", "avg_r",
              "profit_factor", "max_dd_r", "total_r", "avg_cost_r", "avg_fund_r", "avg_hold_days")},
              "nofund": st.get("nofund")}, ensure_ascii=False))
    out = {"name": a.name, "phase": a.phase, "universe": len(keep), "funding_missing_months": miss, "rows": rows}
    if a.cmd == "grid":
        out["best"] = pick_best(rows)["params"]
        print("학습 최적값(규칙 5절):", out["best"])
    if a.cmd == "eval" and rows and rows[0].get("report"):
        print(json.dumps({k: rows[0][k] for k in ("report", "exit_reasons")}, ensure_ascii=False, indent=1, default=str))
    _save(a.name, a.phase + ("" if a.cmd == "grid" else "_eval"), out)


if __name__ == "__main__":
    main()
