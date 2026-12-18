#!/usr/bin/env python3
"""evaluate/shadow/lambda_compare.py — λ 方法双跑：newton_inverse vs legacy 线性缩放。

验收门槛（改 method 前必须先过这一关）：
  在冻结基线（publish/baseline/frozen.json）上双跑，报 Brier / LogLoss / ECE 变化，
  变差不许合。本模块**只读**，结论不自动改 config（auto_apply: false）。

legacy 公式（旧 scripts/engine_alt.py:110，只供回放，不进生产）：
  q  = 三项欧赔去水后的主客二择概率
  lh = 1.40 * (0.75 + 0.5*q) ; la = 1.15 * (0.75 + 0.5*(1-q))
  注：新版快照没有「近 5 场场均净胜球」，故 legacy 侧 form 修正取 0（如实标注）。

用法：python3 evaluate/shadow/lambda_compare.py [--limit N]
输出：evaluate/shadow/lambda_compare.json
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
from compute.predict import poisson  # noqa: E402

LH0, LA0 = 1.40, 1.15
BINS = 10


def implied_q(odds):
    """去水后 P(主胜 | 主客二择)，与 engine_alt.implied_q 同口径。"""
    try:
        oh, od, oa = (float(odds[0]), float(odds[1]), float(odds[2]))
    except (TypeError, ValueError, IndexError):
        return None
    if oh <= 1 or oa <= 1:
        return None
    ih, ia = 1.0 / oh, 1.0 / oa
    if od > 1:
        s = ih + 1.0 / od + ia
        ph, pa = ih / s, ia / s
        return ph / (ph + pa)
    return ih / (ih + ia)


def legacy_lambda(odds):
    q = implied_q(odds)
    if q is None:
        return None
    return LH0 * (0.75 + 0.5 * q), LA0 * (0.75 + 0.5 * (1.0 - q))


def outcome(score: str):
    """'1 - 2' → 2 (客胜)；返回 0/1/2 或 None。"""
    try:
        h, a = [int(x) for x in str(score).replace("－", "-").split("-")]
    except Exception:
        return None
    return 0 if h > a else (1 if h == a else 2)


def brier(probs, y):
    return sum((probs[i] - (1.0 if i == y else 0.0)) ** 2
               for i in range(len(probs)))


def logloss(probs, y):
    p = min(max(probs[y], 1e-12), 1.0)
    return -math.log(p)


def ece(pairs):
    """pairs = [(置信度, 是否命中)]；等宽 10 桶的加权绝对偏差。"""
    if not pairs:
        return None
    tot = len(pairs)
    s = 0.0
    for b in range(BINS):
        lo, hi = b / BINS, (b + 1) / BINS
        seg = [hit for c, hit in pairs if lo <= c < hi or (b == BINS - 1 and c >= hi)]
        if not seg:
            continue
        conf = sum(c for c, hit in pairs
                   if lo <= c < hi or (b == BINS - 1 and c >= hi)) / len(seg)
        s += len(seg) / tot * abs(conf - sum(seg) / len(seg))
    return s


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--limit", type=int, default=0)
    ap.add_argument("--forward", type=int, default=0,
                    help="只跑按比赛日排序的**后 N 场**（前向样本口径）；结果另存 "
                         "lambda_compare_forward.json，不覆盖全量报告")
    ap.add_argument("--since", default=None, help="含首：按 facts.match_time >= 此日期")
    ap.add_argument("--until", default=None, help="含尾：按 facts.match_time <= 此日期")
    a = ap.parse_args(argv)

    base = json.loads((ROOT / "publish" / "baseline" / "frozen.json").read_text())
    recs = base.get("records", [])
    if a.limit:
        recs = recs[: a.limit]

    con = sqlite3.connect(str(ROOT / "ingest" / "football.db"))
    scores = {str(f): s for f, s in con.execute("select fid, score from facts")}
    mtime = {str(f): (t or "") for f, t in
             con.execute("select fid, match_time from facts")}
    con.close()

    # 前向样本口径：按比赛日排序后取尾部 N 场（frozen.json 的记录不带日期，
    # 日期来自 facts.match_time；缺日期的记录排最前，不进尾部）。
    fwd_note = None
    if a.since or a.until or a.forward:
        if a.since:
            recs = [r for r in recs if mtime.get(str(r["fid"]), "") >= a.since]
        if a.until:
            recs = [r for r in recs if mtime.get(str(r["fid"]), "")[:10] <= a.until]
        dated = [r for r in recs if mtime.get(str(r["fid"]))]
        undated = [r for r in recs if not mtime.get(str(r["fid"]))]
        dated.sort(key=lambda r: mtime[str(r["fid"])])
        if a.forward and a.forward < len(dated):
            cut = len(dated) - a.forward
            fwd_note = {"mode": "forward_tail", "n_requested": a.forward,
                        "cut_from": mtime[str(dated[cut]["fid"])],
                        "cut_to": mtime[str(dated[-1]["fid"])],
                        "undated_dropped": len(undated)}
            recs = dated[cut:]
        else:
            recs = dated + undated

    stat = {k: {"brier": [], "ll": [], "conf": []} for k in ("newton", "legacy")}
    used = skipped = 0
    for r in recs:
        y = outcome(scores.get(str(r["fid"]), ""))
        inp = r.get("in") or {}
        out = r.get("out") or {}
        lh, la = out.get("lh"), out.get("la")
        if y is None or lh is None or la is None:
            skipped += 1
            continue
        leg = legacy_lambda(inp.get("odds"))
        if leg is None:
            skipped += 1
            continue
        used += 1
        for name, lam in (("newton", (lh, la)), ("legacy", leg)):
            p = poisson.tri(lam[0], lam[1])
            stat[name]["brier"].append(brier(p, y))
            stat[name]["ll"].append(logloss(p, y))
            stat[name]["conf"].append((max(p), 1.0 if p.index(max(p)) == y else 0.0))

    def agg(name):
        s = stat[name]
        if not s["ll"]:
            return None
        return {"n": len(s["ll"]),
                "brier": round(sum(s["brier"]) / len(s["brier"]), 5),
                "logloss": round(sum(s["ll"]) / len(s["ll"]), 5),
                "ece": round(ece(s["conf"]), 5)}

    rep = {
        "generated_at": None,
        "baseline": {"path": "publish/baseline/frozen.json",
                     "n_facts": base.get("n_facts"),
                     "inputs_sha256": base.get("inputs_sha256")},
        "variant": "newton_inverse vs legacy_linear(0.75+0.5q)",
        "note": "legacy 侧无「近5场净胜球」字段，form 修正取 0；两变体同口径配对比较",
        "sample": fwd_note or {"mode": "full_frozen_baseline"},
        "n_used": used, "n_skipped": skipped,
        "newton": agg("newton"), "legacy": agg("legacy"),
        "auto_apply": False,
        "verdict": None,
    }
    if rep["newton"] and rep["legacy"]:
        d = {k: round(rep["newton"][k] - rep["legacy"][k], 5)
             for k in ("brier", "logloss", "ece")}
        rep["delta_newton_minus_legacy"] = d
        worse = [k for k, v in d.items() if v > 0.002]
        rep["verdict"] = ("newton 在三项指标上不劣于 legacy" if not worse
                          else f"newton 变差：{', '.join(worse)}（不许合）")
    name = "lambda_compare_forward.json" if (a.forward or a.since or a.until) \
        else "lambda_compare.json"
    out = ROOT / "evaluate" / "shadow" / name
    out.write_text(json.dumps(rep, ensure_ascii=False, indent=1), encoding="utf-8")
    print(json.dumps({k: rep[k] for k in ("n_used", "n_skipped", "newton", "legacy",
                                          "delta_newton_minus_legacy", "verdict")},
                     ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
