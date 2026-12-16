"""compute/predict/parlay.py — 串关：选腿 + 排除规则 + 同场去重。"""
from __future__ import annotations

from itertools import combinations
from math import prod

from compute.settings import CFG

_P = CFG.parlay
_EXCL = list(_P["exclude"])
_NO_EDGE_EXCL = bool(_P.get("exclude_no_edge", True))


def _no_edge_channels():
    ch_cfg = CFG.channels
    return {k for k, v in (ch_cfg or {}).items() if (v or {}).get("edge") == "none"}


def leg_ok(rec) -> tuple[bool, str]:
    """单腿准入：观望桶 / 概率地板 / 深盘观望 / 低优先 / 无 edge 频道 一律排除；门槛按频道 min_p。"""
    if rec.get("star", 0) == 0:
        return False, "star0_watch"
    if rec.get("gap_watch"):
        return False, "gap_watch"
    if rec.get("low_priority"):
        return False, "low_priority"
    ch = rec["channel"]
    if _NO_EDGE_EXCL and ch in _no_edge_channels():
        return False, "no_edge_channel"
    mp = _P["min_p"].get(ch)
    if mp is not None and float(rec.get("prob", 0)) < float(mp):
        return False, "below_min_p"
    if int(rec.get("star", 0)) < int(_P.get("min_star", 0)):
        return False, "below_min_star"
    return True, ""


def build_legs(preds):
    """preds: pipeline 输出列表 → 可下腿（含排除原因统计）。"""
    legs, dropped = [], {}
    for p in preds:
        for ch, rec in (p.get("channels") or {}).items():
            r = dict(rec)
            r["fid"] = p.get("fid")
            r["date"] = p.get("date")
            ok, why = leg_ok(r)
            if ok:
                legs.append(r)
            else:
                dropped[why] = dropped.get(why, 0) + 1
    return legs, dropped


def same_match_dedupe(legs):
    """同场多腿只留一条：SAME_MATCH_KEEP=keep_value → 留概率最高（最接近价值）那条。"""
    best = {}
    for r in legs:
        k = (r["fid"], r["date"])
        if k not in best or float(r.get("prob", 0)) > float(best[k].get("prob", 0)):
            best[k] = r
    return list(best.values())


def parlays(legs, legs_max=None):
    """笛卡尔组合（2..legs_max 串），返回每组的联合概率与赔率积。"""
    n = int(legs_max or _P.get("legs_max", 4))
    out = []
    for k in range(2, min(n, len(legs)) + 1):
        for combo in combinations(legs, k):
            if len({(c["fid"], c["date"]) for c in combo}) != k:
                continue
            p = prod(float(c.get("prob", 0)) for c in combo)
            out.append({"legs": [{"fid": c["fid"], "channel": c["channel"], "pick": c["pick"],
                                  "prob": c["prob"], "star": c["star"]} for c in combo],
                        "n": k, "joint_prob": round(p, 6)})
    out.sort(key=lambda x: -x["joint_prob"])
    return out
