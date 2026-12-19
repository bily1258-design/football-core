"""ingest/backfill_scores.py — 历史日「只补比分」旁路（fid 空间安全版）。

为什么需要它：--source net 的历史日走 500 完场页（**500 fid 空间**），与已建快照里的
titan fid 空间不一致，重跑历史日会产生同场不同 fid 的重复行（跨日双计）。所以生产链的
net 只跑「今天..+1」，历史快照保持不可变；但历史日仍有少量晚场比分在快照里是空的
（快照冻结后不会自己补）。titan 完场页（bf.titan007.com/football/Over_YYYYMMDD.htm）
给的是 titan sId + 终场比分，与快照 fid 同空间 → 可以只更新 DB 派生层的 score，
不碰不可变快照、不引入新 fid。

边界：只 UPDATE 已有 fid 且 score 为空的行；不新增行、不改盘口/时间。
用法：python3 ingest/backfill_scores.py [--since YYYY-MM-DD] [--until YYYY-MM-DD] [--dry]
"""
from __future__ import annotations

import argparse
import sqlite3
import sys
from datetime import date as _d, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DB = ROOT / "ingest" / "football.db"


def backfill(since: str, until: str, dry: bool = False) -> dict:
    sys.path.insert(0, str(ROOT))
    from ingest.sources import overpage

    con = sqlite3.connect(DB)
    cur = con.cursor()
    out = {"dates": [], "filled": 0, "miss": [], "candidates": 0}
    d0, d1 = _d.fromisoformat(since), _d.fromisoformat(until)
    day = d0
    while day <= d1:
        ds = day.isoformat()
        day += timedelta(days=1)
        try:
            rows = overpage.fetch_over(ds)
        except Exception as e:                                  # 网络失败只记不改
            out["dates"].append({"date": ds, "error": str(e)[:120]})
            continue
        n_cand, n_fill, miss = 0, 0, []
        for r in rows:
            sc = (r.get("score") or "").strip()
            if not sc:
                continue
            row = cur.execute("SELECT score FROM facts WHERE fid=?", (r["fid"],)).fetchone()
            if row is None:
                continue                                        # 不在我们的 fid 空间(非本仓场次)
            n_cand += 1
            if (row[0] or "").strip():
                continue                                        # 已有比分不动
            if not dry:
                cur.execute("UPDATE facts SET score=? WHERE fid=?", (sc, r["fid"]))
            n_fill += 1
            miss.append(r["fid"])
        out["candidates"] += n_cand
        out["filled"] += n_fill
        out["miss"].extend(miss)
        out["dates"].append({"date": ds, "rows": len(rows), "cand": n_cand, "filled": n_fill,
                             "fids": miss[:10]})
    if not dry:
        con.commit()
    con.close()
    return out


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="历史日只补比分(titan 完场页, fid 空间安全)")
    ap.add_argument("--since", default=(_d.today() - timedelta(days=4)).isoformat())
    ap.add_argument("--until", default=(_d.today() - timedelta(days=1)).isoformat())
    ap.add_argument("--dry", action="store_true")
    a = ap.parse_args(argv)
    r = backfill(a.since, a.until, dry=a.dry)
    import json
    print(json.dumps({"since": a.since, "until": a.until, "dry": a.dry,
                      "filled": r["filled"], "candidates": r["candidates"],
                      "dates": r["dates"]}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
