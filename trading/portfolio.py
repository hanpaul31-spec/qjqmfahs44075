"""포트폴리오 백테스트: 모든 종목의 봉을 시간 순서로 합쳐 **한 계좌(달러)** 로 시뮬레이션한다.

backtest.py 는 종목마다 따로 R 단위로 계산한다. 여기서는 실전 운용(executor.run_once)과 같은 규칙으로
자산·증거금·동시 포지션 한도·하루 손실·최대 낙폭 중단을 한 계좌 안에서 함께 지킨다.

규칙 (실전과 같게)
- 신호는 봉 마감 기준, 진입은 그 종목의 다음 봉 시가(시장가 + 슬리피지).
- 포지션 크기: risk.size_position(그 시점 자산, 신호 기준가, 손절가, 한도, 사용 중 증거금) — 복리.
  실전처럼 수량은 신호 기준가(마지막 종가)로 정하고, 손절·익절 가격은 신호 값 그대로 둔다(평행이동 없음).
- 같은 시각에 신호가 여러 개면 **그 시점 직전 24시간 거래대금(봉 quote_volume 합) 큰 순**으로 고른다
  (실전 universe.select 가 24h 거래대금 내림차순으로 훑는 것과 같은 순서). 슬롯이 다 차면 멈춘다.
- 종목 필터: 그 시점 직전 24시간 거래대금 ≥ min_qv_24h (기본: config universe 값) 인 종목만 진입.
- 보유 중인 종목은 다시 진입하지 않는다(단방향). 같은 봉에서 청산된 종목은 그 봉 마감 신호로 다시 진입할 수 있다.

중단 규칙 (risk.RiskState 와 같은 판단, 매 봉 마감 시각에 평가)
- 자산 = 실현 잔고 + 보유 포지션 미실현 손익(그 봉 종가 기준).
- 하루 손실: UTC 날짜가 바뀐 뒤 첫 평가 때의 자산이 그날 시작 자산. 자산 ≤ 시작 × (1 − 한도)면 그날 신규 진입 중단.
- 최대 낙폭: 자산 ≤ 최고 자산 × (1 − 한도)면 전면 중단(이후 신규 진입 없음, 중단 날짜 기록).
  실전과 같이 이미 가진 포지션은 강제로 닫지 않고 거래소 손절·익절로 끝난다.

체결·비용 가정
- 한 봉에서 손절·익절이 모두 닿으면 손절로 본다(보수적).
- 시가가 이미 손절가를 건너뛰었으면(갭) 손절가가 아니라 **시가**로 체결한다(backtest.py 보다 보수적).
  익절이 갭으로 넘어간 경우는 익절가로 체결한다(유리한 갭을 인정하지 않음, 보수적).
- 진입 시가가 이미 손절가 반대편이면: 실전에서는 손절 예약이 거부되어 즉시 청산된다 → 시가에 바로 청산.
  [확인 필요: 바이낸스가 '즉시 발동' 손절 주문을 거부하는지 회장이 소액으로 확인]
  진입 시가가 이미 익절가를 넘었으면 익절 예약 없이 손절만 걸린 포지션으로 본다.
- 격리 마진 강제청산: 강제청산가 ≈ 진입가 × (1 ∓ 1/레버리지 ± 유지증거금률). 손절가보다 강제청산가가
  먼저 닿으면 그 포지션의 증거금 전액을 잃는 것으로 본다. 어떤 경우에도 한 포지션 손실은 증거금을 넘지 않는다(격리).
- 수수료·슬리피지: config backtest 값. 진입·청산 각각.
- 펀딩비: data.binance.vision 월별 fundingRate 파일. 보유 중(진입 후 ~ 청산 봉 시가까지) 정산 시각마다
  −방향 × 펀딩비율 × 수량 × 가격(그 시각 봉 시가, 마크가격 대용). 롱은 양수 펀딩에 지불, 숏은 수령.
  파일이 없으면 그 종목·월은 0 으로 두고 결과에 반영 범위를 표시한다.
- 낙폭·월별 수익률은 봉 마감 시점 자산으로 잰다(봉 안의 순간 낙폭은 더 클 수 있음).

트레일링 손절 (strat.trailing = True 인 전략만, research.simulate 와 같은 규칙)
- 봉 마감마다(그 봉에서 청산되지 않았으면) best = 진입 뒤 최고가(롱)/최저가(숏) 을 갱신하고
  strat.trail_stop(그 봉 지표 행, 방향, 현재 손절가, best) 로 새 손절가를 받아 **다음 봉부터** 적용한다.
- 손절가는 유리한 쪽으로만 움직인다(롱은 올리기만, 숏은 내리기만). NaN 이면 그대로 둔다.
- 최초 손절가보다 유리해진 손절가로 닫히면 사유는 '트레일링'(갭이면 '손절(갭)'). R 은 최초 손절 기준.
  [확인 필요: 실전은 거래소 손절 주문을 매 봉 취소·재등록해야 한다. executor 는 아직 지원하지 않음]
- 익절이 없는 전략(take_profit None)은 손절·트레일링·기간 종료로만 끝난다.

데이터
- 거래량 0 인 봉(거래 정지·상장폐지 뒤 가격만 이어지는 봉)은 버린다(검증규칙 변경 기록 1, research.tradable 과 같음).
- 일봉 전략은 research.daily 로 만든 일봉을 넣고 tf_ms = 1d 로 부른다. 이때 24h 거래대금 = 그 일봉 하나의 거래대금.
- start_ms 를 주면 그 시각 이전 봉은 지표 준비용으로만 쓴다(진입은 start_ms 이후 시가, 자산 곡선도 그때부터).
"""
from __future__ import annotations

