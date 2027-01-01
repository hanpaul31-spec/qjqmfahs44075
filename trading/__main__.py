"""명령어: python -m trading <명령>

  universe              거래 대상 종목 목록 (공개 데이터, 키 불필요)
  backtest [--top N]    거래대금 상위 N개 종목으로 백테스트 (키 불필요)
  backtest --source archive [--top N] [--start 2025-01] [--end 2026-12]
                        바이낸스 공개 과거 데이터(data.binance.vision)로 백테스트.
                        --top 을 안 주면 거래대금 기준 통과 종목 전부
  portfolio --source archive [--strategy 이름] [--profiles all|키,키] [--start --end --capital]
                        한 계좌(달러) 포트폴리오 백테스트: 동시 포지션·증거금·하루 손실·낙폭 중단·복리·펀딩비.
                        --profiles all 이면 config/risk_profiles.yaml 의 프로필 전부 비교 (config 는 안 바꿈)
  check                 API 키·잔고·선물 권한 점검
  scan                  지금 신호가 있는 종목과 주문 계획만 보기 (주문 안 냄)
  run --live [--loop]   실전 주문. --loop 이면 봉이 닫힐 때마다 반복
  status                자산·포지션·위험 상태
  kill                  비상 정지: 주문 전부 취소 + 포지션 전부 청산
  resume                최대 낙폭 중단 해제 (회장 승인 후)
"""
from __future__ import annotations

import argparse
import json
import sys
import time

from . import journal
from .config import STOP_FILE, load_config


