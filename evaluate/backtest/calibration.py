"""evaluate/backtest/calibration.py — 回测：logloss + 各频道分档实测命中率。

只读：从 ingest/football.db 或快照读事实，跑 compute/predict 管线，按 ★ 分档统计。
输出 evaluate/backtest/reports/calibration_<截至日期>.json，同时打印一张表。

用法:
  python3 -m evaluate.backtest.calibration --since 2026-11-01 --until 2026-12-17 --channels hk,tg,hg
  python3 -m evaluate.backtest.calibration --since 2026-11-01 --suggest-tg   # 标定 tg 覆盖概率阈值
"""
from __future__ import annotations

import argparse
import json
import math
import sys
import time
from pathlib import Path

from compute.predict import channels as ch_mod
from ingest import db as dbmod
from ingest.snapshots import writer

ROOT = Path(__file__).resolve().parent.parent.parent
REPO = ROOT


def _score(score):
    if not score:
        return None
    s = str(score).replace(" ", "")
    for sep in ("-", ":", "："):
        if sep in s:
            a, b = s.split(sep, 1)
            try:
                return int(a), int(b)
            except ValueError:
                return None
    return None


def _load_facts(since, until):
    try:
        fs = dbmod.facts_from_db(since, until)
        if fs:
            return fs, "ingest/football.db"
    except Exception:
        pass
    facts = []
    for _, p in writer.list_snapshots():
        d = json.loads(Path(p).read_text())
        for f in d.get("facts") or []:
            if since and (f.get("date") or "") < since:
                continue
            if until and (f.get("date") or "") > until:
                continue
            facts.append(f)
    return facts, "ingest/snapshots/*.json"


def run(since, until, channels=("hk", "tg", "hg"), limit=0):
    facts, src = _load_facts(since, until)
    if limit:
        facts = facts[:limit]
    buckets = {}
    graded = 0
    ll = {"n": 0, "s": 0.0}
    examples = []
    for f in facts:
        sc = _score(f.get("score"))
        if not sc or not f.get("markets", {}).get("1x2", {}).get("odds"):
            continue
        pred = ch_mod.predict_fact(f, channels=channels)
        if pred["engine"].get("status") != "ok":
            continue
        gh, ga = sc
        tri = pred["engine"].get("tri")
        graded += 1
        if tri:
            act_idx = 0 if gh > ga else (2 if ga > gh else 1)
            ll["n"] += 1
            ll["s"] += -math.log(max(1e-9, tri[act_idx]))
        for ch, rec in (pred.get("channels") or {}).items():
            if rec.get("status") != "ok":
                continue
            if ch == "hk":
                act = "home" if gh > ga else ("away" if ga > gh else "draw")
                hit = rec["pick"] == act
            elif ch == "tg":
                tops = {int(t["total_goals"]) for t in (rec.get("top3") or [])}
                hit = (gh + ga) in tops
            elif ch == "hg":
                hcap = (f.get("markets", {}).get("ah") or {}).get("handicap") or 0.0
                diff = (gh - ga) - float(hcap)      # canonical 主让为正
                act = "home" if diff > 0 else ("away" if diff < 0 else "push")
                hit = rec["pick"] == act
            elif ch in ("bd", "jz"):
                hcap = (f.get("markets", {}).get(ch) or {}).get("handicap") or 0.0
                d2 = (gh - ga) - float(hcap)
                act = "w" if d2 > 0 else ("l" if d2 < 0 else "d")
                hit = rec["pick"] == act
            else:
                continue
            b = buckets.setdefault((ch, int(rec.get("star", 0))), {"n": 0, "hit": 0, "pcov": 0.0})
            b["n"] += 1
            b["hit"] += int(bool(hit))
            b["pcov"] += float(rec.get("cover_prob") or rec.get("prob") or 0)
            if len(examples) < 12:
                examples.append({"date": f["date"], "fid": f["fid"], "channel": ch,
                                 "pick": rec["pick"], "prob": rec.get("prob"), "star": rec.get("star"),
                                 "score": f"{gh}-{ga}", "hit": hit})
    table = {}
    for (ch, star), b in sorted(buckets.items()):
        table.setdefault(ch, {})[star] = {"n": b["n"], "hit": b["hit"],
                                          "hit_rate": round(b["hit"] / b["n"], 4) if b["n"] else None,
                                          "avg_cover": round(b["pcov"] / b["n"], 4) if b["n"] else None}
    report = {"generated_at": time.strftime("%Y-%m-%d %H:%M:%S"), "since": since, "until": until,
              "source": src, "n_facts": len(facts), "n_graded": graded,
              "logloss_1x2": round(ll["s"] / ll["n"], 4) if ll["n"] else None,
              "buckets": table, "examples": examples}
    return report


def suggest_tg_thresholds(since, until):
    """按覆盖概率分位标定 tg 阈值，使 ★ 分档命中率单调。"""
    facts, _ = _load_facts(since, until)
    rows = []
    for f in facts:
        sc = _score(f.get("score"))
        if not sc or not f.get("markets", {}).get("1x2", {}).get("odds"):
            continue
        pred = ch_mod.predict_fact(f, channels=("tg",))
        rec = (pred.get("channels") or {}).get("tg") or {}
        if rec.get("status") != "ok":
            continue
        hit = rec["pick"] == f"total_goals:{sc[0] + sc[1]}"
        rows.append((float(rec.get("cover_prob") or 0), int(bool(hit))))
    if not rows:
        return {}
    rows.sort()
    n = len(rows)
    qs = [0.5, 0.65, 0.78, 0.88]
    cuts = [round(rows[int(n * q)][0], 3) for q in qs]
    out = []
    lo = -1e9
    for i, c in enumerate(cuts):
        seg = [h for p, h in rows if lo <= p < c]
        out.append({"thr": c, "star": i + 1, "n": len(seg),
                    "hit_rate": round(sum(seg) / len(seg), 4) if seg else None})
        lo = c
    seg = [h for p, h in rows if p >= lo]
    out.append({"thr": None, "star": 5, "n": len(seg),
                "hit_rate": round(sum(seg) / len(seg), 4) if seg else None})
    return {"n": n, "quantiles": qs, "levels": out}


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--since", default="2026-11-01")
    ap.add_argument("--until", default="2026-12-17")
    ap.add_argument("--channels", default="hk,tg,hg")
    ap.add_argument("--limit", type=int, default=0)
    ap.add_argument("--suggest-tg", action="store_true")
    ap.add_argument("--out", default="")
    a = ap.parse_args(argv)
    if a.suggest_tg:
        print(json.dumps(suggest_tg_thresholds(a.since, a.until), ensure_ascii=False, indent=1))
        return 0
    rep = run(a.since, a.until, tuple(a.channels.split(",")), a.limit)
    out = Path(a.out) if a.out else REPO / "evaluate" / "backtest" / "reports" / f"calibration_{a.until}.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(rep, ensure_ascii=False, indent=1))
    print(json.dumps({"out": str(out), "n_graded": rep["n_graded"], "logloss_1x2": rep["logloss_1x2"],
                      "buckets": rep["buckets"]}, ensure_ascii=False, indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
