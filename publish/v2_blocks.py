"""publish/v2_blocks.py — a5-B 六块导出：channels / factors / star_rule / parlay / parlay_view / today。

纪律（与 gen_v2.py 同）：
  * 只读：dist/predictions.json、dist/parlay.json（compute 中间产物）、evaluate/ledger/ledger.json
    （评估出口，单向只读引用，不写回）、config/rules.yaml（阈值唯一来源）；
  * 不重算概率/星级；已完场判命中复用 evaluate/ledger/ledger.py::settle（口径只一处，不复制逻辑）；
  * 新仓没有的口径一律写 null（cns_th / wraw / return_rate / 旧仓硬编码 factors …），绝不伪造；
  * 六块结构对齐旧看板 docs/data/v2.json 的消费点（publish/assets/v2.js L310–400 / L665–760 / L835–870）。
"""
from __future__ import annotations

from math import prod
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

LABELS = {
    "hk": ("HKJC 主客和", "HKJC 固定赔率三向 · 主胜/和/客胜"),
    "tg": ("总进球", "总进球前三档覆盖概率"),
    "bd": ("北单 让球胜平负", "北单整数让球三向 · 主赢盘/走盘/客赢盘"),
    "hg": ("胜负过关", "北单胜负过关半球盘两选（无走盘）"),
    "jz": ("竞足 让球", "让球胜平负（让平=走盘），对照盘为无让球三向"),
}
CH_ORDER = ("hk", "tg", "bd", "hg", "jz")
PARLAY_CH = ("jz", "bd", "hg", "hk")


def _pct(hit, n):
    return round(100.0 * float(hit) / float(n), 1) if n else None


def _hc_txt(ch, rec):
    """盘口文字（前端 today.top[].ht 用）；hk 是固定赔率三向无盘口。"""
    if ch == "hk":
        return "HKJC 主客和"
    h = rec.get("handicap")
    if h is None:
        return ""
    try:
        from compute.predict import fmt
        b = fmt.handicap_body(h) or ""
    except Exception:
        b = "%+g" % float(h)
    return ("让" + b) if ch == "jz" else b


def _settle():
    """复用评估侧结算函数（读不到就退化为不结算，不自己写一套）。"""
    try:
        from evaluate.ledger import ledger as L
        for name in ("settle", "hit_of"):
            fn = getattr(L, name, None)
            if fn:
                return fn
    except Exception:  # pragma: no cover
        pass
    return None


def _is_hit(fn, ch, rec, sh, sa):
    """结算结果 'hit' | 'miss' | 'push' | None（口径与 evaluate/ledger 完全一致）。"""
    if fn is None or sh is None or sa is None:
        return None
    try:
        r = fn(ch, rec, sh, sa)
    except Exception:
        return None
    if isinstance(r, tuple):
        r = r[0]
    return r if r in ("hit", "miss", "push") else None


# ── 1. channels：各频道星级命中率（样本来自 evaluate/ledger 累计） ──────────
def channels(ledger):
    out = {}
    bcs = (ledger or {}).get("by_channel_star") or {}
    win = (ledger or {}).get("window")
    for ch in CH_ORDER:
        stars, n, hit = {}, 0, 0
        for st in range(1, 6):
            b = ((bcs.get(ch) or {}).get("star%d" % st)) or {}
            sn = int(b.get("n") or 0)
            sh = int(b.get("hit") or 0)
            stars[str(st)] = {"n": sn, "hit": sh, "rate": _pct(sh, sn)}
            n += sn
            hit += sh
        stars["0"] = {"n": None, "hit": None, "rate": None}   # 观望不计战绩（新仓口径）
        out[ch] = {
            "label": LABELS[ch][0], "note": LABELS[ch][1],
            "n": n, "hit": hit, "rate": _pct(hit, n),
            "stars": stars,
            "cns_th": None,          # 新仓无 CNS 一致度过滤
            "watch": {"n": None, "hit": None, "rate": None},
            "window": win,
            "scope": "evaluate/ledger 累计（★1~★5 已结算场次）；★0 观望不计战绩",
        }
    return out


