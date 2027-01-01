"""공격 전략 연구 (company/strategies/공격전략_연구.md). 주문 기능 없음 — 과거 데이터 분석·시뮬레이션만.

  python3 -m trading.aggressive reality          # A: 복리 계산, 일간 변동 분포, 완벽한 예지 상한(참고용)
  python3 -m trading.aggressive mc               # A: 승률·손익비·거래당 위험 몬테카를로 (+ daily_trend 실제 R 재표본)
  python3 -m trading.aggressive kelly            # B1: daily_trend 학습(2025) 거래로 켈리 비율
  python3 -m trading.aggressive pf <전략> --params '{...}' --kelly 0.0123   # B1·B3: 위험 단계별 한 계좌 백테스트 + 파산 확률

결과: data/research/aggr_*.json (git 제외 폴더).
"""
from __future__ import annotations

import argparse
import json
import math

import numpy as np
import pandas as pd

from . import archive, research
from .config import DATA_DIR, load_config
from .strategies import REGISTRY

OUT = DATA_DIR / "research"
RUIN = 0.10                  # 파산 = 자산이 초기의 10% 이하(-90%)에 한 번이라도 닿음
MIN_QV = 5_000_000           # 회장 기준 일 거래대금 500만 달러
# 공격 운용 틀: 거래당 위험만 바꾸고 나머지 한도는 거의 풀어 둔다(하루 손실·낙폭 중단 없음).
AGGR_FRAME = {"max_leverage": 20, "max_open_positions": 5, "max_margin_usage": 0.9,
              "max_notional_per_trade": 20.0, "daily_loss_limit": 1.0, "max_drawdown": 1.0}
RISK_LEVELS = [0.01, 0.02, 0.05, 0.10]


def _save(name: str, obj) -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    (OUT / f"aggr_{name}.json").write_text(json.dumps(obj, ensure_ascii=False, indent=1, default=str))


# ───────────── A. 현실 점검 ─────────────

def compound_table() -> list[dict]:
    rows = []
    for d in (0.001, 0.003, 0.005, 0.01, 0.03, 0.05):
        rows.append({"daily_pct": d * 100, "month_30d_x": (1 + d) ** 30, "year_365d_x": (1 + d) ** 365,
                     "year_pct": ((1 + d) ** 365 - 1) * 100})
    return rows


def move_stats(r: pd.Series, rng: pd.Series) -> dict:
    a = r.abs()
    return {"days": int(len(r)), "mean_abs_pct": round(a.mean() * 100, 2), "median_abs_pct": round(a.median() * 100, 2),
            "std_pct": round(r.std() * 100, 2),
            "abs_ge_3": round((a >= 0.03).mean() * 100, 1), "abs_ge_5": round((a >= 0.05).mean() * 100, 1),
            "abs_ge_10": round((a >= 0.10).mean() * 100, 1),
            "up_ge_3": round((r >= 0.03).mean() * 100, 1), "down_le_3": round((r <= -0.03).mean() * 100, 1),
            "range_ge_3": round((rng >= 0.03).mean() * 100, 1), "range_median_pct": round(rng.median() * 100, 2)}


def load_daily_all(cfg: dict, start="2024-12", end="2026-12") -> dict[str, pd.DataFrame]:
    syms = [s for s in archive.list_symbols(cfg["exchange"]["quotes"])]
    bases = {archive.base_of(s) for s in syms if s.endswith("USDT")}
    syms = [s for s in syms if not (s.endswith("USDC") and archive.base_of(s) in bases)]
    raw = archive.load_many(syms, "4h", archive.months(start, end))
    out = {}
    for s, df in raw.items():
        d = research.daily(research.tradable(df))
        if len(d):
            out[s] = d
    return out


