#!/usr/bin/env python3
"""publish/gen_baseline.py — 冻结基线（Python 侧真值），供 JS 引擎做逐场对照。

改 method / 星级阈值 / 温度 之前必须先跑本脚本重冻基线，再由 run_tests.mjs 判定
JS 引擎是否与 Python 引擎一致（不一致不许合）。

用法：python3 publish/gen_baseline.py [--since 2026-07-12] [--until 2026-12-17]
"""
from __future__ import annotations

import argparse
import hashlib
import json
import sqlite3
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from compute.settings import CFG  # noqa: E402
from compute.predict import channels as CH  # noqa: E402

DB = ROOT / "ingest" / "football.db"
OUT = ROOT / "publish" / "baseline" / "frozen.json"
CHS = ("hk", "tg", "hg", "bd", "jz")


def load_facts(since: str, until: str):
    con = sqlite3.connect(str(DB))
    rows = con.execute(
        "select fid, date, markets_json, form_json from facts where date>=? and date<=? order by fid",
        (since, until)).fetchall()
    con.close()
    for fid, date, mj, fj in rows:
        yield {"fid": fid, "date": date,
               "markets": json.loads(mj or "{}"), "form": json.loads(fj or "{}")}


def slim(fact, pred):
    m, f = fact["markets"], fact.get("form") or {}
    o = (m.get("1x2") or {}).get("odds") or []
    ou = m.get("ou") or {}
    rec = {
        "fid": fact["fid"],
        "in": {
            "odds": o,
            "ou": [ou.get("over"), ou.get("under"), ou.get("line", 2.5)],
            "ah": (m.get("ah") or {}).get("handicap"),
            "bd": (m.get("bd") or {}).get("handicap"),
            "jz": (m.get("jz") or {}).get("handicap"),
            "hgd": f.get("home_gd"),
        },
    }
    e = pred.get("engine", {})
    if e.get("status") != "ok":
        rec["out"] = {"skip": e.get("reason")}
        return rec
    out = {"lh": e["lh"], "la": e["la"], "tri": e["tri"]}
    for ch in CHS:
        c = pred.get("channels", {}).get(ch)
        out[ch] = None if not c else [c["prob"], c["star"], c.get("pick")]
    rec["out"] = out
    return rec


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--since", default="2026-07-12")
    ap.add_argument("--until", default="2026-12-17")
    a = ap.parse_args()

    recs, digest = [], hashlib.sha256()
    n_ok = 0
    for fact in load_facts(a.since, a.until):
        pred = CH.predict_fact(fact)
        rec = slim(fact, pred)
        digest.update(json.dumps(rec["in"], sort_keys=True).encode())
        if "skip" not in rec["out"]:
            n_ok += 1
        recs.append(rec)

    body = {
        "window": [a.since, a.until],
        "n_facts": len(recs),
        "n_engine_ok": n_ok,
        "inputs_sha256": digest.hexdigest(),
        "config": {"versions": CFG["_meta"]["versions"], "hashes": CFG["_meta"]["hashes"]},
        "records": recs,
    }
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps(body, ensure_ascii=False, sort_keys=True), encoding="utf-8")
    print(json.dumps({"out": str(OUT), "n_facts": len(recs), "n_engine_ok": n_ok,
                      "bytes": OUT.stat().st_size,
                      "sha256": hashlib.sha256(OUT.read_bytes()).hexdigest()[:16]},
                     ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