def _agg_by(chs, matches):
    """按 (日, 频道, ★) 聚合已结算场次 → ({日: {频道: {★: [n, hit]}}}, [日期...])。

    channels_from_matches（窗口合计）与 daily_from_matches（逐日）共用这一处遍历，
    保证「同一场算不算样本、命中怎么判」只有一套口径。
    """
    per = {}
    days = []
    for m in matches or []:
        d = m.get("d")
        if d:
            days.append(d)
        for ch in chs:
            b = m.get(ch)
            if not isinstance(b, dict) or b.get("hit") is None:
                continue
            st = int(b.get("star") or 0)
            if st < 1 or st > 5:
                continue
            a = per.setdefault(d or "", {}).setdefault(ch, {}).setdefault(st, [0, 0])
            a[0] += 1
            a[1] += 1 if b.get("hit") else 0
    return per, days


def _sum_chan(node):
    """{★: [n, hit]} → (n, hit, stars) 求和（★1~★5）。"""
    stars, n, hit = {}, 0, 0
    for st in range(1, 6):
        a = (node or {}).get(st) or [0, 0]
        sn, sh = a[0], a[1]
        stars[str(st)] = {"n": sn, "hit": sh, "rate": _pct(sh, sn)}
        n += sn
        hit += sh
    return n, hit, stars


def channels_from_matches(matches):
    """频道命中率 = 看板展示窗口内 matches 的判定现算（与页面看到的逐场一致）。

    为什么不用 ledger 累计：看板只展示 display.history_days（30 天），而 evaluate/ledger
    是切链后的累计（3 天 / 22 场）→ 同一屏上 channels 与 factors/matches 口径打架、
    样本过小。这里改成同源现算；settle 仍只有 evaluate/ledger.settle 一处（matches.hit 就是它的结果）。
    无任何已结算行 → 返回 None（调用方保留 ledger 版本）。
    """
    per, days = _agg_by(CH_ORDER, matches)
    tot = {}
    for _d, chs in (per or {}).items():
        for ch, node in chs.items():
            dst = tot.setdefault(ch, {})
            for st, a in node.items():
                acc = dst.setdefault(st, [0, 0])
                acc[0] += a[0]
                acc[1] += a[1]
    if not tot:
        return None
    out = {}
    for ch in CH_ORDER:
        n, hit, stars = _sum_chan(tot.get(ch))
        stars["0"] = {"n": None, "hit": None, "rate": None}
        out[ch] = {
            "label": LABELS[ch][0], "note": LABELS[ch][1],
            "n": n, "hit": hit, "rate": _pct(hit, n),
            "stars": stars,
            "cns_th": None,
            "watch": {"n": None, "hit": None, "rate": None},
            "window": [min(days), max(days)] if days else None,
            "scope": "看板展示窗口内已结算场次现算（★1~★5）；★0 观望不计战绩",
        }
    return out


def daily_from_matches(matches):
    """逐日战绩（候补⑧）：每天 × 每频道 已结算场次 / 命中 / 命中率。

    与 channels_from_matches 共用 _agg_by（口径单点）：同一天的 n 求和 === channels 的 n。
    前端「近 30 天逐日战绩」只渲染不重算。无任何已结算行 → 返回 None。
    """
    per, days = _agg_by(CH_ORDER, matches)
    if not per:
        return None
    cnt = {}
    for m in matches or []:
        d = m.get("d")
        if d:
            cnt[d] = cnt.get(d, 0) + 1
    rows = []
    for d in sorted(per, reverse=True):
        if not d:
            continue
        chs = per[d]
        node = {"d": d, "m": cnt.get(d, 0), "ch": {}}
        for ch in CH_ORDER:
            n, hit, _stars = _sum_chan(chs.get(ch))
            node["ch"][ch] = {"n": n, "hit": hit, "rate": _pct(hit, n)}
        rows.append(node)
    if not rows:
        return None
    known = sorted(d for d in (days or []) if d)
    return {
        "rows": rows,
        "since": known[0] if known else None,
        "until": known[-1] if known else None,
        "scope": "看板展示窗口内已结算场次现算（★1~★5，与 channels 同一遍历）；★0 观望不计战绩",
    }


