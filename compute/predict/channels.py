"""compute/predict/channels.py — 频道适配层：去水 → λ → 泊松 → 三向 → 分档 → 频道。

每个频道独立重算，命中率不跨频道合并。输入是 ingest/align 之后的「对齐事实行」：

  fact = {
    fid, date, match_time, league, home, away, score,
    markets: {
      "1x2": {"odds": [主胜赔, 平赔, 客胜赔]},
      "ah":  {"handicap": -0.5, "home_water": 0.92, "away_water": 0.96},
      "bd":  {"handicap": -1, "odds": [.., .., ..]},      # 可选
      "jz":  {"handicap": -1, "odds": [.., .., ..]},      # 可选
      "ou":  {"line": 2.5, "over": 1.95, "under": 1.90}   # 可选
    },
    form: {"home_gd": .., "away_gd": ..},                 # 可选
  }
"""
from __future__ import annotations

from compute.settings import CFG
from compute.predict import dewater, lambda_solver, stars as star_mod
from compute.predict import poisson

def _skip(ch, reason):
    return {"channel": ch, "status": "skip", "reason": reason}


def display(fact):
    """看板展示字段（纯格式化，口径见 fmt.py；不做任何概率/星级计算）。"""
    from compute.predict import fmt
    m = fact.get("markets") or {}
    ids = fact.get("ids") or {}
    ah = m.get("ah") or {}
    hcap = ah.get("handicap")
    jn = ids.get("jingcai_no") or ""
    return {
        "t": fmt.hhmm(fact.get("match_time") or ""),
        "sd": fmt.win_day(fact.get("date") or "", fact.get("match_time") or ""),
        "lg": fact.get("league") or "",
        "h": fact.get("home") or "",
        "a": fact.get("away") or "",
        "sc": fact.get("score") or "",
        "bn": ids.get("beidan_no") or "",
        "jn": jn,
        # 2026-12-21 竞足行自己的编号：星期按 sales_day(12:00 分界) 重算，不再借北单号
        "jzno": fmt.jz_no(jn, fact.get("date") or "", fact.get("match_time") or ""),
        "od": (m.get("1x2") or {}).get("odds") or [],
        # 竞彩官方赔率：jod=0 盘胜平负 [胜,平,负]；jrd=让球胜平负（对应 markets.jz.handicap）
        "jod": (m.get("jz") or {}).get("odds") or [],
        "jrd": (m.get("jz") or {}).get("odds_rq") or [],
        "ah": {"t": fmt.handicap_body(hcap) if hcap is not None else "", "w": ah.get("home_water")},
    }


def base_engine(fact):
    """通用引擎：欧赔 → 去水 → λ 反解 → 泊松。返回 (ctx, err)。"""
    m = (fact.get("markets") or {})
    o = (m.get("1x2") or {}).get("odds")
    if not o or len(o) != 3 or not all(o):
        return None, "no 1x2 odds"
    p, method, k = dewater.dewater(o)
    ou = m.get("ou") or {}
    total_target = lambda_solver.total_target_from_market(ou.get("over"), ou.get("under"), ou.get("line", 2.5))
    src = "over_under" if total_target else "fallback"
    lam = lambda_solver.solve(p[0], p[1], p[2], total_target=total_target, total_source=src)
    lh, la = lam["lh"], lam["la"]
    # 2026-12-19 对齐旧仓 engine_alt.build_lambdas：主客双向 + 场均净胜球截断 ±2.0
    f = fact.get("form") or {}
    wl = float(CFG.adjust.form_lh_weight)
    wa = float(CFG.adjust.get("form_la_weight", wl))
    clip = float(CFG.adjust.get("form_clip", 0) or 0)

    def _cf(v):
        x = float(v)
        return max(-clip, min(clip, x)) if clip > 0 else x

    if f.get("home_gd") is not None:
        lh = max(0.15, lh + wl * _cf(f["home_gd"]))
    if f.get("away_gd") is not None:
        la = max(0.15, la + wa * _cf(f["away_gd"]))
    return {
        "devig": p, "devig_method": method, "devig_k": k,
        "lam": lam, "lh": lh, "la": la,
        "tri": poisson.tri(lh, la), "market_fav": p.index(max(p)),
    }, None


