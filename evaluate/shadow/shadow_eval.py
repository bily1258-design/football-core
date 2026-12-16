#!/usr/bin/env python3
"""evaluate/shadow/shadow_eval.py — 影子评估（只读，结论绝不自动改写生产阈值）。

当前影子变体：hk 频道温度 T=1.0（关掉温度校准） vs 生产 T（config/rules.yaml 现值）。
输出 evaluate/shadow/report.json，带 "auto_apply": false。
改生产阈值必须人工 patch + 复验（这是硬边界）。
用法：python3 evaluate/shadow/shadow_eval.py --since 2026-07-12 --until 2026-12-17
"""
from __future__ import annotations

import argparse
import json
import math
import sqlite3
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from compute.settings import CFG  # noqa: E402
from compute.predict import channels as CH  # noqa: E402
from compute.predict import poisson, stars as star_mod  # noqa: E402

DB = ROOT / "ingest" / "football.db"
OUT = ROOT / "evaluate" / "shadow" / "report.json"
IDX = {"home": 0, "draw": 1, "away": 2}


def calibrate_at(p3, T):
    if not T:
        return list(p3)
    q = [x ** (1.0 / T) for x in p3]
    s = sum(q)
    return [x / s for x in q]


def metrics(probs, outcome):
    eps = 1e-12
    ll = -math.log(max(eps, probs[outcome]))
    br = sum((probs[i] - (1.0 if i == outcome else 0.0)) ** 2 for i in range(3))
    pick = max(range(3), key=lambda i: probs[i])
    return ll, br, 1 if pick == outcome else 0


def run_variant(rows, T):
    n = 0
    ll = br = hit = 0.0
    for fact, outcome in rows:
        ctx, err = CH.base_engine(fact)
        if err:
            continue
        p3 = calibrate_at(ctx["tri"], T)
        a, b, c = metrics(p3, outcome)
        ll += a; br += b; hit += c; n += 1
    if not n:
        return None
    return {"n": n, "logloss": round(ll / n, 4), "brier": round(br / n, 4),
            "hit_rate": round(hit / n, 4)}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--since", default="2026-07-12")
    ap.add_argument("--until", default="2026-12-17")
    ap.add_argument("--limit", type=int, default=1500)
    a = ap.parse_args()

    con = sqlite3.connect(str(DB))
    raw = con.execute(
        "select fid, markets_json, form_json, score from facts "
        "where date>=? and date<=? and score is not null and score != '' "
        "order by date desc limit ?", (a.since, a.until, a.limit)).fetchall()
    con.close()

    rows = []
    for fid, mj, fj, sc in raw:
        try:
            sh, sa = (int(x) for x in sc.split("-")[:2])
        except Exception:
            continue
        outcome = 0 if sh > sa else (1 if sh == sa else 2)
        rows.append(({"fid": fid, "markets": json.loads(mj or "{}"),
                      "form": json.loads(fj or "{}")}, outcome))

    T_prod = CFG.cal_t.get("hk")
    prod = run_variant(rows, T_prod)
    shadow = run_variant(rows, 1.0)

    verdict = None
    if prod and shadow:
        verdict = {
            "logloss_delta_shadow_minus_prod": round(shadow["logloss"] - prod["logloss"], 4),
            "brier_delta_shadow_minus_prod": round(shadow["brier"] - prod["brier"], 4),
            "hit_rate_delta_shadow_minus_prod": round(shadow["hit_rate"] - prod["hit_rate"], 4),
            "shadow_better_on_logloss": shadow["logloss"] < prod["logloss"],
        }

    body = {
        "window": [a.since, a.until],
        "variant": {"channel": "hk", "prod_T": T_prod, "shadow_T": 1.0},
        "prod": prod, "shadow": shadow, "verdict": verdict,
        "auto_apply": False,
        "note": "影子只读：结论不自动改写 config；要改必须人工 patch rules.yaml 并重跑 evaluate/backtest 全窗口复验",
        "config_versions": CFG["_meta"]["versions"],
    }
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps(body, ensure_ascii=False, sort_keys=True, indent=1), encoding="utf-8")
    print(json.dumps({"out": str(OUT), "prod": prod, "shadow": shadow}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