# ── 2. factors：概率分差档命中率（由预测 + 赛果现算，走同一结算口径） ──────
BUCKETS = (("gap_lt05", 0.0, 0.05), ("gap_05_10", 0.05, 0.10), ("gap_gt10", 0.10, 9.99))


def _lgbm_dirs():
    """dist/lgbm.json::records 的 fid→dir（LGBM 只读旁路；读不到就空 dict → 无样本）。"""
    try:
        import json
        d = json.loads((ROOT / "dist" / "lgbm.json").read_text())
        return {str(r.get("fid")): r.get("dir") for r in (d.get("records") or [])
                if r.get("status") == "ok" and r.get("dir")}
    except Exception:
        return {}


_DIRS = ("home", "draw", "away")


def _depth_fav(pred_doc, fn):
    """深盘档对照（反事实统计）：|让球|≥1.5 的场次假设一律买上盘（让球方）。

    现行规则下这些场次一律观望（rules.yaml adjust.deep_handicap_watch），所以拿不到现成判定；
    这里按 evaluate/ledger.settle 的口径自己反算赢盘率，只作对照，不进任何出单。
    """
    if fn is None:
        return {"n": 0, "hit": 0}
    from evaluate.ledger.ledger import parse_score
    n = h = 0
    for p in pred_doc.get("predictions") or []:
        sa_ = parse_score((p.get("display") or {}).get("sc") or "")
        if not sa_:
            continue
        sh, sg = sa_
        ch = rec = None
        for c in ("hg", "bd", "jz"):
            r = (p.get("channels") or {}).get(c)
            if r and r.get("handicap") is not None:
                ch, rec = c, r
                break
        if rec is None:
            continue
        hcap = float(rec["handicap"])
        if abs(hcap) < 1.5:
            continue
        fav = ("home" if hcap > 0 else "away") if ch == "hg" else ("w" if hcap > 0 else "l")
        res = fn(ch, {"handicap": hcap, "pick": fav}, sh, sg)
        if res not in ("hit", "miss"):
            continue
        n += 1
        h += 1 if res == "hit" else 0
    return {"n": n, "hit": h}


