#!/usr/bin/env python3
"""evaluate/ledger/ledger.py — 战绩账本（只读评估出口，永不写生产 config）。

输入：dist/predictions.json（本次预测） + ingest/football.db（facts.score 赛果）
输出：evaluate/ledger/ledger.json

口径（保留硬约束）：
  - 各频道独立结算、命中率不跨频道合并
  - tg 是「覆盖概率」不是中奖率 → 单独记 coverage_hit
  - 星 0（观望桶）不计战绩
用法：python3 evaluate/ledger/ledger.py [--since 2026-07-12] [--until 2026-12-17]
"""
from __future__ import annotations

import argparse
import json
import sqlite3
import sys
from collections import defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

DB = ROOT / "ingest" / "football.db"
PRED = ROOT / "dist" / "predictions.json"
OUT = ROOT / "evaluate" / "ledger" / "ledger.json"
MANIFEST = ROOT / "manifest.json"


def _manifest() -> dict:
    """manifest 只读引用：predictions.json 不带水位戳时从这里兜底，保证台账可追溯。"""
    try:
        return json.loads(MANIFEST.read_text(encoding="utf-8"))
    except Exception:
        return {}


def _ingest_watermark():
    return (_manifest().get("watermarks") or {}).get("ingest")


def parse_score(s: str):
    if not s or "-" not in s:
        return None
    try:
        a, b = s.split("-")[:2]
        return int(a), int(b)
    except ValueError:
        return None


def settle(ch: str, rec: dict, sh: int, sa: int):
    """返回 'hit' | 'miss' | 'push' | None(无法结算)"""
    pick = rec.get("pick")
    hcap = rec.get("handicap")
    if ch == "hk":
        got = "home" if sh > sa else ("draw" if sh == sa else "away")
        return "hit" if pick == got else "miss"
    if ch == "tg":
        want = {int(x) for x in str(rec.get("pick_cn", "")).split("/") if x.strip().isdigit()}
        return None if not want else ("hit" if (sh + sa) in want else "miss")
    if hcap is None:
        return None
    hcap = float(hcap)
    adj = (sh - sa) - hcap          # canonical: 主让为正
    if ch == "hg":
        if pick == "home":
            return "hit" if adj > 0 else ("push" if adj == 0 else "miss")
        if pick == "away":
            return "hit" if adj < 0 else ("push" if adj == 0 else "miss")
        return None
    got = "w" if adj > 0 else ("d" if adj == 0 else "l")
    return "hit" if pick == got else "miss"


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--since", default="2026-07-12")
    ap.add_argument("--until", default="2026-12-17")
    a = ap.parse_args()

    pred = json.loads(PRED.read_text()) if PRED.exists() else {}
    rows = pred.get("predictions", [])

    con = sqlite3.connect(str(DB))
    scores = {fid: sc for fid, sc in con.execute(
        "select fid, score from facts where date>=? and date<=?", (a.since, a.until))}
    con.close()

    agg = defaultdict(lambda: {"n": 0, "hit": 0, "push": 0, "miss": 0, "pending": 0})
    detail_n = 0
    for r in rows:
        sc = parse_score(scores.get(str(r.get("fid")), ""))
        for ch, rec in (r.get("channels") or {}).items():
            if int(rec.get("star") or 0) < 1:
                continue
            key = (ch, int(rec["star"]))
            b = agg[key]
            if sc is None:
                b["pending"] += 1
                continue
            res = settle(ch, rec, sc[0], sc[1])
            if res is None:
                continue
            b["n"] += 1
            b[res] += 1
            detail_n += 1

    out = {"run_id": pred.get("run_id") or _manifest().get("run_id"),
           "window": [a.since, a.until],
           "watermark": pred.get("watermark") or _ingest_watermark(),
           "versions": pred.get("versions") or _manifest().get("versions"),
           "settled": detail_n,
           "rule": "各频道独立结算；命中率不跨频道合并；tg 为覆盖概率非中奖率；★0 观望不计战绩",
           "by_channel_star": {}}
    for (ch, star), b in sorted(agg.items()):
        denom = b["hit"] + b["miss"]
        rate = round(b["hit"] / denom, 4) if denom else None
        out["by_channel_star"].setdefault(ch, {})[f"star{star}"] = {
            **b, "hit_rate": rate}
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps(out, ensure_ascii=False, sort_keys=True, indent=1), encoding="utf-8")
    print(json.dumps({"out": str(OUT), "settled": detail_n,
                      "channels": list(out["by_channel_star"].keys())}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
