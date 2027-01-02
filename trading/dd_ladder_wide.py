"""dd 사다리 규칙 전 종목 검증 (회장 지시 2027-01-02). MAGMA·RIVER 분석(`magma_river.py` 2부) 상위 규칙을 넓혀 본다.

  python3 -m trading.dd_ladder_wide          # 학습(2025)·검증(2026) 전부, data/research/dd_ladder_wide.json

규칙 (company/strategies/MAGMA_RIVER_분석.md 2부 정의 그대로, 파라미터 변경 없음 — 결과 보기 전에 고정)
- 판단: 일봉 마감(UTC 0시)마다. 닫힌 일봉(4시간 봉 6개로 만든 UTC 일봉)만 쓴다. 분석 창 30일, 일봉 ATR14.
- 진입: 롱 = 종가 ≤ 30일 고가 × (1 − drop) / 숏 = 종가 ≥ 30일 저가 × (1 + drop). 기본 drop = 0.25.
  첫 분할 = 종가 ∓ 0.25 ATR, 분할 3개, 간격 spacing × ATR(기본 0.5), 수량 같음.
  손절 = 마지막 분할 ∓ 0.5 ATR(마지막 분할 너머).
- 익절(평균 진입가 기준): tp2 = ±1.5, 3 ATR / tp3 = ±1, 2, 3 ATR.
- 방향: long / both(같은 날 둘 다면 롱). 계획 유효 3일, 최대 보유 30일, 첫 익절 뒤 남은 분할 취소·손절 본전.
- 체결·비용: ladder_sim.simulate 그대로(봉 안 불리한 쪽 먼저, 지정가 메이커 0.02% [가정], 손절 테이커 0.05% + 5bp,
  실제 펀딩 정산, 격리 강제청산 유지증거금률 1% [가정], liq_rule='off' = 강제청산이 실제로 일어나게 둔다).

검증할 조합 (MAGMA·RIVER 문서 상위 4개: 두 종목 모두 상위 4위 안에 든 dd/n3/sp0.5 의 tp2·tp3 × long·both)
- tp2/both (MAGMA 1등), tp2/long (RIVER 1등), tp3/both, tp3/long.
- 주변 값(회장 지시): drop 0.20·0.30, spacing 0.3·0.7 (한 번에 하나만 옮김) → 조합마다 4개.

평가 (결과 보기 전에 고정)
- 종목: 직전 달 일평균 거래대금 ≥ 500만 달러(ladder_sim.load: 학습 2024-12, 검증 2025-12 월 파일), USDC 중복 제외.
- **주 결과는 MAGMAUSDT·RIVERUSDT 를 뺀 종목.** 규칙을 그 두 종목을 보고 골랐기 때문. 넣은 결과는 참고.
- 종목별 독립(R 기준): 종목마다 따로 1만 달러·증거금 40%·1배로 돌려 거래를 모은다(5배는 강제청산 영향 참고).
- 한 계좌: 동시 1종목. 크기 두 가지 — (a) 증거금 = 자산 × 40%(회장 설계), (b) 거래당 위험 1%
  (전부 체결·최초 손절 시 손실 = 자산 1%, 증거금이 자산을 넘으면 자산까지로 줄임). 각각 1배·5배.
  같은 날 신호가 여럿이면 **전날 일봉 거래대금이 큰 종목 먼저**(동률은 종목 이름 순). 무작위 순서 10회(시드 0~9)로 순서 의존을 본다.
- 채택(검증규칙 6절, 검증 기간·전 비용·MAGMA/RIVER 제외·종목 독립 R): 평균R > 0, PF ≥ 1.3,
  주변 값 4개 모두 PF ≥ 1.1, 거래 ≥ 100, 종목 ≥ 10. 조합마다 따로 판정한다.
  참고로 검증규칙 5절 방식(학습 거래 100회 이상 중 학습 평균R 최대)으로 4개 중 하나를 고른 결과도 적는다.
"""
from __future__ import annotations

import json
import multiprocessing as mp
from concurrent.futures import ProcessPoolExecutor
from dataclasses import dataclass, fields

import numpy as np
import pandas as pd

from . import archive, research
from .config import DATA_DIR, load_config
from .ladder_sim import MAKER_FEE, Bars, metrics, simulate
from .magma_river import LOOKBACK, features, make_plan
from .strategies.sr_ladder import DAY_MS, H4_MS, LadderPlan