def factors(pred_doc):
    fn = _settle()
    tally = {k: {"n": 0, "hit": 0} for k, _, _ in BUCKETS}
    LG = _lgbm_dirs()
    lgt = {"on": {"n": 0, "hit": 0}, "off": {"n": 0, "hit": 0}}
    if fn is not None:
        from evaluate.ledger.ledger import parse_score
        for p in pred_doc.get("predictions") or []:
            sc = (p.get("display") or {}).get("sc") or ""
            sa_ = parse_score(sc)
            if not sa_:
                continue
            sh, sg = sa_
            best = None
            for ch in CH_ORDER:
                rec = (p.get("channels") or {}).get(ch)
                if not rec:
                    continue
                key = (int(rec.get("star") or 0), -CH_ORDER.index(ch))
                if best is None or key > best[0]:
                    best = (key, ch, rec)
            if best is None:
                continue
            _, ch, rec = best
            hit = _is_hit(fn, ch, rec, sh, sg)
            if hit in (None, "push"):
                continue
            raw = [float(x) for x in (rec.get("probs") or [])]
            pr = sorted(raw, reverse=True)
            if len(pr) < 2:
                continue
            gap = pr[0] - pr[1]
            for k, lo, hi in BUCKETS:
                if lo <= gap < hi:
                    tally[k]["n"] += 1
                    tally[k]["hit"] += 1 if hit == "hit" else 0
                    break
            # LGBM 只读旁路对照：按「LGBM 三向 argmax 是否与该频道 argmax 同向」分组，
            # 两组都只看该频道自身的命中率；LGBM 不进任何出单，纯对照。
            if len(raw) == 3:
                lg_dir = LG.get(str(p.get("fid")))
                if lg_dir in _DIRS:
                    t = lgt["on" if lg_dir == _DIRS[raw.index(max(raw))] else "off"]
                    t["n"] += 1
                    t["hit"] += 1 if hit == "hit" else 0
    out = {}
    for k, _, _ in BUCKETS:
        t = tally[k]
        out[k] = {"label": k, "n": t["n"] or None,
                  "hit": t["hit"] if t["n"] else None,   # 有样本就是 0 也要给 0（别把 0 中当无样本）
                  "rate": _pct(t["hit"], t["n"])}
    out["lgbm_on"] = {"label": "LGBM 三向同向", "n": lgt["on"]["n"] or None,
                      "hit": lgt["on"]["hit"] if lgt["on"]["n"] else None,
                      "rate": _pct(lgt["on"]["hit"], lgt["on"]["n"])}
    out["lgbm_off"] = {"label": "LGBM 反向", "n": lgt["off"]["n"] or None,
                       "hit": lgt["off"]["hit"] if lgt["off"]["n"] else None,
                       "rate": _pct(lgt["off"]["hit"], lgt["off"]["n"])}
    out["depth_fav"] = {"label": "深盘(≥1.5)买上盘", "n": None, "rate": None}
    df = _depth_fav(pred_doc, fn)
    out["depth_fav"] = {"label": "深盘(≥1.5)买上盘", "n": df["n"] or None,
                        "hit": df["hit"] if df["n"] else None,
                        "rate": _pct(df["hit"], df["n"])}
    out["note"] = ("LGBM 在新仓是只读旁路（dist/lgbm.json，未入出单流程）：on/off 分组只看"
                   "「该频道三向 argmax 是否与 LGBM argmax 同向」下该频道自己的命中率，纯对照；"
                   "深盘档是反事实统计（|让球|≥1.5 现行一律观望，不出单），样本极小只作参考；"
                   "分差档为预测窗口内已完场自算，样本小只作参考")
    return out


# ── 3. star_rule：全部取 config/rules.yaml 原文数值 ────────────────────────
def star_rule(rules, pred_doc):
    rules = rules or {}
    st = rules.get("stars") or {}
    ver = rules.get("version") or (pred_doc.get("versions") or {}).get("rule_version")

    def tbl(ch):
        t = st.get(ch) or {}
        rows = t.get("table") or []
        cap = t.get("star_cap")
        sfx = ("（星级封顶 ★%d）" % int(cap)) if cap else ""
        if rows:
            return " ".join("%s→★%d" % (r[0], r[1]) for r in rows) + sfx
        if t.get("quantiles"):
            return "分位 %s（fallback %s）%s" % (t["quantiles"], t.get("fallback_cuts"), sfx)
        return "—" + sfx

    pf = rules.get("p_floor") or {}
    adj = rules.get("adjust") or {}
    cal = rules.get("cal_t") or {}
    pa = rules.get("parlay") or {}
    hk_rows = (st.get("hk") or {}).get("table") or []
    return {
        "text": "概率阈值（有序从高到低）：" + "；".join("%s %s" % (c, tbl(c)) for c in CH_ORDER),
        "text_jz": "jz：竞足让球胜平负，整数让球，让平=走盘；对照盘无让球三向只作展示、不入评星",
        "text_floor": "概率地板 p_floor（低于地板不带方向，锁观望）：" + "，".join(
            "%s %s" % (k, "不设地板" if self_v is None else self_v) for k, self_v in sorted(pf.items())),
        "text_alt": "修正项（只降不升）：方向分歧 %+d 星；深盘买上盘 %+d 星；深盘 ≥%s 球 → 一律观望（★0）" % (
            int(adj.get("direction_divergence") or 0), int(adj.get("deep_handicap_buy_favorite") or 0),
            adj.get("deep_handicap_watch")),
        "text_hk": "hk：HKJC 主客和固定赔率三向，概率温度 T=%s；最大概率 < %d%% 不出方向（观望）" % (
            cal.get("hk"), 45),
        "thr": [float(r[0]) for r in hk_rows],
        "thr_quantile": [float(x) for x in ((st.get("bd") or {}).get("quantiles") or [])],
        "parlay_min": int(pa.get("min_star") or 0),
        "parlay_note": "串关 min_star=%s，min_p=%s，legs_max=%s，排除=%s" % (
            pa.get("min_star"), pa.get("min_p"), pa.get("legs_max"), pa.get("exclude")),
        "version": ver,
    }