def reality(cfg: dict) -> dict:
    frames = load_daily_all(cfg)
    s_ms, e_ms = research.period_ms("2025-01", "2026-12")
    panel = {k: pd.DataFrame({s: d[k] for s, d in frames.items()}).sort_index()
             for k in ("open", "high", "low", "close", "quote_volume")}
    O, H, L, C, QV = (panel[k] for k in ("open", "high", "low", "close", "quote_volume"))
    ret = C / O - 1                              # 그날 시가 → 종가 (UTC)
    rng = (H - L) / O
    elig = QV.shift(1) >= MIN_QV                 # 전날 거래대금 ≥ 500만 달러 (그날 아침에 아는 정보)
    keep = (ret.index >= s_ms) & (ret.index < e_ms)
    ret, rng, elig = ret[keep], rng[keep], elig[keep]
    years = pd.to_datetime(ret.index, unit="ms").year
    out = {"symbols_loaded": len(frames), "period": "2025-01-01 ~ 2026-12-31", "compound": compound_table(), "moves": {}}
    for name in ("BTCUSDT", "ETHUSDT"):
        m = ret[name].notna()
        out["moves"][name] = move_stats(ret[name][m], rng[name][m]) | {
            y: move_stats(ret[name][m & (years == y)], rng[name][m & (years == y)]) for y in (2025, 2026)}
    pooled_r = ret.where(elig).stack().dropna()
    pooled_g = rng.where(elig).stack().dropna()
    per_day = elig.sum(axis=1)
    out["moves"]["eligible_5m_pooled"] = move_stats(pooled_r, pooled_g) | {
        "symbol_days": int(len(pooled_r)), "symbols_per_day_median": float(per_day.median()),
        "symbols_per_day_min": int(per_day.min()), "symbols_per_day_max": int(per_day.max()),
        "distinct_symbols": int(elig.any(axis=0).sum()),
        "share_of_symbols_up3_per_day_median_pct": round(float(((ret >= 0.03) & elig).sum(axis=1).div(per_day).median() * 100), 1)}

    # 완벽한 예지 (참고용 이론 상한): 매일 시가에 그날 가장 많이 오를(또는 움직일) 종목을 안다고 가정, 1배, 종가 청산
    er = ret.where(elig)
    best_long = er.max(axis=1)
    best_any = er.abs().max(axis=1)
    best_up_intraday = ((H / O - 1)[keep]).where(elig).max(axis=1)    # 시가 매수 → 그날 최고가 매도
    cost = 2 * (cfg["backtest"]["taker_fee"] + cfg["backtest"]["slippage_bps"] / 10_000)
    bench = er.mean(axis=1)                                             # 무작위로 고른 종목의 기대값(동일가중 평균)
    btc_long = ret["BTCUSDT"]

    def comp(x: pd.Series) -> dict:
        x = x.dropna()
        lg = np.log1p(x - cost).sum()
        return {"days": int(len(x)), "mean_pct": round(x.mean() * 100, 2), "median_pct": round(x.median() * 100, 2),
                "min_pct": round(x.min() * 100, 2), "pct_days_ge_3": round((x >= 0.03).mean() * 100, 1),
                "compound_after_cost_log10": round(float(lg / math.log(10)), 1)}

    out["perfect_foresight_reference_only"] = {
        "cost_round_trip_pct": round(cost * 100, 3),
        "best_long_close": comp(best_long), "best_long_or_short_close": comp(best_any),
        "best_long_to_day_high": comp(best_up_intraday),
        "no_foresight_equal_weight_long": comp(bench), "btc_long_every_day": comp(btc_long)}
    _save("reality", out)
    return out