SRC = ("MAGMAUSDT", "RIVERUSDT")        # 규칙을 고른 종목 → 주 결과에서 뺀다
BASE = {"drop": 0.25, "n": 3, "spacing": 0.5}
MAIN = [BASE | {"tp": 2, "direction": "both"}, BASE | {"tp": 2, "direction": "long"},
        BASE | {"tp": 3, "direction": "both"}, BASE | {"tp": 3, "direction": "long"}]
NEIGHBOR_VALUES = {"drop": [0.20, 0.30], "spacing": [0.3, 0.7]}
CAPITAL = 10_000.0
MARGIN_FRAC = 0.4
RISK_FRAC = 0.01
LEVS = [1, 5]
SEEDS = list(range(10))
PLAN_DAYS, MAX_HOLD = 3, 30


def label(p: dict) -> str:
    return f"dd{int(round(p['drop'] * 100))}/n{p['n']}/sp{p['spacing']}/tp{p['tp']}/{p['direction']}"


def neighbors(p: dict) -> list[dict]:
    return [p | {k: v} for k, vals in NEIGHBOR_VALUES.items() for v in vals]


def variants() -> list[dict]:
    out = []
    for p in MAIN:
        out.append(p | {"role": "main", "base": label(p)})
        out += [q | {"role": "neighbor", "base": label(p)} for q in neighbors(p)]
    return out


# ---------------------------------------------------------------- 계획

def first_dd(F: dict, i: int, side: str, drop: float) -> float | None:
    """magma_river._first('dd') 와 같은 규칙(0.75·1.25 → 1∓drop). 맞으면 첫 분할가."""
    c, a = F["close"][i], F["atr"][i]
    if side == "long":
        return c - 0.25 * a if c <= F["hi_n"][i] * (1 - drop) else None
    return c + 0.25 * a if c >= F["lo_n"][i] * (1 + drop) else None


def symbol_plans(sym: str, d1: pd.DataFrame, p: dict) -> dict[int, LadderPlan]:
    """{판단 시각(일봉 i 마감 = ts+1일): 계획}. info['qv_day'] = 그 일봉 거래대금(우선순위용)."""
    if len(d1) <= LOOKBACK:
        return {}
    F = features(d1)
    qv = d1["quote_volume"].to_numpy(float)
    sides = ["long", "short"] if p["direction"] == "both" else [p["direction"]]
    out = {}
    for i in range(LOOKBACK, len(F["ts"])):
        a = F["atr"][i]
        if not np.isfinite(a) or a <= 0:
            continue
        C = int(F["ts"][i]) + DAY_MS
        for side in sides:
            e1 = first_dd(F, i, side, p["drop"])
            if e1 is None or not np.isfinite(e1):
                continue
            pl = make_plan(sym, side, e1, a, p, C)
            if pl:
                pl.info["qv_day"] = float(qv[i])
                out[C] = pl
                break
    return out


@dataclass
class SizedPlan(LadderPlan):
    """ladder_sim._Pos 는 총 수량 = 자산 × margin_frac × 레버리지 ÷ plan.avg_entry 로 정한다.
    avg_entry 를 size_mult 로 나눠 보이게 해 수량만 size_mult 배로 바꾼다(체결가·손익 계산은 실제 체결가로 한다)."""
    size_mult: float = 1.0

    @property
    def avg_entry(self) -> float:
        return float(np.dot(self.entries, self.weights)) / self.size_mult


def risk_sized(pl: LadderPlan, lev: float, risk_frac: float = RISK_FRAC) -> SizedPlan:
    """margin_frac=1 로 돌릴 때 전부 체결·손절 손실 = 자산 × risk_frac 이 되게. 명목가 ≤ 자산 × 레버리지(증거금 ≤ 자산)."""
    avg = float(np.dot(pl.entries, pl.weights))
    mult = min(1.0, risk_frac * avg / (abs(avg - pl.stop) * lev))
    return SizedPlan(**{f.name: getattr(pl, f.name) for f in fields(LadderPlan)}, size_mult=mult)


def order_key(pl: LadderPlan):
    return (-pl.info.get("qv_day", 0.0), pl.symbol)


def merge(per_sym: dict[str, dict[int, LadderPlan]], seed: int | None = None) -> dict[int, list[LadderPlan]]:
    """종목별 계획 → {시각: 후보 목록}. seed None = 고정 순서(전날 거래대금 큰 순), 아니면 무작위."""
    out: dict[int, list] = {}
    for s in sorted(per_sym):
        for t, pl in per_sym[s].items():
            out.setdefault(t, []).append(pl)
    rng = None if seed is None else np.random.default_rng(seed)
    for t in sorted(out):
        if rng is None:
            out[t].sort(key=order_key)
        else:
            out[t].sort(key=lambda pl: pl.symbol)
            rng.shuffle(out[t])
    return out