import io
import math
import urllib.parse
import zipfile
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, dataclass, field
from pathlib import Path

import numpy as np
import pandas as pd
import yaml

from .config import ROOT
from .risk import size_position

PROFILES_PATH = ROOT / "config" / "risk_profiles.yaml"
DAY_MS = 86_400_000
TF_MS = {"1m": 60_000, "5m": 300_000, "15m": 900_000, "30m": 1_800_000, "1h": 3_600_000,
         "2h": 7_200_000, "4h": 14_400_000, "6h": 21_600_000, "8h": 28_800_000,
         "12h": 43_200_000, "1d": DAY_MS}
STOP_REASONS = ("손절", "손절(갭)", "진입즉시손절", "강제청산")


# ---------------------------------------------------------------- 데이터 준비

@dataclass
class SymBars:
    ts: np.ndarray
    o: np.ndarray
    h: np.ndarray
    l: np.ndarray
    c: np.ndarray
    qv24: np.ndarray


@dataclass
class Market:
    tf_ms: int
    bars: dict[str, SymBars]
    timeline: list[int]
    bars_at: dict[int, dict[str, int]]
    signals_at: dict[int, list[tuple[str, int, object]]]
    strat: object = None                                   # 트레일링 전략일 때만 (trail_stop 호출용)
    rows: dict[str, list] = field(default_factory=dict)    # 트레일링 전략일 때만: 종목별 지표 행


def prepare_market(data: dict[str, pd.DataFrame], strat, tf_ms: int, start_ms: int | None = None,
                   drop_zero_volume: bool = True) -> Market:
    """종목별 봉 → 한 시간축. 신호는 한 번만 계산해 두고 프로필마다 재사용한다.
    전략은 backtest.py 와 같은 규격(prepare, signal_from_row, warmup)을 따라야 한다.
    start_ms: 이 시각 이전 봉은 지표 준비용(진입 시가가 start_ms 이상인 신호만, 시간축은 그 직전 봉부터)."""
    n24 = max(1, round(DAY_MS / tf_ms))
    trailing = bool(getattr(strat, "trailing", False))
    bars, bars_at, signals_at, rows = {}, defaultdict(dict), defaultdict(list), {}
    for sym, df in data.items():
        if df is None:
            continue
        if drop_zero_volume and "volume" in df:
            df = df[df["volume"] > 0]
        if len(df) <= strat.warmup + 1:
            continue
        df = df.sort_index()
        qv = df["quote_volume"] if "quote_volume" in df else pd.Series(np.inf, index=df.index)
        b = SymBars(df.index.to_numpy(np.int64), df["open"].to_numpy(float), df["high"].to_numpy(float),
                    df["low"].to_numpy(float), df["close"].to_numpy(float),
                    qv.rolling(n24, min_periods=n24).sum().fillna(0).to_numpy(float))
        bars[sym] = b
        for i, t in enumerate(b.ts):
            bars_at[int(t)][sym] = i
        d = strat.prepare(df).reset_index()
        rs = list(d.itertuples(index=False))
        if trailing:
            rows[sym] = rs
        for i, row in enumerate(rs):
            if i < strat.warmup or i >= len(d) - 1:     # 마지막 봉 신호는 체결할 다음 봉이 없음
                continue
            if start_ms is not None and b.ts[i + 1] < start_ms:
                continue
            sig = strat.signal_from_row(row)
            if sig:
                signals_at[int(b.ts[i])].append((sym, i, sig))
    timeline = sorted(bars_at)
    if start_ms is not None:
        timeline = [t for t in timeline if t >= start_ms - tf_ms]
    return Market(tf_ms, bars, timeline, dict(bars_at), dict(signals_at),
                  strat if trailing else None, rows)