def mc(seed: int = 7, paths: int = 10_000, days: int = 365) -> dict:
    """거래는 서로 독립, 이기면 +b·f, 지면 −f (비용 없음). 파산 = 자산 ≤ 초기 10%."""
    rng = np.random.default_rng(seed)
    target = math.log(1.03)
    rows = []
    for p in (0.40, 0.45, 0.50, 0.55, 0.60):
        for b in (1.0, 1.5, 2.0, 3.0):
            for f in (0.05, 0.10, 0.20):
                g = p * math.log1p(b * f) + (1 - p) * math.log1p(-f)          # 거래당 로그 성장 기대값
                need = target / g if g > 0 else None                             # 하루 3% 중앙값에 필요한 거래 수
                row = {"win": p, "payoff": b, "risk": f, "edge_R": round(p * b - (1 - p), 3),
                       "log_growth_per_trade": round(g, 5),
                       "kelly_f": round(max(0.0, p - (1 - p) / b), 3),
                       "trades_per_day_for_3pct": None if need is None else round(need, 1)}
                for n in (1, 3):
                    k = days * n
                    wins = rng.random((paths, k)) < p
                    step = np.where(wins, math.log1p(b * f), math.log1p(-f))
                    path = np.cumsum(step, axis=1)
                    fin = np.exp(path[:, -1])
                    ruin = (path.min(axis=1) <= math.log(RUIN))
                    row[f"n{n}"] = {"median_x": float(np.median(fin)), "p05_x": float(np.quantile(fin, 0.05)),
                                    "p95_x": float(np.quantile(fin, 0.95)), "p_loss": round(float((fin < 1).mean()), 4),
                                    "p_ruin": round(float(ruin.mean()), 4),
                                    "p_3pct_daily": round(float((path[:, -1] >= days * target).mean()), 4)}
                rows.append(row)
    out = {"paths": paths, "days": days, "seed": seed, "rows": rows}
    _save("mc", out)
    return out


def mc_empirical(r: np.ndarray, per_day: float, fracs, seed=11, paths=20_000, days=365) -> list[dict]:
    """실제 거래 R 을 복원추출로 재표본(순서·동시 보유 무시, 독립 가정). 하루 거래 수는 포아송(평균 per_day)."""
    rng = np.random.default_rng(seed)
    out = []
    n_tr = rng.poisson(per_day * days, paths)
    for f in fracs:
        fin, ruin = np.empty(paths), np.zeros(paths, bool)
        for i in range(paths):
            x = rng.choice(r, n_tr[i]) * f
            lg = np.cumsum(np.log(np.clip(1 + x, 1e-12, None)))
            fin[i] = math.exp(lg[-1]) if len(lg) else 1.0
            ruin[i] = len(lg) > 0 and lg.min() <= math.log(RUIN)
        out.append({"risk": f, "median_x": float(np.median(fin)), "p05_x": float(np.quantile(fin, 0.05)),
                    "p95_x": float(np.quantile(fin, 0.95)), "p_loss": round(float((fin < 1).mean()), 4),
                    "p_ruin": round(float(ruin.mean()), 4),
                    "median_daily_pct": round((float(np.median(fin)) ** (1 / days) - 1) * 100, 3)})
    return out


# ───────────── B. 켈리·위험 단계별 포트폴리오 ─────────────

def kelly_from_r(r: np.ndarray) -> dict:
    """f* = argmax 평균 log(1 + f·R). R 은 1R = 계획 위험. f 는 거래당 위험(자산 비율)."""
    r = np.asarray(r, float)
    lo = float(r.min())
    fmax = min(1.0, 0.999 / -lo) if lo < 0 else 1.0
    grid = np.linspace(0, fmax, 20001)[1:]
    g = np.array([np.mean(np.log1p(f * r)) for f in grid])
    i = int(np.argmax(g))
    mu, var = float(r.mean()), float(r.var())
    return {"n": int(len(r)), "mean_r": round(mu, 4), "var_r": round(var, 3), "min_r": round(lo, 2),
            "max_r": round(float(r.max()), 2), "win": round(float((r > 0).mean()), 3),
            "kelly_f": round(float(grid[i]), 4) if g[i] > 0 else 0.0,
            "kelly_approx_mean_over_var": round(mu / var, 4) if var > 0 else None,
            "log_growth_at_kelly": float(g[i])}