# ---------------------------------------------------------------- 통계

def pooled(trades: list[dict]) -> dict:
    """종목 독립 거래 모음 요약. trades: dict(symbol, side, r, r_nofund, exit_ts, entry_ts, why)."""
    if not trades:
        return {"trades": 0}
    r = np.array([t["r"] for t in trades])
    pnl = np.array([t["pnl"] for t in trades])
    win, loss = r[r > 0].sum(), -r[r <= 0].sum()
    order = np.argsort([t["exit_ts"] for t in trades], kind="stable")
    cum = np.cumsum(r[order])
    dd = float((cum - np.maximum.accumulate(np.concatenate([[0.0], cum]))[1:]).min())
    by_sym: dict[str, float] = {}
    for t in trades:
        by_sym[t["symbol"]] = by_sym.get(t["symbol"], 0.0) + t["r"]
    rn = np.array([t["r_nofund"] for t in trades])
    rn_loss = -rn[rn <= 0].sum()
    return {"trades": len(trades), "symbols": len(by_sym),
            "win_rate": round(float((pnl > 0).mean()), 3), "avg_r": round(float(r.mean()), 4),
            "pf": round(float(win / loss), 3) if loss > 0 else float("inf"),
            "total_r": round(float(r.sum()), 2), "max_dd_r": round(min(dd, 0.0), 2),
            "profitable_symbols": sum(v > 0 for v in by_sym.values()),
            "profitable_symbol_share": round(sum(v > 0 for v in by_sym.values()) / len(by_sym), 3),
            "avg_r_nofund": round(float(rn.mean()), 4),
            "pf_nofund": round(float(rn[rn > 0].sum() / rn_loss), 3) if rn_loss > 0 else float("inf"),
            "liquidations": sum(t["why"] == "강제청산" for t in trades),
            "top1_share_of_total_r": round(float(r.max() / r.sum()), 3) if r.sum() > 0 else None}


def breakdown(trades: list[dict], mid_ms: int) -> dict:
    return {"long": pooled([t for t in trades if t["side"] == "long"]),
            "short": pooled([t for t in trades if t["side"] == "short"]),
            "coin": pooled([t for t in trades if not archive.is_tradfi(t["symbol"])]),
            "tradfi": pooled([t for t in trades if archive.is_tradfi(t["symbol"])]),
            "half1": pooled([t for t in trades if t["entry_ts"] < mid_ms]),
            "half2": pooled([t for t in trades if t["entry_ts"] >= mid_ms])}


def verdict(main: dict, neigh: list[dict]) -> dict:
    checks = {"avg_r>0": main.get("avg_r", -1) > 0, "pf>=1.3": main.get("pf", 0) >= 1.3,
              "neighbors_pf>=1.1": all(n.get("pf", 0) >= 1.1 for n in neigh) and len(neigh) == 4,
              "trades>=100": main.get("trades", 0) >= 100, "symbols>=10": main.get("symbols", 0) >= 10}
    return {"checks": checks, "pass": all(checks.values())}


# ---------------------------------------------------------------- 실행 (병렬)

_G: dict = {}


def _indep(args) -> tuple[str, dict]:
    """한 종목 × 전 변형 독립 시뮬레이션. → (종목, {변형 라벨/레버: [거래 dict]})."""
    sym = args
    df, d1 = _G["data"][sym], _G["daily"][sym]
    bars = Bars.of(df)
    out = {}
    for v in _G["variants"]:
        plans = symbol_plans(sym, d1, v)
        plans = {t: [pl] for t, pl in plans.items() if _G["s_ms"] <= t < _G["e_ms"]}
        levs = LEVS if v["role"] == "main" else [1]
        for lev in levs:
            key = f"{label(v)}@{lev}x"
            if not plans:
                out[key] = []
                continue
            res = simulate(plans, {sym: bars}, _G["s_ms"], _G["e_ms"], lev, capital=CAPITAL, margin_frac=MARGIN_FRAC,
                           maker=MAKER_FEE, taker=_G["taker"], slip_bps=_G["slip"], funding=_G["fund"],
                           plan_days=PLAN_DAYS, max_hold_days=MAX_HOLD, liq_rule="off")
            out[key] = [{"symbol": t.symbol, "side": t.side, "r": t.r, "pnl": t.pnl,
                         "r_nofund": (t.pnl - t.funding) / t.risk_usd if t.risk_usd > 0 else 0.0,
                         "entry_ts": t.entry_ts, "exit_ts": t.exit_ts, "why": t.why} for t in res.trades]
    return sym, out