# ── 4. parlay：串关腿的星级命中率（min_star 以上累计） ────────────────────
def parlay(ledger, rules):
    ms = int(((rules or {}).get("parlay") or {}).get("min_star") or 0)
    lo = max(1, ms)
    bcs = (ledger or {}).get("by_channel_star") or {}
    out = {"min_star": ms, "legs_max": ((rules or {}).get("parlay") or {}).get("legs_max"),
           "window": (ledger or {}).get("window"), "ch": {}}
    for ch in CH_ORDER:
        n = hit = 0
        for st in range(lo, 6):
            b = ((bcs.get(ch) or {}).get("star%d" % st)) or {}
            n += int(b.get("n") or 0)
            hit += int(b.get("hit") or 0)
        out["ch"][ch] = {"label": LABELS[ch][0], "min_star": ms, "n": n or None,
                         "hit": hit or None, "rate": _pct(hit, n),
                         "note": "覆盖口径（非方向）" if ch == "tg" else ""}
    return out


# ── 5. parlay_view：票面视图（数据源 dist/parlay.json 的 by_channel） ──────
def _sales_day(date, t):
    """销售日（12:00 分界）——口径唯一来源 compute.predict.fmt.sales_day。"""
    from compute.predict.fmt import sales_day

    return sales_day(date or "", t or "")


def parlay_view(pred_doc, parlay_doc, rules):
    pa = (rules or {}).get("parlay") or {}
    bc = (parlay_doc or {}).get("by_channel") or {}
    # 销售日（12:00 分界）由 compute 侧 by_channel 分组给定；老 parlay.json 无 sales_date
    # 时回落 predictions 的销售日 max，再退到最大开球日（不猜、不编）。
    sds = [((n or {}).get("sales_date") or "") for n in bc.values() if (n or {}).get("sales_date")]
    if not sds:
        sds = [((p.get("date") or "") and _sales_day(p.get("date"), (p.get("display") or {}).get("t")))
               for p in (pred_doc.get("predictions") or [])]
        sds = [x for x in sds if x]
    base_date = max(sds) if sds else None
    if not base_date:
        dates = [p.get("date") for p in (pred_doc.get("predictions") or []) if p.get("date")]
        base_date = max(dates) if dates else None
    min_p = pa.get("min_p") or {}
    nodes = {}
    for ch in PARLAY_CH:
        v = bc.get(ch) or {}
        legs = v.get("legs") or []
        sizes = {}
        for size in ("3", "4"):
            s = ((v.get("sizes") or {}).get(size)) or {}
            combos = s.get("combos") or []
            tickets = [{"size": int(size), "date": max([l.get("date") for l in (c.get("legs") or [])] or [base_date]),
                        "cover": c.get("cover"), "bonus": c.get("bonus"), "legs": c.get("legs") or [],
                        "status": "pend", "live": False, "n_hit": 0, "hit": None} for c in combos]
            sizes[size] = {"size": int(size), "n": s.get("n") or 0, "legs": len(legs),
                           "first_cover": (combos[0].get("cover") if combos else None),
                           "first_bonus": (combos[0].get("bonus") if combos else None),
                           "one_shot": None, "win": None, "loss": None, "pend": len(tickets),
                           "tickets": tickets}
        top = (sizes.get("3", {}).get("tickets") or [None])[0]
        nodes[ch] = {
            "label": LABELS[ch][0], "date": (v.get("date") or base_date),
            "sales_date": (v.get("sales_date") or v.get("date") or base_date),
            "legs": len(legs), "legs5": sum(1 for l in legs if float(l.get("p") or 0) >= 0.55),
            "tier": None, "gate_p": None, "gate_base_p": None, "gate_n": None,
            "relaxed": False, "min_p": min_p.get(ch),
            "sizes": sizes,
            "top5": ({"size": 3, "cover": top.get("cover"), "bonus": top.get("bonus"),
                      "legs": top.get("legs") or []} if top else None),
            "live": False, "pending": None,
        }
    return {"min_star": int(pa.get("min_star") or 0), "sizes": [3, 4], "return_rate": None,
            "base_date": base_date, "today": base_date, "now": base_date, "cur_day": base_date,
            "sales_cutoff": 12,
            "live": False, "base_total": None, "base_pending": None, "review": None,
            "legs_ok": (parlay_doc or {}).get("n_legs"), "ch": nodes,
            "note": "票面由 compute/predict/parlay.py::by_channel 出，publish 只做形状映射；"
                    "返奖率/门槛/复盘无新仓口径 → null"}