# ---------------------------------------------------------------- 시뮬레이션

@dataclass
class PTrade:
    symbol: str
    side: str
    entry_ts: int
    exit_ts: int
    entry: float
    exit: float
    stop: float
    qty: float
    leverage: int
    margin: float
    risk_usd: float
    pnl: float        # 수수료·펀딩 포함 순손익 (USDT)
    fee: float
    funding: float
    r: float          # pnl / 계획 위험액
    why: str


@dataclass
class Result:
    capital: float
    trades: list[PTrade]
    curve: pd.DataFrame                  # ts(봉 마감), equity, balance, open_positions
    halted: str | None = None            # 최대 낙폭 전면 중단 날짜(UTC)
    blocked_days: list[str] = field(default_factory=list)   # 하루 손실 한도로 진입을 막은 날
    skips: dict = field(default_factory=dict)               # 진입 못 한 신호 사유별 수


def simulate(mk: Market, rc: dict, capital: float = 10_000.0, fee: float = 0.0005, slip_bps: float = 5,
             funding: dict[str, tuple[np.ndarray, np.ndarray]] | None = None, min_qv_24h: float = 0.0,
             same_side_risk: float | None = None, mmr: float = 0.01, min_notional: float = 5.0,
             order_seed: int | None = None) -> Result:
    """order_seed: None = 24h 거래대금 순(기본). 정수면 같은 시각 신호를 무작위 순서로 고른다(순서 민감도 점검용)."""
    slip = slip_bps / 10_000
    rng = np.random.default_rng(order_seed) if order_seed is not None else None
    funding = funding or {}
    bal = float(capital)
    pos: dict[str, dict] = {}            # 보유(+체결 대기) 포지션
    trades: list[PTrade] = []
    curve = []
    day = day_start = None
    peak, halted = float(capital), None
    blocked, skips = [], Counter()
    last_px: dict[str, float] = {}

    def close(s, p, ts, raw_px, why):
        nonlocal bal
        sg = p["sgn"]
        if why == "강제청산":
            px, gross, exit_fee = raw_px, -p["margin"], 0.0
        else:
            px = raw_px * (1 - sg * slip)
            gross = sg * p["qty"] * (px - p["entry"])
            exit_fee = fee * p["qty"] * px
            if gross < -p["margin"]:     # 격리: 증거금 이상은 잃지 않음 (그 전에 강제청산)
                px, gross, exit_fee, why = p["liq"], -p["margin"], 0.0, "강제청산"
        bal += gross - exit_fee
        tot_fee = p["fee"] + exit_fee
        pnl = gross - tot_fee + p["funding"]
        trades.append(PTrade(s, "long" if sg > 0 else "short", p["entry_ts"], int(ts), p["entry"], px,
                             p.get("stop0", p["stop"]), p["qty"], p["lev"], p["margin"], p["risk_usd"], pnl, tot_fee,
                             p["funding"], pnl / p["risk_usd"] if p["risk_usd"] else 0.0, why))
        pos.pop(s, None)

    for T in mk.timeline:
        here = mk.bars_at[T]
        # 1) 체결 대기 중인 진입을 이 봉 시가에
        for s, p in list(pos.items()):
            if p["filled"] or p["fill_ts"] != T:
                continue
            b, i, sg = mk.bars[s], here[s], p["sgn"]
            o = b.o[i]
            p["entry"] = o * (1 + sg * slip)
            p["entry_ts"], p["filled"] = T, True
            p["best"] = o                                # 트레일링 기준(진입 뒤 최고·최저가)
            p["fee"] = fee * p["qty"] * p["entry"]
            bal -= p["fee"]
            p["liq"] = p["entry"] * (1 - sg * (1 / p["lev"] - mmr))
            ft = funding.get(s)
            p["fi"] = int(np.searchsorted(ft[0], T, side="right")) if ft else 0
            if (sg > 0 and o <= p["stop"]) or (sg < 0 and o >= p["stop"]):
                close(s, p, T, o, "진입즉시손절")       # 손절 예약 불가 → 즉시 청산
                continue
            if p["tp"] is not None and ((sg > 0 and o >= p["tp"]) or (sg < 0 and o <= p["tp"])):
                p["tp"] = None                          # 익절 예약 불가, 손절만 유지

        # 2) 펀딩 정산 (진입 시각 < 정산 시각 ≤ 지금 봉 시가)
        for s, p in pos.items():
            ft = funding.get(s)
            if not p["filled"] or not ft:
                continue
            times, rates = ft
            px = mk.bars[s].o[here[s]] if s in here else last_px.get(s, p["entry"])
            while p["fi"] < len(times) and times[p["fi"]] <= T:
                amt = -p["sgn"] * rates[p["fi"]] * p["qty"] * px
                p["funding"] += amt
                bal += amt
                p["fi"] += 1

        # 3) 손절·익절·강제청산 점검
        for s, p in list(pos.items()):
            if not p["filled"] or s not in here:
                continue
            b, i, sg = mk.bars[s], here[s], p["sgn"]
            o, h, l = b.o[i], b.h[i], b.l[i]
            stop_first = (p["stop"] >= p["liq"]) if sg > 0 else (p["stop"] <= p["liq"])
            prot, why = (p["stop"], "손절") if stop_first else (p["liq"], "강제청산")
            tp = p["tp"]
            if (sg > 0 and o <= prot) or (sg < 0 and o >= prot):
                close(s, p, T, o, "손절(갭)" if why == "손절" else why)
            elif (sg > 0 and l <= prot) or (sg < 0 and h >= prot):
                if why == "손절" and p["stop"] != p["stop0"]:
                    why = "트레일링"
                close(s, p, T, prot, why)
            elif tp is not None and ((sg > 0 and h >= tp) or (sg < 0 and l <= tp)):
                close(s, p, T, tp, "익절")
            elif i == len(b.ts) - 1:
                close(s, p, T, b.c[i], "기간 종료" if T == mk.timeline[-1] else "데이터 끝")
            elif mk.strat is not None:
                # 트레일링: 봉 마감 뒤 계산, 다음 봉부터 적용, 유리한 쪽으로만
                p["best"] = max(p["best"], h) if sg > 0 else min(p["best"], l)
                new = mk.strat.trail_stop(mk.rows[s][i], "long" if sg > 0 else "short", p["stop"], p["best"])
                if new is not None and new == new:
                    p["stop"] = max(p["stop"], new) if sg > 0 else min(p["stop"], new)
        for s, i in here.items():
            last_px[s] = mk.bars[s].c[i]

        # 4) 봉 마감 시점 자산 평가와 중단 판단 (RiskState.update / can_open 과 같은 순서)
        C = T + mk.tf_ms
        unreal = sum(max(p["sgn"] * p["qty"] * (last_px[s] - p["entry"]), -p["margin"])
                     for s, p in pos.items() if p["filled"])
        eq = bal + unreal
        d = pd.Timestamp(C, unit="ms").strftime("%Y-%m-%d")
        if d != day:
            day, day_start = d, eq
        peak = max(peak, eq)
        if halted is None and (eq <= 0 or eq <= peak * (1 - rc["max_drawdown"])):
            halted = d
        curve.append((C, eq, bal, sum(1 for p in pos.values() if p["filled"])))
        if halted:
            continue
        if eq <= day_start * (1 - rc["daily_loss_limit"]):
            if not blocked or blocked[-1] != d:
                blocked.append(d)
            continue

        # 5) 신규 진입 판단 (이 봉 마감 신호 → 다음 봉 시가 체결)
        cands = [(s, i, g) for s, i, g in mk.signals_at.get(T, []) if s not in pos]
        if rng is None:
            cands.sort(key=lambda x: -mk.bars[x[0]].qv24[x[1]])
        else:
            cands = [cands[j] for j in rng.permutation(len(cands))]
        used = sum(p["margin"] for p in pos.values())
        slots = rc["max_open_positions"] - len(pos)
        for s, i, g in cands:
            if slots <= 0:
                skips["슬롯 없음"] += 1
                continue
            b = mk.bars[s]
            if b.qv24[i] < min_qv_24h:
                skips["24h 거래대금 미달"] += 1
                continue
            sz = size_position(eq, g.entry, g.stop, rc, used, min_notional)
            if not sz.ok:
                skips[sz.reason] += 1
                continue
            sg = 1 if g.side == "long" else -1
            if same_side_risk is not None:
                same = sum(p["risk_usd"] for p in pos.values() if p["sgn"] == sg)
                if same + sz.risk_usd > same_side_risk * eq:
                    skips["같은 방향 위험 한도"] += 1
                    continue
            pos[s] = {"sgn": sg, "qty": sz.qty, "lev": sz.leverage, "margin": sz.margin,
                      "risk_usd": sz.risk_usd, "stop": g.stop, "stop0": g.stop, "tp": g.take_profit,
                      "fill_ts": int(b.ts[i + 1]), "filled": False, "funding": 0.0}
            used += sz.margin
            slots -= 1

    end = mk.timeline[-1] if mk.timeline else 0
    for s, p in list(pos.items()):
        if p["filled"]:
            close(s, p, end, last_px[s], "기간 종료")
        else:
            pos.pop(s)
    if curve:                                           # 마지막 강제 정리 반영
        C, _, _, _ = curve[-1]
        curve[-1] = (C, bal, bal, 0)
    cv = pd.DataFrame(curve, columns=["ts", "equity", "balance", "open_positions"])
    return Result(capital, trades, cv, halted, blocked, dict(skips))