def _acct(args) -> dict:
    """한 계좌 시뮬레이션 1회. args = (조합 라벨, 크기 방식, 레버, 시드 또는 None, 종목 집합 이름)."""
    lab, sizing, lev, seed, uni = args
    per_sym = _G["plans"][uni][lab]
    if sizing == "risk1":
        per_sym = {s: {t: risk_sized(pl, lev) for t, pl in d.items()} for s, d in per_sym.items()}
    plans = merge(per_sym, seed)
    bars = {s: _G["bars"][s] for s in per_sym}
    res = simulate(plans, bars, _G["s_ms"], _G["e_ms"], lev, capital=CAPITAL,
                   margin_frac=MARGIN_FRAC if sizing == "margin40" else 1.0, maker=MAKER_FEE, taker=_G["taker"],
                   slip_bps=_G["slip"], funding=_G["fund"], plan_days=PLAN_DAYS, max_hold_days=MAX_HOLD,
                   liq_rule="off")
    m = metrics(res)
    keep = ("trades", "symbols", "final_equity", "total_return_pct", "max_dd_pct", "win_rate", "avg_r", "pf_r",
            "max_dd_r", "liquidations", "liquidation_pnl", "worst_trade_pct_of_equity", "best_trade_pct_of_equity",
            "max_loss_streak", "long", "short", "fees", "funding", "exits")
    return {"label": lab, "sizing": sizing, "lev": lev, "seed": seed, "universe": uni,
            **{k: m.get(k) for k in keep}}


