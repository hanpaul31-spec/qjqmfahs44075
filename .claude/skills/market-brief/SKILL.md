---
name: market-brief
description: 시황 브리핑. 리서치팀 시황 조사와 리스크팀 점검을 병렬로 맡기고, 회장에게 오늘 시장과 운용 주의점을 짧게 보고한다.
---
# 시황 브리핑

1. 한 메시지에서 병렬로 맡긴다:
   - `market-analyst`: 오늘 날짜 `company/reports/YYYY-MM-DD_시황.md` 작성.
   - `risk-manager`: `config/config.yaml` 과 최근 보고서·매매일지를 보고 오늘 위험 주의점 5줄 이내(`company/reports/YYYY-MM-DD_리스크.md`).
2. `company/board.md` 에 브리핑 완료를 기록한다(pm 에게 맡겨도 된다).
3. 커밋·푸시.
4. 회장 보고(5줄 이내): 시장 국면, 전략에 유리/불리, 위험 신호, 회장이 할 일(있으면).