# ---------------------------------------------------------------- 지표

def metrics(res: Result) -> dict:
    cv, tr = res.curve, res.trades
    if cv.empty:
        return {"trades": 0}
    eq = cv.equity
    final = float(eq.iloc[-1])
    days = (cv.ts.iloc[-1] - cv.ts.iloc[0]) / DAY_MS
    years = days / 365.25
    cagr = (final / res.capital) ** (1 / years) - 1 if years > 0 and final > 0 else (-1.0 if final <= 0 else 0.0)
    peak = np.maximum.accumulate(np.concatenate([[res.capital], eq.to_numpy()]))[1:]
    dd = float(((eq - peak) / peak).min())
    pnl = np.array([t.pnl for t in tr])
    streak = best = 0
    for t in sorted(tr, key=lambda t: (t.exit_ts, t.entry_ts)):
        streak = streak + 1 if t.why in STOP_REASONS else 0
        best = max(best, streak)
    why = Counter(t.why for t in tr)
    return {
        "from": str(pd.Timestamp(cv.ts.iloc[0], unit="ms").date()),
        "to": str(pd.Timestamp(cv.ts.iloc[-1] - 1, unit="ms").date()),   # 봉 마감 00:00 은 전날 봉
        "capital": res.capital,
        "final_equity": round(final, 2),
        "total_return_pct": round((final / res.capital - 1) * 100, 2),
        "cagr_pct": round(cagr * 100, 2),
        "max_dd_pct": round(dd * 100, 2),
        "trades": len(tr),
        "win_rate": round(float((pnl > 0).mean()), 3) if len(tr) else 0.0,
        "longest_stop_streak": best,
        "halted": res.halted,
        "daily_blocked_days": len(res.blocked_days),
        "fees": round(sum(t.fee for t in tr), 2),
        "funding": round(sum(t.funding for t in tr), 2),
        "exits": dict(why),
        "max_open_seen": int(cv.open_positions.max()),
        "skips": res.skips,
    }