def kelly(cfg: dict, name="daily_trend", params=None) -> dict:
    params = params or {"breakout_days": 20, "k": 3.0}
    bt = cfg["backtest"]
    keep, frames, fund, miss, s_ms, e_ms, bar_ms = research.load_phase(name, "train", cfg)
    tr = research.run_one(name, params, frames, fund, s_ms, e_ms, bar_ms, bt["taker_fee"], bt["slippage_bps"])
    r = np.array([t.r for t in tr])
    out = {"name": name, "params": params, "phase": "train", "universe": len(keep), **kelly_from_r(r)}
    capped = np.minimum(r, 10.0)
    out["kelly_r_capped_10"] = kelly_from_r(capped)["kelly_f"]
    out["trades_per_day"] = round(len(r) / 365, 2)
    out["mc_empirical"] = mc_empirical(r, 1.0, [0.01, 0.02, 0.05, 0.10, out["kelly_f"], out["kelly_f"] / 2])
    _save(f"kelly_{name}", out)
    return out


def daily_equity(curve: pd.DataFrame, capital: float) -> pd.Series:
    s = pd.Series(curve.equity.to_numpy(), index=pd.to_datetime(curve.ts - 1, unit="ms"))
    d = s.resample("D").last().dropna()
    return pd.concat([pd.Series([capital], index=[d.index[0] - pd.Timedelta(days=1)]), d])


def block_bootstrap_ruin(daily_ret: np.ndarray, days=365, paths=10_000, block=10, seed=3) -> dict:
    """일간 수익률을 10일 묶음으로 이어 붙여 1년 경로를 만든다(변동성 뭉침을 조금 보존)."""
    rng = np.random.default_rng(seed)
    n = len(daily_ret)
    lr = np.log(np.clip(1 + daily_ret, 1e-12, None))
    nb = math.ceil(days / block)
    starts = rng.integers(0, n - block + 1, (paths, nb))
    idx = (starts[:, :, None] + np.arange(block)).reshape(paths, -1)[:, :days]
    path = np.cumsum(lr[idx], axis=1)
    fin = np.exp(path[:, -1])
    return {"p_ruin": round(float((path.min(axis=1) <= math.log(RUIN)).mean()), 4),
            "p_loss": round(float((fin < 1).mean()), 4), "median_x": round(float(np.median(fin)), 3),
            "p05_x": round(float(np.quantile(fin, 0.05)), 3), "p95_x": round(float(np.quantile(fin, 0.95)), 3),
            "p_half": round(float((path.min(axis=1) <= math.log(0.5)).mean()), 4)}


