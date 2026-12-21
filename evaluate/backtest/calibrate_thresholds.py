"""evaluate/backtest/calibrate_thresholds.py — 按目标分档占比标定星级阈值。

流程：温度校准（config.cal_t）后的概率 → 取分位数 → 得到 4 个切点 → 校验分档实测命中率单调。
只输出建议阈值（写 reports/thresholds_<channel>.json），改 config 由人确认。

`--archive-daily` 另写 evaluate/backtest/daily/<date>.json：一天一档、只写一次的「当日标定快照」
（kind=snapshot）。它是 offline 规则④「阈值跨窗极差」的数据源——thresholds_<ch>.json 每次运行
都覆盖同一文件，跨窗只剩 1 档，规则④永远 insufficient_data。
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
DAILY = ROOT / "evaluate" / "backtest" / "daily"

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


def _hit(channel, rec, sc):
    """各频道的命中判定（口径与 evaluate/ledger 一致）。无法判定返回 None。"""
    gh, ga = sc
    if channel == "hk":
        pick = rec.get("pick")
        return {"home": gh > ga, "draw": gh == ga, "away": ga > gh}.get(pick)
    if channel == "tg":
        tops = {int(t["total_goals"]) for t in (rec.get("top3") or [])}
        return (gh + ga) in tops
    hcap = rec.get("handicap")
    if hcap is None:
        return None
    d = (gh - ga) - float(hcap)          # 主队让 hcap 球后的净胜
    if abs(d) < 1e-9:
        return None
    pick = rec.get("pick")
    if pick in ("w", "home"):
        return d > 0
    if pick in ("l", "away"):
        return d < 0
    if pick == "d":
        return d == 0
    return None


def collect(channel, since, until):
    """口径只有一处：直接调生产 compute.predict.channels.predict_fact，
    取「星级表实际作用的那一个数值」prob；自己重算概率会与生产分档错位
    （曾把 tg 阈值标在另一个量纲上：λ 少了大小球 total_target 与 form 权重）。"""
    from compute.predict import channels as ch_mod
    facts = dbmod.facts_from_db(since, until)
    rows = []
    for f in facts:
        sc = _score(f.get("score") or "")
        if not sc:
            continue
        rec = (ch_mod.predict_fact(f, channels=(channel,)).get("channels") or {}).get(channel) or {}
        if rec.get("status") != "ok":
            continue
        p = rec.get("prob")
        hit = _hit(channel, rec, sc)
        if p is None or hit is None:
            continue
        rows.append((float(p), int(hit)))
    return rows


MIN_N = 200   # 每档最小样本：低于此不参与单调判定，也防切点塌进取值撞点
SEARCH_MIN_GAP = 0.02   # 网格搜索解的相邻档最小命中间距下限：低于此视为噪声拟合（n≈2000 时 se≈1.6pp）


def _cum(rows):
    """按取值聚合（λ 量化后取值离散、大量撞点）→ 升序取值 + 前缀样本数/命中数。"""
    from collections import Counter
    tot, hit = Counter(), Counter()
    for p, h in rows:
        tot[p] += 1
        hit[p] += h
    vals = sorted(tot)
    pn, ph = [0], [0]
    for v in vals:
        pn.append(pn[-1] + tot[v])
        ph.append(ph[-1] + hit[v])
    return vals, pn, ph


def _seg(vals, pn, ph, lo, hi):
    """[lo, hi) 的 (n, hit)；lo=None 取下界，hi=None 取上界。"""
    from bisect import bisect_left
    a = bisect_left(vals, lo) if lo is not None else 0
    b = bisect_left(vals, hi) if hi is not None else len(vals)
    return pn[b] - pn[a], ph[b] - ph[a]


def _levels(vals, pn, ph, cuts):
    """cuts = (c5, c4, c3, c2)：★5=[c5,∞) ★4=[c4,c5) ★3=[c3,c4) ★2=[c2,c3) ★1=(-∞,c2)"""
    edges = [(5, cuts[0], None), (4, cuts[1], cuts[0]), (3, cuts[2], cuts[1]),
             (2, cuts[3], cuts[2]), (1, None, cuts[3])]
    out = []
    for star, lo, hi in edges:
        n, h = _seg(vals, pn, ph, lo, hi)
        out.append({"star": star, "thr": None if lo is None else round(lo, 4),
                    "n": n, "hit_rate": round(h / n, 4) if n else None})
    return out


def monotone(levels, min_n=MIN_N):
    """★1→★5 实测命中率必须严格递增（样本 < min_n 的档只记录、不判定）。"""
    seq = sorted([lv for lv in levels if lv["hit_rate"] is not None and lv["n"] >= min_n],
                 key=lambda x: x["star"])          # 必须按 ★ 升序比，不是输出顺序
    fails = []
    for a, b in zip(seq, seq[1:]):
        if not b["hit_rate"] > a["hit_rate"]:
            fails.append("★%d(%.4f) 未低于 ★%d(%.4f)" % (a["star"], a["hit_rate"], b["star"], b["hit_rate"]))
    return {"ok": not fails, "fails": fails, "assessed": [lv["star"] for lv in seq]}


def thresholds(rows, shares, min_n=MIN_N):
    """分位切点 + 单调校验。撞点上向更小取值步进，保证切点严格递减。"""
    rows = sorted(rows, key=lambda x: x[0])
    n = len(rows)
    if not n:   # 空样本：如实不出切点（原来会 IndexError 炸掉整条每日归档）
        return {"levels": [], "cuts": None, "method": "quantile", "min_n": min_n, "auto_apply": False,
                "monotone": {"ok": False, "assessed": [], "fails": ["窗口内无已结算样本"]},
                "suggestion": "样本不足：不出切点建议"}
    dist_desc = sorted({p for p, _ in rows}, reverse=True)
    cuts, acc, prev = [], 0.0, None
    for sh in shares:
        acc += sh
        c = rows[max(0, min(n - 1, int(n * (1 - acc))))][0]
        if prev is not None and c >= prev:
            smaller = [v for v in dist_desc if v < prev]
            c = smaller[0] if smaller else prev - 1e-4
        cuts.append(c)
        prev = c
    vals, pn, ph = _cum(rows)
    lv = _levels(vals, pn, ph, cuts)
    return {"levels": lv, "cuts": [round(c, 4) for c in cuts], "method": "quantile",
            "monotone": monotone(lv, min_n), "min_n": min_n, "auto_apply": False}


def search_cuts(rows, min_n=MIN_N, n_cand=24, min_gap=SEARCH_MIN_GAP):
    """分位数法在取值撞点上会塌缩（多档阈值落到同一取值、★ 失去区分度）→
    改在候选取值上网格搜索：要求每档 ≥ min_n 且 ★1→★5 命中率严格递增、
    **相邻档最小命中间距 ≥ min_gap**，取间距最大的一组。
    没有 min_gap 下限时，噪声也能凑出「严格递增」（tg 30 天窗搜出 min_gap=0.0145，
    n≈2400 时标准误 ~1.6pp → 纯拟合）；不足下限一律按无解如实报，不报噪声切点。"""
    from bisect import bisect_left, bisect_right
    from itertools import combinations
    rows = sorted(rows, key=lambda x: x[0])
    if not rows:   # 空样本：不出切点（search 分支同样要保底）
        return {"levels": [], "cuts": None, "method": "search", "min_n": min_n, "auto_apply": False,
                "monotone": {"ok": False, "assessed": [], "fails": ["窗口内无已结算样本"]},
                "suggestion": "样本不足：不出切点建议"}
    vals, pn, ph = _cum(rows)
    n = len(rows)
    cand = [v for v in vals
            if n - pn[bisect_left(vals, v)] >= min_n and pn[bisect_right(vals, v) - 1] >= min_n]
    if len(cand) > n_cand:
        step = (len(cand) - 1) / (n_cand - 1)
        cand = sorted({cand[int(round(i * step))] for i in range(n_cand)})
    best, fails, thin, thin_max = None, 0, 0, None
    for c2, c3, c4, c5 in combinations(cand, 4):
        lv = _levels(vals, pn, ph, (c5, c4, c3, c2))
        if min(x["n"] for x in lv) < min_n:
            continue
        seq = [lv[4]["hit_rate"], lv[3]["hit_rate"], lv[2]["hit_rate"], lv[1]["hit_rate"], lv[0]["hit_rate"]]
        if any(b <= a for a, b in zip(seq, seq[1:])):
            fails += 1
            continue
        gap = min(b - a for a, b in zip(seq, seq[1:]))
        if gap < min_gap:      # 单调但间距薄到噪声级 → 不算解（只记薄档最大值留痕）
            thin += 1
            thin_max = gap if thin_max is None else max(thin_max, gap)
            continue
        if best is None or gap > best[0]:
            best = (gap, (c5, c4, c3, c2), lv)
    if best is None:
        f = ["未找到严格单调且每档 ≥ %d 的切点（%d 组候选被判不单调" % (min_n, fails)]
        f[0] += ("，%d 组单调但最小间距 < %.3f 判为噪声拟合）" % (thin, min_gap)) if thin else "）"
        return {"levels": [], "cuts": None, "method": "search", "min_n": min_n, "min_gap_max": min_gap,
                "thin_gap_max": None if thin_max is None else round(thin_max, 4),
                "auto_apply": False, "monotone": {"ok": False, "assessed": [], "fails": f},
                "suggestion": "该频道概率对命中率无区分度：建议 star_cap 降级（只发方向、不给 ★2 以上），人工确认后再改 config"}
    gap, cuts, lv = best
    return {"levels": lv, "cuts": [round(c, 4) for c in cuts], "method": "search", "min_n": min_n,
            "auto_apply": False, "min_gap": round(gap, 4), "monotone": monotone(lv, min_n)}


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--since", default="2026-07-12")
    ap.add_argument("--until", default="2026-12-17")
    ap.add_argument("--channels", default="hk,tg,hg")
    ap.add_argument("--search", action="store_true", help="网格搜索严格单调切点（撞点场景）")
    ap.add_argument("--date", default=None, help="归档日（默认运行日）——只决定日档文件名")
    ap.add_argument("--archive-daily", action="store_true",
                    help="写 evaluate/backtest/daily/<date>.json（一天一档、只写一次，offline 规则④ 数据源）")
    ap.add_argument("--rebuild-daily", action="store_true", help="覆盖已有日档")
    a = ap.parse_args(argv)
    out = {}
    for ch in a.channels.split(","):
        rows = collect(ch, a.since, a.until)
        if a.search:
            res = search_cuts(rows)
        else:
            res = thresholds(rows, SHARES.get(ch, SHARES["hk"]))
            if not res["monotone"]["ok"] and len(rows) >= MIN_N:
                # 分位法只按样本量均分档，概率平坦区会把切点切太密（相邻档命中率差≈0）→
                # 自动交叉验证：网格搜索能否给出严格单调且每档 ≥min_n 的切点。两套建议并列留痕，仍只出建议。
                alt = search_cuts(rows)
                res["cross_check"] = {k: alt.get(k) for k in
                                      ("method", "cuts", "levels", "monotone", "min_gap", "thin_gap_max",
                                       "suggestion")}
                res["suggestion"] = alt.get("suggestion") or (
                    "分位法切点不单调（样本量均分≠概率区分度）；网格搜索建议 cuts=%s（min_gap=%s），人工确认后再改 config"
                    % (alt.get("cuts"), alt.get("min_gap")))
        res.update({"n": len(rows), "cal_t": CFG.cal_t.get(ch), "channel": ch,
                    "since": a.since, "until": a.until})
        out[ch] = res
        p = ROOT / "evaluate" / "backtest" / "reports" / f"thresholds_{ch}.json"
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps(res, ensure_ascii=False, indent=1))
        print(ch, json.dumps(res, ensure_ascii=False))

    if a.archive_daily:
        import time as _t
        d = a.date or _t.strftime("%Y-%m-%d")
        p = DAILY / f"{d}.json"
        if p.exists() and not a.rebuild_daily:
            print("daily", p.name, "exists -> skip（只写一次）")
        else:
            DAILY.mkdir(parents=True, exist_ok=True)
            doc = {"date": d, "kind": "snapshot", "generated_at": _t.strftime("%Y-%m-%d %H:%M:%S"),
                   "since": a.since, "until": a.until, "search": bool(a.search), "final": True,
                   "auto_apply": False,
                   "rule": "只读：当日阈值标定快照（一天一档只写一次），只出建议不改 config；"
                           "offline 规则④ 拿各日日档算 cuts 跨窗极差",
                   "channels": out}
            p.write_text(json.dumps(doc, ensure_ascii=False, indent=1))
            print("daily", p.name, "written")
    return 0


if __name__ == "__main__":
    sys.exit(main())
