"""ingest/build_snapshot.py — 一键：多源 → 归一 → 去重 → 逐日不可变快照 + football.db

用法:
  python3 -m ingest.build_snapshot --since 2026-11-01 --until 2026-12-17
  python3 -m ingest.build_snapshot --since 2026-11-01 --force     # 覆盖已存在快照
"""
from __future__ import annotations

import argparse
import json
import sys
from collections import OrderedDict
from pathlib import Path

from ingest.align import dedup, normalize
from ingest.sources import legacy_bridge as LB
from ingest.snapshots import writer

ROOT = Path(__file__).resolve().parent.parent


def build(since=None, until=None, force=False, write_db=True):
    res = LB.read_results()
    bd = normalize.bd_handicaps(LB.read_bjdc_pool())
    jz = normalize.jz_handicaps(LB.read_jingcai_onsale())
    wm = LB.watermark()
    facts = normalize.normalize_results(res, bd_by_key=bd, jz_by_sid=jz)
    n_all = len(facts)
    if since:
        facts = [f for f in facts if (f.get("date") or "") >= since]
    if until:
        facts = [f for f in facts if (f.get("date") or "") <= until]
    kept, dropped = dedup.dedup_same_match(facts)

    by_date = OrderedDict()
    for f in kept:
        by_date.setdefault(f.get("date"), []).append(f)
    snaps = [writer.write_snapshot(d, rows, watermark=wm, force=force) for d, rows in by_date.items()]

    report = {"total_in_source": n_all, "in_window": len(facts), "after_dedup": len(kept),
              "dropped_dups": len(dropped), "dates": len(by_date),
              "watermark": wm,
              "snapshots": {"written": sum(1 for s in snaps if s["status"] == "written"),
                            "unchanged": sum(1 for s in snaps if s["status"] == "unchanged"),
                            "refused": sum(1 for s in snaps if s["status"] == "refused_immutable")},
              "refused_dates": [s["date"] for s in snaps if s["status"] == "refused_immutable"],
              "market_coverage": {}}
    for f in kept:
        for k in (f.get("markets") or {}):
            report["market_coverage"][k] = report["market_coverage"].get(k, 0) + 1
    if write_db:
        from ingest import db as dbmod
        report["db"] = dbmod.load_facts(kept, run_meta={"watermark": wm, "since": since, "until": until})
    (ROOT / "dist").mkdir(exist_ok=True)
    (ROOT / "dist" / "ingest_report.json").write_text(json.dumps(report, ensure_ascii=False, indent=1))
    return report


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--since")
    ap.add_argument("--until")
    ap.add_argument("--force", action="store_true")
    ap.add_argument("--no-db", action="store_true")
    a = ap.parse_args(argv)
    r = build(a.since, a.until, a.force, write_db=not a.no_db)
    print(json.dumps({k: v for k, v in r.items() if k != "snapshots"}, ensure_ascii=False))
    print(json.dumps(r["snapshots"], ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
