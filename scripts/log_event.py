#!/usr/bin/env python3
"""회사에서 일어난 일을 company/events.jsonl 에 한 줄씩 기록한다.
가상 오피스(office/index.html)는 이 기록을 애니메이션으로 재생한다.

예)
  scripts/log_event.py meeting_start --kind daily --text "일일 스탠드업 시작"
  scripts/log_event.py report --who planner --text "기획안 초안 완료, 오늘 검수 예정"
  scripts/log_event.py project_new --project P-20261217-latte --title "딸기라떼 쇼츠"
  scripts/log_event.py delegate --who writer --project P-20261217-latte --stage 대본 --text "기획안 기준 45초 대본"
  scripts/log_event.py submit --who writer --project P-20261217-latte --file 02_대본.md --text "대본 제출"
  scripts/log_event.py review --who qa-reviewer --project P-20261217-latte --stage 대본 --verdict 반려 --text "훅이 3초를 넘음"
  scripts/log_event.py project_done --project P-20261217-latte
  scripts/log_event.py project_cancel --project P-20261217-latte --text "회장 지시로 폐기"
  scripts/log_event.py meeting_end
  scripts/log_event.py note --who ceo --text "회장님께 결재 요청 올림"

who: ceo planner writer director art-director editor marketer qa-reviewer pm
stage: 기획 대본 콘티·아트 편집·마케팅 최종검수
verdict: 승인 조건부승인 반려
"""
import argparse, json, pathlib, datetime

TYPES = ["meeting_start", "report", "meeting_end", "project_new", "delegate",
         "submit", "review", "project_done", "project_cancel", "idea", "note"]
p = argparse.ArgumentParser()
p.add_argument("type", choices=TYPES)
for f in ["who", "project", "title", "stage", "verdict", "file", "kind", "text"]:
    p.add_argument("--" + f)
a = p.parse_args()

e = {"t": datetime.datetime.now().astimezone().isoformat(timespec="seconds"), "type": a.type}
for f in ["who", "project", "title", "stage", "verdict", "file", "kind", "text"]:
    v = getattr(a, f)
    if v:
        e[f] = v.replace("조건부 승인", "조건부승인") if f == "verdict" else v
path = pathlib.Path(__file__).resolve().parent.parent / "company" / "events.jsonl"
with path.open("a", encoding="utf-8") as fh:
    fh.write(json.dumps(e, ensure_ascii=False) + "\n")
print("기록:", e["type"], e.get("who", ""), e.get("text", ""))