def main(argv=None):
    ap = argparse.ArgumentParser(prog="trading", description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("cmd", choices=["universe", "backtest", "portfolio", "check", "scan", "run", "status", "kill", "resume"])
    ap.add_argument("--top", type=int, default=None, help="종목 수 (api 기본 20, archive 기본 전부)")
    ap.add_argument("--source", choices=["api", "archive"], default="api", help="backtest 데이터 출처")
    ap.add_argument("--start", default="2025-01", help="archive 시작 월")
    ap.add_argument("--end", default=None, help="archive 끝 월 (기본: 이번 달 직전 달)")
    ap.add_argument("--strategy", default=None, help="portfolio: 전략 이름 (기본 config). config 와 같은 이름이면 config params 사용")
    ap.add_argument("--profiles", default=None, help="portfolio: all 또는 프로필 키(쉼표). 없으면 현재 config risk")
    ap.add_argument("--capital", type=float, default=10_000.0, help="portfolio: 초기 자산 USDT")
    ap.add_argument("--same-side-risk", type=float, default=None, help="portfolio: 같은 방향 위험 합계 상한(자산 비율)")
    ap.add_argument("--no-funding", action="store_true", help="portfolio: 펀딩비 파일을 받지 않음(0 으로 계산)")
    ap.add_argument("--live", action="store_true", help="실제 주문을 낸다")
    ap.add_argument("--loop", action="store_true")
    a = ap.parse_args(argv)
    cfg = load_config()

    if a.cmd != "portfolio":
        from .exchange import connect

    if a.cmd == "universe":
        from .universe import select
        syms = select(connect(), cfg)
        print(f"거래 대상 {len(syms)}개 (24h 거래대금 ≥ {cfg['universe']['min_quote_volume_24h']:,}):")
        print("\n".join(syms))

    elif a.cmd == "portfolio":
        if a.source != "archive":
            sys.exit("portfolio 는 --source archive 만 지원합니다 (바이낸스 API 지역 제한)")
        _portfolio_archive(a, cfg)

    elif a.cmd == "backtest" and a.source == "archive":
        _backtest_archive(a, cfg)

    elif a.cmd == "backtest":
        a.top = a.top or 20
        from .backtest import run_symbol, summarize, to_frame
        from .data import cached
        from .strategies import build
        from .universe import select
        ex, strat, bt = connect(), build(cfg), cfg["backtest"]
        allt = []
        for sym in select(ex, cfg)[: a.top]:
            df = cached(ex, sym, cfg["strategy"]["timeframe"], bt["history_bars"])
            t = run_symbol(df, strat, sym, bt["taker_fee"], bt["slippage_bps"])
            print(f"{sym:28s} {summarize(t)}")
            allt += t
        res = summarize(allt)
        print("\n전체:", res)
        journal.log("backtest", strategy=strat.name, top=a.top, **res)
        if allt:
            from .config import DATA_DIR
            DATA_DIR.mkdir(exist_ok=True)
            to_frame(allt).to_csv(DATA_DIR / "backtest_trades.csv", index=False)

    elif a.cmd == "check":
        from .executor import equity_and_positions
        ex = connect(private=True)
        eq, pos, used = equity_and_positions(ex, cfg["exchange"]["quotes"])
        print(f"연결 OK. 선물 자산 {eq:,.2f} / 포지션 {len(pos)}개 / 사용 증거금 {used:,.2f}")

    elif a.cmd == "status":
        from .executor import equity_and_positions
        from .risk import RiskState
        ex = connect(private=True)
        eq, pos, used = equity_and_positions(ex, cfg["exchange"]["quotes"])
        st = RiskState(); st.update(eq)
        print(f"자산 {eq:,.2f}  사용 증거금 {used:,.2f}  STOP 파일: {STOP_FILE.exists()}")
        print("위험 상태:", json.dumps(st.s, ensure_ascii=False))
        for p in pos:
            print(f"  {p['symbol']} {p.get('side')} {p.get('contracts')} 진입 {p.get('entryPrice')} 미실현 {p.get('unrealizedPnl')}")

    elif a.cmd in ("scan", "run"):
        from .executor import run_once
        live = a.cmd == "run" and a.live and cfg.get("mode") == "live"
        if a.cmd == "run" and not live:
            sys.exit("실전 주문은 'run --live' 로만 실행됩니다 (config mode: live 필요). 계획만 보려면 'scan'.")
        ex = connect(private=True)
        while True:
            acts = run_once(ex, cfg, live)
            print(json.dumps(acts, ensure_ascii=False, indent=2) if acts else "신호 없음 / 진입 없음")
            if not a.loop:
                break
            tf = ex.parse_timeframe(cfg["strategy"]["timeframe"])
            wait = tf - (time.time() % tf) + 30        # 다음 봉 마감 30초 뒤
            time.sleep(wait)

    elif a.cmd == "kill":
        from .executor import kill_all
        STOP_FILE.write_text("kill 실행으로 생성. 지우면 신규 진입 재개.\n")
        closed = kill_all(connect(private=True), cfg)
        print("청산:", closed or "포지션 없음", "/ STOP 파일 생성(신규 진입 중단)")

    elif a.cmd == "resume":
        from .risk import RiskState
        RiskState().resume()
        print("최대 낙폭 중단 해제. STOP 파일이 있으면 직접 지워야 진입이 재개됩니다.")


def _backtest_archive(a, cfg):
    import pandas as pd

    from . import archive
    from .backtest import report, run_symbol, summarize, to_frame
    from .config import DATA_DIR
    from .strategies import build

    tf, bt, u = cfg["strategy"]["timeframe"], cfg["backtest"], cfg["universe"]
    end = a.end or (pd.Timestamp.now("UTC").tz_localize(None).to_period("M") - 1).strftime("%Y-%m")
    screen_m = archive.latest_month(tf, start=a.start, end=end)
    syms = [s for s in archive.list_symbols(cfg["exchange"]["quotes"]) if s not in set(u.get("exclude", []))]
    keep = archive.screen(syms, tf, screen_m, u["min_quote_volume_24h"])
    print(f"무기한 {len(syms)}개 중 {screen_m} 일평균 거래대금 ≥ {u['min_quote_volume_24h']:,}: {len(keep)}개")
    if a.top:
        keep = keep[: a.top]
    strat = build(cfg)
    data = archive.load_many([s for s, _ in keep], tf, archive.months(a.start, end))
    allt, skipped = [], []
    for sym, qv in keep:
        df = data[sym]
        if len(df) <= strat.warmup + 1:
            skipped.append(sym)
            continue
        t = run_symbol(df, strat, sym, bt["taker_fee"], bt["slippage_bps"])
        print(f"{sym:22s} 봉 {len(df):5d}  일평균 {qv / 1e6:8.1f}M  {summarize(t)}")
        allt += t
    print(f"\n봉 부족(≤ warmup {strat.warmup})으로 제외: {len(skipped)}개 {' '.join(skipped)}")
    grp = lambda s: "TradFi" if archive.is_tradfi(s) else "코인"
    rep = report(allt, grp, cfg["risk"]["risk_per_trade"] * 100)
    print(json.dumps(rep, ensure_ascii=False, indent=1, default=str))
    journal.log("backtest", strategy=strat.name, source="archive", top=a.top, start=a.start, end=end, **rep["전체"])
    if allt:
        DATA_DIR.mkdir(exist_ok=True)
        to_frame(allt).to_csv(DATA_DIR / "backtest_trades_archive.csv", index=False)


def _archive_universe(a, cfg):
    """backtest --source archive 와 같은 종목 선정 (선정 월 일평균 거래대금 ≥ 기준, 내림차순)."""
    import pandas as pd

    from . import archive
    tf, u = cfg["strategy"]["timeframe"], cfg["universe"]
    end = a.end or (pd.Timestamp.now("UTC").tz_localize(None).to_period("M") - 1).strftime("%Y-%m")
    screen_m = archive.latest_month(tf, start=a.start, end=end)
    syms = [s for s in archive.list_symbols(cfg["exchange"]["quotes"]) if s not in set(u.get("exclude", []))]
    keep = archive.screen(syms, tf, screen_m, u["min_quote_volume_24h"])
    print(f"무기한 {len(syms)}개 중 {screen_m} 일평균 거래대금 ≥ {u['min_quote_volume_24h']:,}: {len(keep)}개")
    if a.top:
        keep = keep[: a.top]
    data = archive.load_many([s for s, _ in keep], tf, archive.months(a.start, end))
    return data, end


def _portfolio_archive(a, cfg):
    import copy

    import pandas as pd

    from . import portfolio as pf
    from .config import DATA_DIR
    from .strategies import build

    cfg = copy.deepcopy(cfg)
    if a.strategy and a.strategy != cfg["strategy"]["name"]:
        cfg["strategy"] = {**cfg["strategy"], "name": a.strategy, "params": {}}
    strat, bt, tf = build(cfg), cfg["backtest"], cfg["strategy"]["timeframe"]
    profiles, sim = pf.pick_profiles(a.profiles, cfg["risk"])
    data, end = _archive_universe(a, cfg)
    funding, cov = ({}, None)
    if not a.no_funding:
        print("펀딩비 파일 받는 중 (data.binance.vision monthly/fundingRate, 캐시 사용)...")
        funding, cov = pf.load_funding(data)
    flabel = pf.funding_label(cov)
    print(f"{flabel}  {cov or ''}")
    mk = pf.prepare_market(data, strat, pf.TF_MS[tf])
    same = a.same_side_risk if a.same_side_risk is not None else sim.get("same_side_risk_limit")
    print(f"전략 {strat.name} · 종목 {len(mk.bars)}개 · 봉 시각 {len(mk.timeline)}개 · 초기 자산 {a.capital:,.0f} USDT"
          f" · 같은 방향 위험 한도 {same if same is not None else '끔'}")
    DATA_DIR.mkdir(exist_ok=True)
    rows = []
    for key, rc in profiles.items():
        res = pf.simulate(mk, rc, a.capital, bt["taker_fee"], bt["slippage_bps"], funding,
                          cfg["universe"]["min_quote_volume_24h"], same,
                          sim.get("maintenance_margin_rate", 0.01), sim.get("min_notional", 5.0))
        m = pf.metrics(res)
        m["funding_label"] = flabel
        print(f"\n=== {rc.get('label', key)} ({key}) ===")
        print(json.dumps(m, ensure_ascii=False, indent=1, default=str))
        print("월별 수익률 %:")
        print(pf.monthly_returns(res).to_string())
        base = f"portfolio_{strat.name}_{key}"
        res.curve.assign(time=pd.to_datetime(res.curve.ts, unit="ms")).to_csv(DATA_DIR / f"{base}_equity.csv", index=False)
        pf.trades_frame(res).to_csv(DATA_DIR / f"{base}_trades.csv", index=False)
        journal.log("portfolio", strategy=strat.name, profile=key, start=a.start, end=end,
                    **{k: v for k, v in m.items() if k not in ("exits", "skips")})
        rows.append({"프로필": rc.get("label", key), "최종자산": m.get("final_equity"),
                     "총수익%": m.get("total_return_pct"), "CAGR%": m.get("cagr_pct"),
                     "최대낙폭%": m.get("max_dd_pct"), "거래": m.get("trades"), "승률": m.get("win_rate"),
                     "최장연속손절": m.get("longest_stop_streak"), "중단": m.get("halted") or "없음",
                     "수수료": m.get("fees"), "펀딩": m.get("funding")})
    print(f"\n=== 비교 ({flabel}) ===")
    print(pd.DataFrame(rows).to_string(index=False))
    print(f"자산 곡선·거래 목록: {DATA_DIR}/portfolio_{strat.name}_<프로필>_equity.csv / _trades.csv")


if __name__ == "__main__":
    main()
