"""명령어: python -m trading <명령>

  universe              거래 대상 종목 목록 (공개 데이터, 키 불필요)
  backtest [--top N]    거래대금 상위 N개 종목으로 백테스트 (키 불필요)
  backtest --source archive [--top N] [--start 2025-01] [--end 2026-12]
                        바이낸스 공개 과거 데이터(data.binance.vision)로 백테스트.
                        --top 을 안 주면 거래대금 기준 통과 종목 전부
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
    ap.add_argument("cmd", choices=["universe", "backtest", "check", "scan", "run", "status", "kill", "resume"])
    ap.add_argument("--top", type=int, default=None, help="종목 수 (api 기본 20, archive 기본 전부)")
    ap.add_argument("--source", choices=["api", "archive"], default="api", help="backtest 데이터 출처")
    ap.add_argument("--start", default="2025-01", help="archive 시작 월")
    ap.add_argument("--end", default=None, help="archive 끝 월 (기본: 이번 달 직전 달)")
    ap.add_argument("--live", action="store_true", help="실제 주문을 낸다")
    ap.add_argument("--loop", action="store_true")
    a = ap.parse_args(argv)
    cfg = load_config()

    from .exchange import connect

    if a.cmd == "universe":
        from .universe import select
        syms = select(connect(), cfg)
        print(f"거래 대상 {len(syms)}개 (24h 거래대금 ≥ {cfg['universe']['min_quote_volume_24h']:,}):")
        print("\n".join(syms))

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


if __name__ == "__main__":
    main()