def ch_hk(fact, ctx):
    """HKJC 主客和：三向 argmax + 温度校准 + at_least 阈值。"""
    p3 = star_mod.calibrate_tri(ctx["tri"], "hk")
    idx = max(range(3), key=lambda i: p3[i])
    prob = p3[idx]
    st = star_mod.star_of("hk", prob)
    div = idx != ctx["market_fav"]
    st, notes = star_mod.apply_adjust(st, direction_divergence=div)
    floor = star_mod.p_floor("hk")
    gap = floor is not None and prob < floor
    return {"channel": "hk", "status": "ok", "pick": ["home", "draw", "away"][idx],
            "pick_cn": ["主胜", "平局", "客胜"][idx], "prob": round(prob, 4),
            "cover_prob": round(prob, 4), "star": st, "gap_watch": bool(gap),
            "notes": notes, "probs": [round(x, 4) for x in p3]}


def ch_tg(fact, ctx):
    """总进球：Top3 覆盖概率 → 星；覆盖概率 ≠ 中奖率。"""
    tops = poisson.top_total_goals(ctx["lh"], ctx["la"], 3)
    cov = sum(t["prob"] for t in tops)
    p3 = star_mod.calibrate_tri([t["prob"] for t in tops] + [max(0.0, 1 - cov)], "tg")
    cov_cal = sum(p3[:3])
    st = star_mod.star_of("tg", cov_cal)
    return {"channel": "tg", "status": "ok", "pick": "total_goals_top3",
            "pick_cn": "/".join(str(t["total_goals"]) for t in tops),
            "prob": round(cov_cal, 4), "cover_prob": round(cov_cal, 4), "star": st,
            "gap_watch": False, "notes": [], "top3": tops}


def ch_hg(fact, ctx):
    """胜负过关：北单 bd.cur 半球盘 2way（无走盘），主客是水位不是 SP。

    旧实现读 markets.ah（亚盘四分之一盘），把亚盘的 1.25/0.75 当成了胜负过关盘 ——
    两点都错：口径不同（亚盘可走半盘）、且 HKJC 独有场次根本没有北单胜负过关盘。
    """
    bd = (fact.get("markets") or {}).get("bd") or {}
    cur = bd.get("cur") or {}
    hcap = cur.get("handicap")
    if hcap is None:
        return _skip("hg", "no bd cur (胜负过关) handicap")
    hcap = float(hcap)
    w, l = poisson.handicap_2way(ctx["lh"], ctx["la"], hcap)
    p2 = star_mod.calibrate_tri([w, l], "hg")
    idx = 0 if p2[0] >= p2[1] else 1
    prob = p2[idx]
    st = star_mod.star_of("hg", prob)
    st, notes = star_mod.apply_adjust(st, handicap=hcap)
    floor = star_mod.p_floor("hg")
    gap = floor is not None and prob < floor
    # 口径：canonical handicap 主让为正（hcap>0 主队让球）；hg 主客是水位不是 SP
    home_txt = ("主队让%s" % hcap) if hcap > 0 else (("主队受让%s" % -hcap) if hcap < 0 else "主队平手")
    away_txt = ("客队让%s" % -hcap) if hcap < 0 else (("客队受让%s" % hcap) if hcap > 0 else "客队平手")
    rec = {"channel": "hg", "status": "ok", "pick": "home" if idx == 0 else "away",
           "pick_cn": home_txt if idx == 0 else away_txt,
           "probs": [round(x, 4) for x in p2],
           "prob": round(prob, 4), "cover_prob": round(prob, 4), "star": st,
           "handicap": hcap, "pair": "bd.cur", "gap_watch": bool(gap), "notes": notes}
    # 盘口来源：bd_history 回填的 bd.cur 没有水位 → 只评方向与星级，不进 EV
    if cur.get("src"):
        rec["hcp_src"] = cur["src"]
    if cur.get("home") is not None and cur.get("away") is not None:
        rec["odds"] = [round(float(cur["home"]) + 1.0, 2), round(float(cur["away"]) + 1.0, 2)]
    return rec


def _hc_cap(key, mk):
    """取该频道的让球盘口。bd 必须用 bd.open（北单「让球胜平负」整数盘）；
    bd.handicap 是「胜负过关」的半球盘，拿它跑三向会让让平恒为 0。"""
    if key == "bd":
        op = mk.get("open") or {}
        if op.get("handicap") is not None:
            return float(op["handicap"])
        h = mk.get("handicap")
        if h is None:
            return None
        h = float(h)
        # 旧快照兜底：胜负过关盘恒为半球（±0.5/±1.5…），整数 flat 只会是让球胜平负
        return h if abs(h - round(h)) < 1e-9 else None
    h = mk.get("handicap")
    return float(h) if h is not None else None