def pf_levels(cfg: dict, name: str, params: dict, kelly_f: float | None, phases=("train", "valid"),
              seeds: int = 10, min_qv: float | None = None) -> dict:
    from . import portfolio as pf
    bt = cfg["backtest"]
    fee, slip = bt["taker_fee"], bt["slippage_bps"]
    _, sim = pf.load_profiles(cfg["risk"])
    levels = [(f"{int(x * 100)}%", x) for x in RISK_LEVELS]
    if kelly_f:
        levels += [("켈리 1배", kelly_f), ("켈리 0.5배", kelly_f / 2)]
    min_qv = cfg["universe"]["min_quote_volume_24h"] if min_qv is None else min_qv
    out = {"name": name, "params": params, "frame": AGGR_FRAME, "min_qv_24h": min_qv, "kelly_f_train": kelly_f,
           "phases": {}}
    for ph in phases:
        keep, frames, fund, miss, s_ms, e_ms, bar_ms = research.load_phase(name, ph, cfg)
        frames = {s: df[df.index < e_ms] for s, df in frames.items()}
        funding = research.to_portfolio_funding(fund)
        mk = pf.prepare_market(frames, REGISTRY[name](**params), bar_ms, start_ms=s_ms)
        po = {"universe": len(keep), "funding_missing_months": miss, "levels": []}
        for label, f in levels:
            rc = {**cfg["risk"], **AGGR_FRAME, "risk_per_trade": f}
            kw = dict(capital=10_000.0, fee=fee, slip_bps=slip, funding=funding, min_qv_24h=min_qv,
                      mmr=sim.get("maintenance_margin_rate", 0.01), min_notional=sim.get("min_notional", 5.0))
            res = pf.simulate(mk, rc, **kw)
            m = pf.metrics(res)
            eq = daily_equity(res.curve, 10_000.0)
            dr = eq.pct_change().dropna().to_numpy()
            ndays = len(dr)
            final = float(eq.iloc[-1])
            rnd = [pf.simulate(mk, rc, **kw, order_seed=k) for k in range(seeds)]
            rnd_final = [float(x.curve.equity.iloc[-1]) for x in rnd]
            rnd_min = [float(x.curve.equity.min()) for x in rnd]
            pnl = np.array([t.pnl for t in res.trades])
            gp, gl = pnl[pnl > 0].sum(), -pnl[pnl < 0].sum()
            row = {"label": label, "risk": round(f, 4), "final": round(final, 0),
                   "geo_daily_pct": round(((max(final, 1e-9) / 10_000) ** (1 / ndays) - 1) * 100, 3),
                   "arith_daily_pct": round(float(dr.mean()) * 100, 3),
                   "best_day_pct": round(float(dr.max()) * 100, 1), "worst_day_pct": round(float(dr.min()) * 100, 1),
                   "days_ge_3pct": round(float((dr >= 0.03).mean()) * 100, 1),
                   "max_dd_pct": m["max_dd_pct"], "min_equity": round(float(eq.min()), 0),
                   "ruined": bool(eq.min() <= RUIN * 10_000), "trades": m["trades"], "win_rate": m["win_rate"],
                   "pf_usd": round(gp / gl, 2) if gl > 0 else None,
                   "liquidations": m["exits"].get("강제청산", 0), "max_open_seen": m["max_open_seen"],
                   "max_lev_used": max((t.leverage for t in res.trades), default=0),
                   "random_final_median": round(float(np.median(rnd_final)), 0),
                   "random_final_min": round(min(rnd_final), 0), "random_final_max": round(max(rnd_final), 0),
                   "random_ruined": int(sum(x <= RUIN * 10_000 for x in rnd_min)),
                   "bootstrap": block_bootstrap_ruin(dr)}
            po["levels"].append(row)
            print(ph, json.dumps({k: row[k] for k in ("label", "final", "geo_daily_pct", "max_dd_pct", "ruined",
                                                       "trades", "pf_usd", "liquidations", "random_final_median")},
                                 ensure_ascii=False), row["bootstrap"], flush=True)
        out["phases"][ph] = po
    _save(f"pf_{name}", out)
    return out


def main(argv=None):
    ap = argparse.ArgumentParser(prog="trading.aggressive")
    ap.add_argument("cmd", choices=["reality", "mc", "kelly", "pf"])
    ap.add_argument("name", nargs="?", default="daily_trend")
    ap.add_argument("--params", default='{"breakout_days": 20, "k": 3.0}')
    ap.add_argument("--kelly", type=float, default=None, help="pf: 학습 기간에서 계산한 켈리 비율")
    ap.add_argument("--phases", default="train,valid")
    ap.add_argument("--min-qv", type=float, default=None, help="pf: 진입 때 24h 거래대금 필터(기본 config 값)")
    a = ap.parse_args(argv)
    cfg = load_config()
    if a.cmd == "reality":
        print(json.dumps(reality(cfg), ensure_ascii=False, indent=1))
    elif a.cmd == "mc":
        o = mc()
        for r in o["rows"]:
            print(json.dumps(r, ensure_ascii=False))
    elif a.cmd == "kelly":
        print(json.dumps(kelly(cfg, a.name, json.loads(a.params)), ensure_ascii=False, indent=1))
    else:
        pf_levels(cfg, a.name, json.loads(a.params), a.kelly, tuple(a.phases.split(",")), min_qv=a.min_qv)


if __name__ == "__main__":
    main()
