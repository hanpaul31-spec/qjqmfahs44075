#!/usr/bin/env python3
"""company/events.jsonl 을 가상 오피스 페이지(office/index.html)에 넣는다.
회의·제작이 끝날 때마다 실행해서 커밋하면 오피스가 최신 상태가 된다."""
import json, pathlib, re, datetime

root = pathlib.Path(__file__).resolve().parent.parent
events = []
src = root / "company" / "events.jsonl"
if src.exists():
    for n, line in enumerate(src.read_text(encoding="utf-8").splitlines(), 1):
        line = line.strip()
        if not line:
            continue
        try:
            events.append(json.loads(line))
        except json.JSONDecodeError:
            print(f"경고: events.jsonl {n}번째 줄을 건너뜀 (JSON 아님)")

state = {"generated_at": datetime.datetime.now().astimezone().isoformat(timespec="seconds"),
         "events": events}
blob = json.dumps(state, ensure_ascii=False).replace("</", "<\\/")
page = root / "office" / "index.html"
html = page.read_text(encoding="utf-8")
new, n = re.subn(r'(<script id="state" type="application/json">).*?(</script>)',
                 lambda m: m.group(1) + blob + m.group(2), html, count=1, flags=re.S)
if n != 1:
    raise SystemExit("office/index.html 에서 state 스크립트를 찾지 못했습니다")
page.write_text(new, encoding="utf-8")
print(f"가상 오피스 갱신: 이벤트 {len(events)}건")