def _handicap_channel(ch, fact, ctx, key, pool_probs=None):
    mk = (fact.get("markets") or {}).get(key) or {}
    hcap = _hc_cap(key, mk)
    if hcap is None:
        return _skip(ch, f"no {key} handicap")
    w, d, l = poisson.handicap_3way(ctx["lh"], ctx["la"], hcap)
    p3 = star_mod.calibrate_tri([w, d, l], ch)
    idx = max(range(3), key=lambda i: p3[i])
    prob = p3[idx]
    st = star_mod.star_of(ch, prob, pool_probs)
    st, notes = star_mod.apply_adjust(st, handicap=hcap)
    floor = star_mod.p_floor(ch)
    gap = floor is not None and prob < floor
    rec = {"channel": ch, "status": "ok", "pick": ["w", "d", "l"][idx],
           "pick_cn": ["让胜", "让平", "让负"][idx], "prob": round(prob, 4),
           "cover_prob": round(prob, 4), "star": st, "handicap": hcap,
           "gap_watch": bool(gap), "notes": notes, "probs": [round(x, 4) for x in p3]}
    # 盘口来源：快照自带（有水位/SP）vs bd_history 回填（历史期 500 已撤 SP，只有让球数）
    # → 回填行只评方向与星级，不进 EV/赔率口径（没 odds 就没有 EV，publish 侧也不发 value）
    src = (mk.get("open") or {}).get("src") if key == "bd" else mk.get("src")
    if src:
        rec["hcp_src"] = src
    odds = (mk.get("open") or {}).get("odds") if key == "bd" else mk.get("odds")
    if odds and len(odds) == 3:
        rec["odds"] = [float(x) for x in odds]
    return rec


def ch_bd(fact, ctx, pool_probs=None):
    return _handicap_channel("bd", fact, ctx, "bd", pool_probs)


def ch_jz(fact, ctx):
    """竞足让球胜平负 + 竞足胜平负（无让球，仅对照展示，不进票）。"""
    rec = _handicap_channel("jz", fact, ctx, "jz")
    if rec.get("status") != "ok":
        return rec
    tri = star_mod.calibrate_tri(ctx["tri"], "jz")
    i3 = max(range(3), key=lambda i: tri[i])
    rec["plain"] = {"pick": ["home", "draw", "away"][i3],
                    "pick_cn": ["主胜", "平局", "客胜"][i3],
                    "prob": round(float(tri[i3]), 4)}
    rec["p3"] = [round(float(x), 4) for x in tri]
    return rec


CHANNELS = {"hk": ch_hk, "tg": ch_tg, "hg": ch_hg, "bd": ch_bd, "jz": ch_jz}


def predict_fact(fact, channels=("hk", "tg", "hg", "bd", "jz"), pool_probs=None):
    """对一条对齐事实跑全部频道。返回 {'engine':..,'channels':{..},'skipped':{..}}"""
    ctx, err = base_engine(fact)
    if err:
        return {"fid": fact.get("fid"), "engine": {"status": "skip", "reason": err}, "channels": {}}
    out, skipped = {}, {}
    for ch in channels:
        r = CHANNELS[ch](fact, ctx, pool_probs) if ch == "bd" else CHANNELS[ch](fact, ctx)
        if r.get("status") == "skip":
            skipped[ch] = r["reason"]
            continue
        out[ch] = r
    return {
        "fid": fact.get("fid"), "date": fact.get("date"),
        "engine": {
            "status": "ok", "lh": ctx["lh"], "la": ctx["la"],
            "lsum": round(ctx["lh"] + ctx["la"], 4),
            "dist": poisson.dist8(ctx["lh"], ctx["la"]),
            "devig": [round(x, 4) for x in ctx["devig"]],
            "devig_method": ctx["devig_method"], "devig_k": round(ctx["devig_k"], 4),
            "lambda": ctx["lam"], "tri": [round(x, 4) for x in ctx["tri"]],
        },
        "channels": out, "skipped": skipped,
        "display": display(fact),
    }