def monthly_returns(res: Result) -> pd.DataFrame:
    """행 = 연도, 열 = 월, 값 = 월 수익률 %(봉 마감 자산 기준)."""
    cv = res.curve
    if cv.empty:
        return pd.DataFrame()
    s = pd.Series(cv.equity.to_numpy(), index=pd.to_datetime(cv.ts - 1, unit="ms"))   # 00:00 마감 봉은 전달
    m = s.resample("ME").last().dropna()
    prev = m.shift(1)
    prev.iloc[0] = res.capital
    r = (m / prev - 1) * 100
    t = pd.DataFrame({"y": r.index.year, "m": r.index.month, "r": r.round(2).to_numpy()})
    return t.pivot(index="y", columns="m", values="r")


def trades_frame(res: Result) -> pd.DataFrame:
    return pd.DataFrame([asdict(t) for t in res.trades])


# ---------------------------------------------------------------- 프로필

def load_profiles(base_risk: dict, path: Path = PROFILES_PATH) -> tuple[dict[str, dict], dict]:
    """{키: 위험 설정(config risk 위에 덮어씀, label 포함)}, sim 공통 설정."""
    doc = yaml.safe_load(Path(path).read_text(encoding="utf-8"))
    out = {}
    for k, v in (doc.get("profiles") or {}).items():
        out[k] = {**base_risk, **v}
    return out, doc.get("sim") or {}


