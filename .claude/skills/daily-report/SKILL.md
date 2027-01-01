---
name: daily-report
description: 일일 운용 보고. 회장이 붙여 넣은 status·journal 출력으로 트레이딩팀이 매매일지를 쓰고, 이상이 있으면 즉시 보고한다.
---
# 일일 운용 보고

1. 회장 메시지에 `python -m trading status` 출력이나 `logs/journal.jsonl` 내용이 없으면, 그것을 붙여 달라고 요청하고 멈춘다(숫자를 지어내지 않는다).
2. `trader` 에게 매매일지 작성을 맡긴다(`company/reports/YYYY-MM-DD_매매일지.md`).
3. 일지에 **긴급**이 있으면 `risk-manager` 에게 즉시 검토를 맡기고, 회장에게 맨 먼저 알린다(조치 명령은 제안만).
4. pm 에게 보드 갱신을 맡긴다. 커밋·푸시.
5. 회장 보고: 오늘 손익(R·금액), 포지션, 이상 여부, 결정할 것.
