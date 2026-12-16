"""evaluate/backtest/fit_temperature.py — 按 logloss 网格搜索各频道温度 T。

口径：把模型概率 p 做 logit 缩放 logit(p)/T 再归一（T>1 拉平、T<1 拉尖），
在历史已完赛样本上取 logloss 最小的 T。只输出建议值，不自动改 config。
"""
from __future__ import annotations

import argparse
import json
import math
import sys
from pathlib import Path

from compute.predict import dewater, lambda_solver as LS, poisson
from ingest import db as dbmod

ROOT = Path(__file__).resolve().parent.parent.parent


def _logit(p):
    p = min(max(p, 1e-9), 1 - 1e-9)
    return math.log(p / (1 - p))


def _sig(x):
    if x > 40:
        return 1.0
    if x < -40:
        return 0.0
    return 1.0 / (1.0 + math.exp(-x))


def _temp2(p, t):
    q = _sig(_logit(p) / t)
    return min(max(q, 1e-9), 1 - 1e-9)


def _temp3(p3, t):
    e = [_logit(x) / t for x in p3]
    m = max(e)
    w = [math.exp(v - m) for v in e]
    s = sum(w)
    return [x / s for x in w]


def _score(s):
    try:
        a, b = str(s).replace(" ", "").split("-")
        return int(a), int(b)
    except Exception:
        return None


def collect(since, until):
    facts = dbmod.facts_from_db(since, until)
    hk, hg, tg = [], [], []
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
        act = 0 if gh > ga else (2 if ga > gh else 1)
        hk.append((p, act))
        ah = mk.get("ah") or {}
        if ah.get("handicap") is not None:
            w, l = poisson.handicap_2way(lh, la, float(ah["handicap"]))
            d = (gh - ga) - float(ah["handicap"])
            if abs(d) > 1e-9:
                hg.append(((w, 1 - w), 0 if d > 0 else 1))
        tops = poisson.top_total_goals(lh, la, 3)
        cov = sum(t["prob"] for t in tops)
        tg.append((cov, int((gh + ga) in {int(t["total_goals"]) for t in tops})))
    return hk, hg, tg


def fit(channel, rows, grid):
    best = None
    for t in grid:
        s = 0.0
        n = 0
        for item, act in rows:
            if channel == "hk":
                q = _temp3(item, t)[act]
            elif channel == "hg":
                q = _temp2(item[act], t)
            else:
                p = _temp2(item, t)
                q = p if act else (1 - p)
            s += -math.log(max(q, 1e-9))
            n += 1
        ll = s / n if n else None
        rec = {"T": round(t, 3), "logloss": round(ll, 5) if ll else None, "n": n}
        if best is None or (rec["logloss"] is not None and rec["logloss"] < best["logloss"]):
            best = rec
        print(json.dumps({channel: rec}, ensure_ascii=False))
    return best


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--since", default="2026-07-12")
    ap.add_argument("--until", default="2026-12-17")
    ap.add_argument("--grid", default="0.6,0.8,1.0,1.2,1.5,2.0,2.5,3.0,4.0")
    a = ap.parse_args(argv)
    grid = [float(x) for x in a.grid.split(",")]
    hk, hg, tg = collect(a.since, a.until)
    out = {"since": a.since, "until": a.until, "grid": grid, "samples": {"hk": len(hk), "hg": len(hg), "tg": len(tg)}}
    for name, rows in (("hk", hk), ("hg", hg), ("tg", tg)):
        out[name] = fit(name, rows, grid)
    p = ROOT / "evaluate" / "backtest" / "reports" / "temperature_fit.json"
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(out, ensure_ascii=False, indent=1))
    print("BEST " + json.dumps(out, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