def run_phase(phase: str, workers: int = 4) -> dict:
    from .ladder_sim import load
    cfg = load_config()
    bt = cfg["backtest"]
    keep, data, fund, miss, s_ms, e_ms = load(phase, cfg)
    screened = [s for s, _ in keep]
    src_in = [s for s in SRC if s in data]
    added = []
    if phase == "valid":   # 참고 결과용: 선정 종목에 없으면 따로 넣는다
        months = archive.months((pd.Period("2026-01", "M") - 2).strftime("%Y-%m"), "2026-12")
        for s in SRC:
            if s not in data:
                df = research.tradable(archive.load_symbol(s, "4h", months))
                df = df[df.index < e_ms]
                if len(df):
                    data[s] = df
                    f = research.load_funding(s, months)
                    fund |= research.to_portfolio_funding({s: f[0]})
                    added.append(s)
    daily = {s: research.daily(df) for s, df in data.items()}
    mid = int(pd.Timestamp(f"{2025 if phase == 'train' else 2026}-07-01", tz="UTC").value // 1_000_000)
    vs = variants()
    _G.update(data=data, daily=daily, variants=vs, s_ms=s_ms, e_ms=e_ms, taker=bt["taker_fee"],
              slip=bt["slippage_bps"], fund=fund)
    print(f"[{phase}] 선정 {len(screened)}종목(봉 있음 {len(data)}), 선정 안 MAGMA/RIVER {src_in}, 참고용 추가 {added}, "
          f"펀딩 빠진 종목·달 {miss}", flush=True)
    with ProcessPoolExecutor(workers, mp_context=mp.get_context("fork")) as ex:
        res = dict(ex.map(_indep, sorted(data), chunksize=8))
    excl = [s for s in data if s not in SRC]
    incl = list(data)
    indep = {}
    for v in vs:
        for lev in (LEVS if v["role"] == "main" else [1]):
            key = f"{label(v)}@{lev}x"
            tx = [t for s in excl for t in res[s][key]]
            ti = [t for s in incl for t in res[s][key]]
            row = {"label": label(v), "lev": lev, "role": v["role"], "base": v["base"],
                   "excl": pooled(tx), "incl": pooled(ti)}
            if v["role"] == "main" and lev == 1:
                row["excl_breakdown"] = breakdown(tx, mid)
                row["incl_breakdown"] = breakdown(ti, mid)
                by_sym = {}
                for t in tx:
                    by_sym[t["symbol"]] = by_sym.get(t["symbol"], 0.0) + t["r"]
                srt = sorted(by_sym.items(), key=lambda x: -x[1])
                row["top_symbols"] = [(s, round(r, 2)) for s, r in srt[:8]]
                row["bottom_symbols"] = [(s, round(r, 2)) for s, r in srt[-5:]]
                tot = sum(by_sym.values())
                row["excl_without_top5_symbols"] = round(tot - sum(r for _, r in srt[:5]), 2)
                row["src_symbols"] = {s: pooled(res[s][key]) for s in SRC if s in res}
            indep[key] = row
            e = row["excl"]
            print(f"  {key:34s} 제외 n={e.get('trades')} 종목={e.get('symbols')} 승률={e.get('win_rate')} "
                  f"평균R={e.get('avg_r')} PF={e.get('pf')} DD={e.get('max_dd_r')} 수익종목={e.get('profitable_symbol_share')}"
                  f" | 포함 평균R={row['incl'].get('avg_r')} PF={row['incl'].get('pf')}", flush=True)
    # 판정
    verdicts = {}
    for p in MAIN:
        lab = label(p)
        m = indep[f"{lab}@1x"]["excl"]
        nb = [indep[f"{label(q)}@1x"]["excl"] for q in neighbors(p)]
        verdicts[lab] = verdict(m, nb) | {"neighbor_pf": [n.get("pf") for n in nb],
                                          "neighbor_labels": [label(q) for q in neighbors(p)]}
    # 한 계좌
    _G["bars"] = {s: Bars.of(df) for s, df in data.items()}
    _G["plans"] = {}
    for uni, syms in (("excl", excl), ("incl", incl)):
        _G["plans"][uni] = {}
        for p in MAIN:
            d = {}
            for s in syms:
                pl = {t: x for t, x in symbol_plans(s, daily[s], p).items() if s_ms <= t < e_ms}
                if pl:
                    d[s] = pl
            _G["plans"][uni][label(p)] = d
    jobs = [(label(p), sz, lev, seed, "excl") for p in MAIN for sz in ("margin40", "risk1") for lev in LEVS
            for seed in [None] + SEEDS]
    jobs += [(label(p), sz, lev, None, "incl") for p in MAIN for sz in ("margin40", "risk1") for lev in LEVS]
    with ProcessPoolExecutor(workers, mp_context=mp.get_context("fork")) as ex:
        acct = list(ex.map(_acct, jobs))
    summ = []
    for p in MAIN:
        for sz in ("margin40", "risk1"):
            for lev in LEVS:
                g = [a for a in acct if a["label"] == label(p) and a["sizing"] == sz and a["lev"] == lev
                     and a["universe"] == "excl"]
                fixed = next(a for a in g if a["seed"] is None)
                rnd = [a for a in g if a["seed"] is not None]
                ret = [a["total_return_pct"] for a in rnd]
                inc = next(a for a in acct if a["label"] == label(p) and a["sizing"] == sz and a["lev"] == lev
                           and a["universe"] == "incl")
                row = {"label": label(p), "sizing": sz, "lev": lev, "fixed": fixed,
                       "random": {"ret_min": min(ret), "ret_median": float(np.median(ret)), "ret_max": max(ret),
                                  "profitable": sum(r > 0 for r in ret),
                                  "mdd_worst": min(a["max_dd_pct"] for a in rnd),
                                  "liq_median": float(np.median([a["liquidations"] or 0 for a in rnd]))},
                       "incl_fixed": {k: inc[k] for k in ("trades", "total_return_pct", "max_dd_pct", "liquidations")}}
                summ.append(row)
                f = fixed
                print(f"  계좌 {label(p)} {sz} {lev}x: 거래 {f['trades']} 수익 {f['total_return_pct']}% MDD {f['max_dd_pct']}% "
                      f"청산 {f['liquidations']} | 무작위 {row['random']} | 포함 {row['incl_fixed']}", flush=True)
    return {"phase": phase, "screened": len(screened), "with_bars": len(data), "src_in_screen": src_in,
            "src_added_for_reference": added, "funding_missing": miss, "start": s_ms, "end": e_ms, "mid": mid,
            "symbols_excl": len(excl), "indep": indep, "verdicts": verdicts, "account": summ,
            "account_raw": acct}


def main(argv=None):
    out = {p: run_phase(p) for p in ("train", "valid")}
    tr = out["train"]["indep"]
    ok = [p for p in MAIN if tr[f"{label(p)}@1x"]["excl"].get("trades", 0) >= 100]
    pick = max(ok, key=lambda p: (tr[f"{label(p)}@1x"]["excl"]["avg_r"], tr[f"{label(p)}@1x"]["excl"]["pf"])) if ok \
        else max(MAIN, key=lambda p: tr[f"{label(p)}@1x"]["excl"].get("trades", 0))
    out["train_pick"] = label(pick)
    print("학습 기준(검증규칙 5절) 선택:", out["train_pick"], "→ 검증 판정", out["valid"]["verdicts"][label(pick)])
    path = DATA_DIR / "research" / "dd_ladder_wide.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(out, ensure_ascii=False, indent=1, default=float))
    print("저장:", path)
    return out


if __name__ == "__main__":
    main()
