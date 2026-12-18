"""ingest/align/normalize.py — 多源 → 对齐事实行（实体对齐 + 盘口合并 + 联赛中文）。

粒度：一场比赛一行 dict（见 compute/predict/channels.py 顶部 schema）。
对齐规则：
  * 主键 fid（titan sid）；跨源用 beidan_no / jingcai_no / sid 做二次匹配
  * 联赛名统一走 translate_league()（英/繁 → 中文），已有中文原样保留
  * 亚盘取 ah_*（若为 None 则回退 ah_open_*，并标记 asian_source=open）
  * 北单盘口来自 bjdc_pool.cur.hcp；竞足盘口来自 jingcai_onsale.handicap
"""
from __future__ import annotations

import re

LEAGUE_MAP = {
    "Premier League": "英超", "La Liga": "西甲", "Serie A": "意甲", "Bundesliga": "德甲",
    "Ligue 1": "法甲", "Championship": "英冠", "Eredivisie": "荷甲", "Primeira Liga": "葡超",
    "Brazil Serie A": "巴西甲", "MLS": "美职联", "J-League": "日职联", "K League 1": "韩K联",
}


def translate_league(name) -> str:
    if not name:
        return ""
    n = str(name).strip()
    if re.search(r"[\u4e00-\u9fff]", n):
        return n
    return LEAGUE_MAP.get(n, n)


def _f(x):
    try:
        return None if x in (None, "", "-") else float(x)
    except (TypeError, ValueError):
        return None


# 盘口符号统一（canonical）：**主让为正**（主队让球 → 正数；主队受让 → 负数）。
# 抓来的三个源（ah / bd / jz）原始符号都是「主让为负」，入库前一律取负号翻转。
def canon_handicap(raw):
    v = _f(raw)
    return None if v is None else -v


def asian_of(rec):
    """亚盘合并：主盘优先，缺失回退开盘，标记来源。"""
    if _f(rec.get("ah_handicap")) is not None:
        return {"handicap": canon_handicap(rec["ah_handicap"]),
                "handicap_raw": _f(rec["ah_handicap"]),
                "home_water": _f(rec.get("ah_home")), "away_water": _f(rec.get("ah_away"))}, "cur"
    if _f(rec.get("ah_open_handicap")) is not None:
        return {"handicap": canon_handicap(rec["ah_open_handicap"]),
                "handicap_raw": _f(rec["ah_open_handicap"]),
                "home_water": _f(rec.get("ah_open_home")), "away_water": _f(rec.get("ah_open_away"))}, "open"
    return None, None


def normalize_results(doc, bd_by_key=None, jz_by_sid=None):
    """results.json → facts 列表。bd_by_key: {(date,fid)|fid: hcp}; jz_by_sid: {sid: handicap}"""
    facts = []
    for m in doc.get("matches") or []:
        odds = [_f(m.get("odds_win")), _f(m.get("odds_draw")), _f(m.get("odds_loss"))]
        markets = {"1x2": {"odds": odds}}
        ah, asrc = asian_of(m)
        if ah:
            markets["ah"] = ah
        hk = m.get("hk") or {}
        hko = [_f(v) for v in (hk.get("odds") or [])]
        if len(hko) == 3 and all(v > 1.0 for v in hko):
            mk = {"odds": hko, "src": "titan007_hkjc"}
            hop = [_f(v) for v in (hk.get("open") or [])]
            if len(hop) == 3 and all(v > 1.0 for v in hop):
                mk["open"] = hop
            markets["hk"] = mk
        fid = str(m.get("fid") or "")
        if bd_by_key:
            pay = bd_by_key.get(fid) or bd_by_key.get((m.get("date"), fid))
            if pay:
                if isinstance(pay, dict):
                    markets["bd"] = dict(pay)
                else:   # 旧调用方传标量（仅盘口）
                    markets["bd"] = {"handicap": canon_handicap(pay), "handicap_raw": pay}
        if jz_by_sid:
            h = jz_by_sid.get(fid)          # 竞足 sid == titan fid
            if h is not None:
                markets["jz"] = {"handicap": canon_handicap(h), "handicap_raw": h,
                                 "odds": jz_by_sid.get("__odds__" + fid)}
        facts.append({
            "fid": fid, "date": m.get("date"), "match_time": m.get("match_time"),
            "league": translate_league(m.get("league")),
            "home": m.get("home_team"), "away": m.get("away_team"),
            "score": m.get("score"),
            "markets": markets,
            "form": {"home_gd": _f(m.get("home_form_gd")), "away_gd": _f(m.get("away_form_gd"))},
            "ids": {"beidan_no": m.get("beidan_no"), "jingcai_no": m.get("jingcai_no")},
            "flags": {"low_priority": bool(m.get("low_priority"))},
            "asian_source": asrc,
            "src": "legacy_results",
        })
    return facts


