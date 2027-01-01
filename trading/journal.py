"""모든 판단·주문을 logs/journal.jsonl 에 남긴다 (키·비밀값은 기록하지 않음)."""
from __future__ import annotations

import json
from datetime import datetime, timezone

from .config import LOG_DIR


def log(kind: str, **fields):
    LOG_DIR.mkdir(parents=True, exist_ok=True)
    rec = {"ts": datetime.now(timezone.utc).isoformat(timespec="seconds"), "kind": kind, **fields}
    with open(LOG_DIR / "journal.jsonl", "a", encoding="utf-8") as f:
        f.write(json.dumps(rec, ensure_ascii=False, default=str) + "\n")
    return rec
