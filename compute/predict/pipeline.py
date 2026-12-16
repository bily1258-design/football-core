"""compute/predict/pipeline.py — 总装：对齐事实行 → 逐频道预测 → 落 dist。

用法:
  python3 -m compute.predict.pipeline --snapshot ingest/snapshots/matches_YYYYMMDD.json \
      --out dist/predictions.json --channels hk,tg,hg,bd,jz
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

from compute.predict import channels as ch_mod
from compute.predict import parlay
from compute.settings import CFG, ROOT


def run(facts, channels=("hk", "tg", "hg", "bd", "jz")):
    out = []
    for f in facts:
        out.append(ch_mod.predict_fact(f, channels=channels))
    return out


def summarize(preds):
    by_ch = {}
    for p in preds:
        for ch, rec in (p.get("channels") or {}).items():
            b = by_ch.setdefault(ch, {"n": 0, "stars": {}})
            b["n"] += 1
            b["stars"][rec["star"]] = b["stars"].get(rec["star"], 0) + 1
    return by_ch


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--snapshot", nargs="+", required=True)
    ap.add_argument("--out", default=str(ROOT / "dist" / "predictions.json"))
    ap.add_argument("--channels", default="hk,tg,hg,bd,jz")
    ap.add_argument("--limit", type=int, default=0)
    a = ap.parse_args(argv)

    facts = []
    for s in a.snapshot:
        d = json.loads(Path(s).read_text())
        facts.extend(d.get("facts") or d.get("rows") or [])
    if a.limit:
        facts = facts[: a.limit]

    t0 = time.time()
    preds = run(facts, channels=tuple(a.channels.split(",")))
    legs, dropped = parlay.build_legs(preds)

    out = {
        "generated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "engine": {"lambda_method": str(CFG["lambda"]["method"]),
                   "devig_method": str(CFG.dewater.method),
                   "config": CFG["_meta"]},
        "n_facts": len(facts),
        "n_predicted": sum(1 for p in preds if p["engine"].get("status") == "ok"),
        "elapsed_s": round(time.time() - t0, 2),
        "summary": summarize(preds),
        "legs_ok": len(legs),
        "legs_dropped": dropped,
        "predictions": preds,
    }
    Path(a.out).parent.mkdir(parents=True, exist_ok=True)
    Path(a.out).write_text(json.dumps(out, ensure_ascii=False))
    print(json.dumps({"out": a.out, "n_facts": out["n_facts"], "predicted": out["n_predicted"],
                      "legs_ok": out["legs_ok"], "legs_dropped": dropped,
                      "summary": out["summary"], "elapsed_s": out["elapsed_s"]},
                     ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