def bd_handicaps(pool_doc):
    """bjdc_pool → {fid|(date,fid): markets["bd"] 载荷}（形态同 beidan500.build_bd）。

    口径：open = 北单「让球胜平负」整数让球盘（3 向，含让平/走盘）；
          cur  = 北单「胜负过关」半球盘 2way（水位 = SP - 1，无走盘）。
    旧实现只取 cur.hcp 当 markets["bd"]["handicap"] —— 等于拿胜负过关的半球盘去跑
    让球胜平负三向，让平恒为 0；且丢掉了 open/cur 两套盘。此处按 500 源同形补齐。
    """
    out = {}

    def _pay(r):
        o, c = r.get("open") or {}, r.get("cur") or {}
        m = {}
        so = [_f(v) for v in (o.get("sp") or [])]
        if len(so) == 3 and all(v and v > 1.0 for v in so):
            m["open"] = {"home": round(so[0] - 1.0, 2), "away": round(so[2] - 1.0, 2),
                         "draw": round(so[1] - 1.0, 2), "odds": [round(v, 3) for v in so],
                         "handicap": canon_handicap(o.get("hcp")),
                         "handicap_raw": _f(o.get("hcp")), "push": True}
        sc = [_f(v) for v in (c.get("sp") or [])]
        if len(sc) == 2 and all(v and v > 1.0 for v in sc):
            m["cur"] = {"home": round(sc[0] - 1.0, 2), "away": round(sc[1] - 1.0, 2),
                        "odds": [round(v, 3) for v in sc],
                        "handicap": canon_handicap(c.get("hcp")),
                        "handicap_raw": _f(c.get("hcp"))}
        head = m.get("cur") or m.get("open")
        if head:
            m["handicap"], m["handicap_raw"] = head["handicap"], head["handicap_raw"]
        else:
            h = _f(c.get("hcp"))
            if h is None:
                h = _f(o.get("hcp"))
            if h is None:
                return None
            m["handicap"], m["handicap_raw"] = canon_handicap(h), h
            m["price_missing"] = True
        m["src"] = "bjdc_pool"
        return m

    for r in pool_doc.get("rows") or []:
        pay = _pay(r)
        if not pay:
            continue
        # bjdc_pool.fid 是北单自己的场次号，与 titan fid 不同；
        # 对齐靠 hit.fid（已匹配到的 titan 场次）；没有 hit 时退回自身 fid。
        tf = str((r.get("hit") or {}).get("fid") or r.get("fid"))
        out[tf] = pay
        out[(r.get("date"), tf)] = pay
    return out


def jz_handicaps(jc_doc):
    out = {}
    for m in jc_doc.get("matches") or []:
        h = _f(m.get("handicap"))
        if h is None:
            continue
        sid = str(m.get("sid"))
        out[sid] = h
        oo = m.get("odds_official")
        if isinstance(oo, (list, tuple)) and len(oo) == 3 and all(oo):
            out["__odds__" + sid] = [float(x) for x in oo]
    return out
