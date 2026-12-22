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


def leg_sales_day(date, disp):
    """腿的销售日：12:00 分界（跨日场归前一日），口径唯一来源 fmt.sales_day。"""
    from compute.predict.fmt import sales_day

    t = ((disp or {}).get("t") or "")
    return sales_day(date or "", t)


def build_legs(preds, min_date=None):
    """preds: pipeline 输出列表 → 可下腿（含排除原因统计）。

    min_date：只收该**比赛日**及以后的腿（预测窗口已放宽到近 30 天，
    历史日只用于展示命中，不得再进组串）。这里按开球日筛、票面分组按销售日：
    生产链 min_date=今天，而今天凌晨开球的场次属前一销售日——若也按销售日筛
    会把当日全部腿剔空（legs_ok=0）。错日的腿会落到更早的销售日组，
    by_channel 只出最新销售日 → 不进票（不会成错票）。
    """
    legs, dropped = [], {}
    for p in preds:
        for ch, rec in (p.get("channels") or {}).items():
            r = dict(rec)
            r["fid"] = p.get("fid")
            r["date"] = p.get("date")
            r["disp"] = p.get("display") or {}   # 展示层字段带下去，by_channel 出票视图要用
            if min_date and (r["date"] or "") < str(min_date):
                continue
            r["sd"] = leg_sales_day(r["date"], r["disp"])   # 销售日（票面分组口径）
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


def _leg_sd(r):
    """腿的销售日（12:00 分界）；老数据没有 sd 时回落到开球日。"""
    return r.get("sd") or r.get("date")


def by_channel(legs, sizes=(3, 4), cap=8, top=5, day=None):
    """按频道出票：每频道留概率最高的 cap 条腿，做 3串1/4串1，按联合覆盖排序取前 top 张。

    票面只收**同一销售日（12:00 分界）**的腿——跨日混合的票在前端「销售日」口径下是错票。
    分组用销售日而非开球日：同一销售日含次日凌晨场，按开球日分会把一张票拆成两半。
    不传 day 时**每频道各取自己最新的一个销售日**：频道间销售日不同（北单腿常落在前一天，
    hk/jz 有次日腿），用全局 max 会把某频道的腿整天滤空、误显示 0 腿。

    node.sales_date = 销售日（分组口径）；node.date 保留腿的最大**开球日**
    （凌晨场落在销售日次日，前端据此出「含 MM-DD 凌晨场」文案）。
    """
    out = {}
    for ch in ("jz", "bd", "hg", "hk"):
        mine = [_leg_sd(r) for r in legs if r.get("channel") == ch and _leg_sd(r)]
        d = day or (max(mine) if mine else None)
        ls = sorted([r for r in legs if r.get("channel") == ch and (d is None or _leg_sd(r) == d)],
                    key=lambda r: -float(r.get("prob") or 0))[:cap]
        node = {"n_legs": len(ls),
                "date": (max([r.get("date") for r in ls if r.get("date")]) if ls else None),
                "sales_date": d, "legs": [leg_view(r) for r in ls], "sizes": {}}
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
