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


def implied2(hw, aw):
    """两向（让球盘）隐含概率：水位 1x2 各自倒数归一。任一侧缺失返回 None。"""
    if not hw or not aw:
        return None
    ih, ia = 1.0 / float(hw), 1.0 / float(aw)
    s = ih + ia
    return [round(ih / s, 4), round(ia / s, 4)]


def fetch_ah(up):
    """抓 500 皇冠盘(hg)水位 → {fid: {book, handicap, home_water, away_water, implied, match}}。

    hg 频道的盘口/水位出自皇冠盘，与之同源，才配算 CLV；对齐键沿用 odds500
    的 fid→竞彩编号→规范队名三条（缺一不猜）。对不上的场次如实留空，不编数。
    """
    meta = {"n_rows": 0, "n_ok": 0, "err": None}
    try:
        sys.path.insert(0, str(ROOT))
        from ingest.sources import odds500
    except Exception as e:  # pragma: no cover
        meta["err"] = f"import: {e}"
        return {}, meta
    rows, seen = [], set()
    for d in sorted({u[1] for u in up if u[1]}):
        try:
            got = odds500.fetch_window(d, span=1) or []
        except Exception as e:
            meta["err"] = str(e)
            got = []
        for r in got:
            k = (str(r.get("fid") or ""), str(r.get("home") or ""), str(r.get("away") or ""))
            if k in seen:
                continue
            seen.add(k)
            rows.append(r)
    meta["n_rows"] = len(rows)
    if not rows:
        return {}, meta
    by_fid = {str(r["fid"]): r for r in rows if r.get("fid")}
    by_code = {(str(r.get("date") or ""), str(r.get("code") or "")): r
               for r in rows if r.get("code")}
    by_name = odds500._name_idx(rows)
    out = {}
    for fid, date, mt, home, away in up:
        r, how = odds500._lookup_row(
            {"fid": fid, "date": date, "home": home, "away": away},
            by_fid, by_code, by_name)
        hg = ((r or {}).get("asian") or {}).get("hg") or {}
        hw, aw = hg.get("home_water"), hg.get("away_water")
        if hg.get("handicap") is None or hw in (None, "") or aw in (None, ""):
            continue
        imp = implied2(hw, aw)
        if not imp:
            continue
        out[fid] = {"book": "hg", "handicap": hg.get("handicap"),
                    "home_water": hw, "away_water": aw, "implied": imp, "match": how}
        meta["n_ok"] += 1
    return out, meta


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
    ap.add_argument("--live", action="store_true",
                    help="抓 titan007 即时欧赔（全公司均值）当收盘价；默认读 facts 静态价")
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
        "select fid, date, match_time, markets_json, home, away"
        " from facts where date>=? and date<=? order by fid",
        (a.since, a.until)).fetchall()
    con.close()

    snap, live_meta = {}, {"live": False, "n_upcoming": 0, "n_ok": 0, "errs": {}}
    if a.live:
        # 只抓未开赛的场次：开赛后水位冻结，收盘价就是最后一次能采到的那份
        from datetime import datetime as _dt
        now = _dt.now().strftime("%Y-%m-%d %H:%M")
        up = [(str(fid), date, mt, home, away)
              for fid, date, mt, _mj, home, away in rows if mt and mt >= now]
        live_meta.update({"live": True, "n_upcoming": len(up)})
        if up:
            sys.path.insert(0, str(ROOT))
            from ingest.sources import hkjc
            fetched, errs = hkjc.fetch_many([u[0] for u in up], workers=6)
            live_meta["errs"] = errs
            mt_of = {u[0]: (u[1], u[2]) for u in up}
            ah_of, ah_meta = fetch_ah(up)
            live_meta["ah"] = ah_meta
            for r in fetched:
                odds = r.get("market")
                if not odds:
                    continue
                fid = str(r["fid"])
                date, mt = mt_of.get(fid, ("", ""))
                snap[fid] = {"date": date, "match_time": mt, "odds": odds,
                             "implied": implied(odds), "ah": ah_of.get(fid),
                             "hk": (r.get("hk") or {}).get("odds")}
                live_meta["n_ok"] += 1
    else:
        for fid, date, mt, mj, _home, _away in rows:
            m = json.loads(mj or "{}")
            odds = (m.get("1x2") or {}).get("odds")
            snap[fid] = {"date": date, "match_time": mt, "odds": odds,
                         "implied": implied(odds),
                         "ah": (m.get("ah") or {}).get("handicap")}
    body = {"stamp": stamp, "window": [a.since, a.until], "n": len(snap), "fids": snap}
    body.update(live_meta)
    out.write_text(json.dumps(body, ensure_ascii=False, sort_keys=True), encoding="utf-8")
    print(json.dumps({"status": "ok", "path": str(out), "n": len(snap),
                      "live": live_meta["live"], "n_ok": live_meta["n_ok"],
                      "n_err": len(live_meta["errs"])}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