def parlay_hist_files(view_doc, generated_at):
    """按销售日切出「该日票面」文件，供前端 data/parlay_hist/<date>.json 回看。

    只搬运不重算：parlay_view.ch 每个频道节点带自己的**销售日** sales_date
    （12:00 分界，凌晨场归前一日），归到它那天；该日其余频道给空节点
    （形状与 parlay_view.ch 一致，前端 ch 是整体替换）。
    老节点没有 sales_date 时回落它的开球日 date（不猜）。
    """
    nodes = (view_doc or {}).get("ch") or {}

    def _day(n):
        n = n or {}
        return n.get("sales_date") or n.get("date")

    dates = sorted({_day(n) for n in nodes.values() if _day(n)})
    out = {}
    for d in dates:
        chs = {}
        for ch in PARLAY_CH:
            n = nodes.get(ch) or {}
            chs[ch] = n if _day(n) == d else _empty_ch_node(ch, d, n)
        out[d] = {"date": d, "generated_at": generated_at or "", "sales_cutoff": 12,
                  "base_total": None, "base_pending": None, "ch": chs}
    return out


def _empty_ch_node(ch, d, src=None):
    """该频道该销售日无可成票腿的空节点（展示用，腿数为 0）。"""
    s = src or {}
    s = dict(s)
    sizes = {k: {"size": int(k), "n": 0, "legs": 0, "first_cover": None, "first_bonus": None,
                 "one_shot": None, "win": None, "loss": None, "pend": 0, "tickets": []}
             for k in ("3", "4")}
    return {"label": s.get("label") or LABELS[ch][0], "date": d, "sales_date": d, "legs": 0, "legs5": 0,
            "tier": None, "gate_p": s.get("gate_p"), "gate_base_p": s.get("gate_base_p"),
            "gate_n": None, "relaxed": False, "min_p": s.get("min_p"), "sizes": sizes,
            "top5": None, "live": False, "pending": None}


