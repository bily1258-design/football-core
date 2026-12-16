#!/usr/bin/env python3
"""evaluate/clv_snapshot/clv_snapshot.py — 赔率快照（append-only，CLV 的历史底座）。

每个 run 落一份快照：evaluate/clv_snapshot/snapshots/<水位戳>.json
已存在的文件一律跳过（事实层不可变语义），绝不覆盖。
用法：python3 evaluate/clv_snapshot/clv_snapshot.py --since 2026-12-10 --until 2026-12-17
"""
from __future__ import annotations

import argparse
import json
import sqlite3
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
DB = ROOT / "ingest" / "football.db"
DIR = ROOT / "evaluate" / "clv_snapshot" / "snapshots"


def implied(odds):
    if not odds or len(odds) != 3 or not all(odds):
        return None
    inv = [1.0 / float(o) for o in odds]
    s = sum(inv)
    return [round(x / s, 4) for x in inv]


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--since", default="2026-12-10")
    ap.add_argument("--until", default="2026-12-17")
    ap.add_argument("--stamp", default=None, help="水位戳（默认用 UTC 时间戳）")
    a = ap.parse_args()

    from datetime import datetime, timezone
    stamp = a.stamp or datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    DIR.mkdir(parents=True, exist_ok=True)
    out = DIR / f"{stamp}.json"
    if out.exists():
        print(json.dumps({"status": "skip", "reason": "snapshot 已存在（append-only 不覆盖）",
                          "path": str(out)}, ensure_ascii=False))
        return 0

    con = sqlite3.connect(str(DB))
    rows = con.execute(
        "select fid, date, match_time, markets_json from facts where date>=? and date<=? order by fid",
        (a.since, a.until)).fetchall()
    con.close()

    snap = {}
    for fid, date, mt, mj in rows:
        m = json.loads(mj or "{}")
        odds = (m.get("1x2") or {}).get("odds")
        snap[fid] = {"date": date, "match_time": mt, "odds": odds,
                     "implied": implied(odds),
                     "ah": (m.get("ah") or {}).get("handicap")}
    body = {"stamp": stamp, "window": [a.since, a.until], "n": len(snap), "fids": snap}
    out.write_text(json.dumps(body, ensure_ascii=False, sort_keys=True), encoding="utf-8")
    print(json.dumps({"status": "ok", "path": str(out), "n": len(snap)}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
