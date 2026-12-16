"""evaluate/backtest/calibrate_thresholds.py — 按目标分档占比标定星级阈值。

流程：温度校准（config.cal_t）后的概率 → 取分位数 → 得到 4 个切点 → 校验分档实测命中率单调。
只输出建议阈值（写 reports/thresholds_<channel>.json），改 config 由人确认。
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from compute.predict import dewater, lambda_solver as LS, poisson
from compute.settings import CFG
from ingest import db as dbmod

ROOT = Path(__file__).resolve().parent.parent.parent

SHARES = {"hk": (0.07, 0.11, 0.07, 0.34), "tg": (0.06, 0.10, 0.12, 0.30), "hg": (0.07, 0.11, 0.12, 0.30)}


def _score(s):
    try:
        a, b = str(s).replace(" ", "").split("-")
        return int(a), int(b)
    except Exception:
        return None


def _cal3(p3, t):
    if not t:
        return list(p3)
    q = [max(x, 1e-9) ** (1.0 / float(t)) for x in p3]
    s = sum(q)
    return [x / s for x in q]


def _logit(p):
    import math
    p = min(max(p, 1e-9), 1 - 1e-9)
    return math.log(p / (1 - p))


def _sig(x):
    import math
    return 1.0 / (1.0 + math.exp(-x))


def _cal2(p, t):
    if not t:
        return p
    return _sig(_logit(p) / float(t))


def collect(channel, since, until):
    facts = dbmod.facts_from_db(since, until)
    t = CFG.cal_t.get(channel)
    rows = []
    for f in facts:
        sc = _score(f.get("score") or "")
        mk = f.get("markets") or {}
        o = (mk.get("1x2") or {}).get("odds") or []
        if not sc or not all(o):
            continue
        dv = dewater.dewater([float(x) for x in o])
        if dv is None:
            continue
        p = list(dv[0] if isinstance(dv, tuple) else dv)
        sol = LS.solve(p[0], p[1], p[2])
        lh, la = sol["lh"], sol["la"]
        gh, ga = sc
        if channel == "hk":
            p3 = _cal3(p, t)
            i = max(range(3), key=lambda k: p3[k])
            act = 0 if gh > ga else (2 if ga > gh else 1)
            rows.append((p3[i], int(i == act)))
        elif channel == "tg":
            tops = poisson.top_total_goals(lh, la, 3)
            cov = sum(x["prob"] for x in tops)
            cov = _cal2(cov, t)
            hit = (gh + ga) in {int(x["total_goals"]) for x in tops}
            rows.append((cov, int(hit)))
        elif channel == "hg":
            ah = mk.get("ah") or {}
            if ah.get("handicap") is None:
                continue
            w, l = poisson.handicap_2way(lh, la, float(ah["handicap"]))
            d = (gh - ga) - float(ah["handicap"])
            if abs(d) > 1e-9:
                pick = w if w >= l else l
                rows.append((_cal2(pick, t), int((w >= l) == (d > 0))))
    return rows


def thresholds(rows, shares):
    rows = sorted(rows, key=lambda x: x[0])
    n = len(rows)
    dist_desc = sorted({p for p, _ in rows}, reverse=True)   # 取值离散（λ 量化后常撞点）
    cuts, acc, prev = [], 0.0, None
    for sh in shares:                       # (share5, share4, share3, share2) 自顶向下累计
        acc += sh
        c = rows[max(0, min(n - 1, int(n * (1 - acc))))][0]
        if prev is not None and c >= prev:
            smaller = [v for v in dist_desc if v < prev]
            c = smaller[0] if smaller else prev - 1e-4
        cuts.append(c)
        prev = c
    levels = []
    edges = [(5, cuts[0], 1e9), (4, cuts[1], cuts[0]), (3, cuts[2], cuts[1]),
             (2, cuts[3], cuts[2]), (1, -1e9, cuts[3])]
    for star, lo, hi in edges:
        seg = [h for p, h in rows if lo <= p < hi]
        levels.append({"star": star,
                       "thr": None if star == 1 else round(lo, 3),
                       "n": len(seg),
                       "hit_rate": round(sum(seg) / len(seg), 4) if seg else None})
    return levels


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--since", default="2026-07-12")
    ap.add_argument("--until", default="2026-12-17")
    ap.add_argument("--channels", default="hk,tg,hg")
    a = ap.parse_args(argv)
    out = {}
    for ch in a.channels.split(","):
        rows = collect(ch, a.since, a.until)
        lv = thresholds(rows, SHARES[ch])
        out[ch] = {"n": len(rows), "cal_t": CFG.cal_t.get(ch), "levels": lv}
        p = ROOT / "evaluate" / "backtest" / "reports" / f"thresholds_{ch}.json"
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps(out[ch], ensure_ascii=False, indent=1))
        print(ch, json.dumps(out[ch], ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
