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


def build_legs(preds, min_date=None):
    """preds: pipeline 输出列表 → 可下腿（含排除原因统计）。

    min_date：只收该销售日及以后的腿（预测窗口已放宽到近 30 天，
    历史日只用于展示命中，不得再进组串）。
    """
    legs, dropped = [], {}
    for p in preds:
        if min_date and (p.get("date") or "") < str(min_date):
            continue
        for ch, rec in (p.get("channels") or {}).items():
            r = dict(rec)
            r["fid"] = p.get("fid")
            r["date"] = p.get("date")
            r["disp"] = p.get("display") or {}   # 展示层字段带下去，by_channel 出票视图要用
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


# ── 出票视图（a5-B parlay_view 的数据源）：按频道给腿 + 3串1/4串1 票面 ──────
_PICK_IDX = {"home": 0, "draw": 1, "away": 2, "w": 0, "d": 1, "l": 2}
_DIR_CN = {"home": "主", "away": "客", "draw": "平", "w": "让胜", "d": "让平", "l": "让负"}


def leg_view(r):
    """单腿展示视图：id/联赛/主客/时间/方向/概率/星级/赔率(sp 取自该腿对应赔率位)。"""
    d = r.get("disp") or {}
    sp = None
    od = r.get("odds") or []
    idx = _PICK_IDX.get(r.get("pick"))
    if idx is not None and idx < len(od):
        try:
            sp = round(float(od[idx]), 3)
        except (TypeError, ValueError):
            sp = None
    return {"ch": r.get("channel"), "id": str(r.get("fid")), "date": r.get("date"),
            "t": d.get("t"), "lg": d.get("lg"), "h": d.get("h"), "a": d.get("a"),
            "no": d.get("jn") or "", "dir": _DIR_CN.get(r.get("pick"), r.get("pick_cn")),
            "ht": r.get("pick_cn"), "hcp": r.get("handicap"),
            "p": round(float(r.get("prob") or 0), 4), "star": r.get("star"),
            "sp": sp, "hit": None}


def by_channel(legs, sizes=(3, 4), cap=8, top=5, day=None):
    """按频道出票：每频道留概率最高的 cap 条腿，做 3串1/4串1，按联合覆盖排序取前 top 张。

    票面只收**同一销售日**的腿——跨日混合的票在前端「销售日」口径下是错票。
    不传 day 时**每频道各取自己最新的一天**：频道间销售日不同（北单腿常落在前一天，
    hk/jz 有次日腿），用全局 max 会把某频道的腿整天滤空、误显示 0 腿。
    """
    out = {}
    for ch in ("jz", "bd", "hg", "hk"):
        mine = [r.get("date") for r in legs if r.get("channel") == ch and r.get("date")]
        d = day or (max(mine) if mine else None)
        ls = sorted([r for r in legs if r.get("channel") == ch and (d is None or r.get("date") == d)],
                    key=lambda r: -float(r.get("prob") or 0))[:cap]
        node = {"n_legs": len(ls), "date": d, "legs": [leg_view(r) for r in ls], "sizes": {}}
        for size in sizes:
            combos = []
            for combo in combinations(ls, size):
                if len({(c["fid"], c["date"]) for c in combo}) != size:
                    continue
                views = [leg_view(c) for c in combo]
                sps = [v["sp"] for v in views]
                combos.append({"size": size,
                               "cover": round(prod(float(c.get("prob") or 0) for c in combo) * 100, 1),
                               # 任一腿缺赔率 → 不编造，返奖积给 null
                               "bonus": (round(prod(sps), 2) if all(sps) else None),
                               "legs": views})
            combos.sort(key=lambda t: -t["cover"])
            node["sizes"][str(size)] = {"n": len(combos), "combos": combos[:top]}
        out[ch] = node
    return out