# ── 6. today：当日命中与最高星清单 ───────────────────────────────────────
def today(pred_doc):
    fn = _settle()
    rows = pred_doc.get("predictions") or []
    dates = [p.get("date") for p in rows if p.get("date")]
    # 展示窗口放宽到近 30 天后, 最大日期可能是明天的未开赛场次 → 当日锚点取「不晚于今天」的最大日期
    anchor = (pred_doc.get("generated_at") or "")[:10]
    past = [d for d in dates if not anchor or d <= anchor]
    day = max(past) if past else (max(dates) if dates else None)
    day_rows = [p for p in rows if p.get("date") == day]
    done = [p for p in day_rows if (p.get("display") or {}).get("sc")]
    by_ch = {}
    for ch in CH_ORDER:
        n = hit = 0
        for p in day_rows:
            rec = (p.get("channels") or {}).get(ch)
            sc = (p.get("display") or {}).get("sc") or ""
            if not rec or not sc:
                continue
            from evaluate.ledger.ledger import parse_score
            ps = parse_score(sc)
            h = _is_hit(fn, ch, rec, ps[0], ps[1]) if ps else None
            if h in (None, "push"):
                continue
            n += 1
            hit += 1 if h == "hit" else 0
        by_ch[ch] = {"label": LABELS[ch][0], "n": n or None, "hit": hit or None,
                     "rate": _pct(hit, n)}
    cand = []
    for p in day_rows:
        d = p.get("display") or {}
        for ch in CH_ORDER:
            rec = (p.get("channels") or {}).get(ch)
            if not rec:
                continue
            cand.append({"id": str(p.get("fid") or ""), "ch": ch, "star": rec.get("star"),
                         "dir": rec.get("pick_cn") or "", "p": rec.get("probs") or [],
                         "prob": rec.get("prob"), "ht": _hc_txt(ch, rec),
                         "t": d.get("t"), "h": d.get("h"), "a": d.get("a"), "lg": d.get("lg"),
                         "sc": d.get("sc") or "", "pend": not bool(d.get("sc"))})
    cand.sort(key=lambda x: (-(x.get("star") or 0), -(float(x.get("prob") or 0))))
    return {"date": day, "matches": len(day_rows), "done": len(done),
            "by_ch": by_ch, "top": cand[:5],
            "note": "当日命中按 evaluate/ledger 同一结算口径现算；未完场为 pend"}


def build(pred_doc, ledger=None, parlay_doc=None, rules=None):
    return {
        "channels": channels(ledger),
        "factors": factors(pred_doc),
        "star_rule": star_rule(rules, pred_doc),
        "parlay": parlay(ledger, rules),
        "parlay_view": parlay_view(pred_doc, parlay_doc, rules),
        "today": today(pred_doc),
    }


def load_rules(path=None):
    import yaml
    p = Path(path) if path else (ROOT / "config" / "rules.yaml")
    return yaml.safe_load(p.read_text()) or {}


def check_blocks(doc):
    """六块结构自检（给 gen_v2 --check 与测试守卫用）。"""
    errs = []
    for k in ("channels", "factors", "star_rule", "parlay", "parlay_view", "today"):
        if k not in doc:
            errs.append("block %s missing" % k)
        elif not isinstance(doc[k], dict):
            errs.append("block %s not dict" % k)
    chs = doc.get("channels") or {}
    for ch in CH_ORDER:
        c = chs.get(ch)
        if not c:
            errs.append("channels.%s missing" % ch)
            continue
        for k in ("label", "n", "hit", "rate", "stars", "cns_th", "watch"):
            if k not in c:
                errs.append("channels.%s missing %s" % (ch, k))
        for st in ("1", "2", "3", "4", "5"):
            s = (c.get("stars") or {}).get(st)
            if not isinstance(s, dict) or "n" not in s or "rate" not in s:
                errs.append("channels.%s.stars.%s bad" % (ch, st))
            elif s.get("n") and s.get("rate") is not None and not (0 <= s["rate"] <= 100):
                errs.append("channels.%s.stars.%s rate out of range" % (ch, st))
    sr = doc.get("star_rule") or {}
    for k in ("text", "text_jz", "text_floor", "text_alt", "text_hk", "thr", "parlay_min"):
        if k not in sr:
            errs.append("star_rule missing %s" % k)
    if sr.get("thr") is not None and not isinstance(sr.get("thr"), list):
        errs.append("star_rule.thr not list")
    pv = doc.get("parlay_view") or {}
    if not isinstance(pv.get("ch"), dict) or "jz" not in (pv.get("ch") or {}):
        errs.append("parlay_view.ch bad")
    else:
        for ch, node in pv["ch"].items():
            if not isinstance(node.get("sizes"), dict):
                errs.append("parlay_view.%s.sizes bad" % ch)
    td = doc.get("today") or {}
    for k in ("date", "matches", "done", "by_ch", "top"):
        if k not in td:
            errs.append("today missing %s" % k)
    return errs