def pick_profiles(arg: str | None, base_risk: dict, path: Path = PROFILES_PATH) -> tuple[dict[str, dict], dict]:
    profs, sim = load_profiles(base_risk, path)
    if not arg:
        return {"config": {**base_risk, "label": "현재 config"}}, sim
    if arg == "all":
        return profs, sim
    keys = [k.strip() for k in arg.split(",") if k.strip()]
    bad = [k for k in keys if k not in profs]
    if bad:
        raise SystemExit(f"없는 프로필: {bad} (있는 것: {list(profs)})")
    return {k: profs[k] for k in keys}, sim


# ---------------------------------------------------------------- 펀딩비 (data.binance.vision)

def parse_funding_zip(raw: bytes) -> pd.DataFrame:
    """fundingRate zip → DataFrame(ts 정산 시각 ms(분 단위 반올림), rate). 열: calc_time,funding_interval_hours,last_funding_rate."""
    with zipfile.ZipFile(io.BytesIO(raw)) as z:
        name = next(n for n in z.namelist() if n.endswith(".csv"))
        text = z.read(name).decode()
    first = text.split("\n", 1)[0]
    has_header = not first[:1].isdigit()
    df = pd.read_csv(io.StringIO(text), header=0 if has_header else None)
    if not has_header:
        df.columns = ["calc_time", "funding_interval_hours", "last_funding_rate"][: len(df.columns)]
    ts = (df["calc_time"].astype("int64") + 30_000) // 60_000 * 60_000   # 1793520000003 → 정각
    return pd.DataFrame({"ts": ts, "rate": df["last_funding_rate"].astype(float)}).drop_duplicates("ts")


def load_funding_month(symbol: str, month: str) -> pd.DataFrame | None:
    """월 파일 하나. 없으면 None (.missing 캐시). 네트워크 오류는 예외."""
    from . import archive
    name = f"{symbol}-fundingRate-{month}.zip"
    q = urllib.parse.quote
    url = f"{archive.BASE}/{archive.PREFIX}/monthly/fundingRate/{q(symbol)}/{q(name)}"
    path = archive.CACHE / "monthly" / symbol / "fundingRate" / name
    miss = path.with_suffix(".missing")
    if path.exists():
        return parse_funding_zip(path.read_bytes())
    if miss.exists():
        return None
    raw = archive._get(url)
    path.parent.mkdir(parents=True, exist_ok=True)
    if raw is None:
        miss.touch()
        return None
    path.write_bytes(raw)
    return parse_funding_zip(raw)


def load_funding(data: dict[str, pd.DataFrame], workers: int = 16):
    """봉이 있는 (종목, 월)마다 펀딩 파일을 받는다. → ({종목: (시각 배열, 비율 배열)}, 반영 범위 dict)."""
    need = []
    for s, df in data.items():
        if df is None or df.empty:
            continue
        for m in sorted(set(pd.to_datetime(df.index, unit="ms").strftime("%Y-%m"))):
            need.append((s, m))

    def one(sm):
        try:
            return sm, load_funding_month(*sm), None
        except Exception as e:            # 못 받으면 0 으로 두고 표시
            return sm, None, str(e)

    with ThreadPoolExecutor(workers) as pool:
        res = list(pool.map(one, need))
    parts, got, errors = defaultdict(list), 0, 0
    for (s, _), df, err in res:
        if df is not None and len(df):
            parts[s].append(df)
            got += 1
        errors += err is not None
    out = {}
    for s, ps in parts.items():
        f = pd.concat(ps).drop_duplicates("ts").sort_values("ts")
        out[s] = (f.ts.to_numpy(np.int64), f.rate.to_numpy(float))
    return out, {"symbol_months": len(need), "with_funding": got, "errors": errors}


def funding_label(cov: dict | None) -> str:
    if not cov or cov.get("with_funding", 0) == 0:
        return "펀딩 미반영"
    if cov["with_funding"] == cov["symbol_months"]:
        return "펀딩 반영"
    return f"펀딩 일부 반영 ({cov['with_funding']}/{cov['symbol_months']} 종목·월, 나머지 0)"
