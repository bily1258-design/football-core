"""publish/gen_v2.py — v2 同构导出：dist/predictions.json → dist/product/v2.json。

目的：让旧看板（football-dashboard/docs/data/v2.json 渲染层）能用新仓产物直接喂。
纪律：
  * 只读 dist/predictions.json（+ manifest 的版本戳），不读 DB、不重算概率/星级；
  * 不写旧仓任何文件（旧仓只读）；产物落新仓 dist/product/（不入 git）；
  * 新仓没有的口径一律写 null（imp / cns / alt_adj / lg / dp / wraw…），绝不伪造；
  * 频道缺盘口（如 markets.jz 未采集）→ 该频道整体不输出（不是 0 分假记录）。

字段对照（旧 v2 → 本文件）：
  顶层  id/d/t/sd/lg/h/a/sc/bn/jn/od/ah/lam/dist/pred/pp/warn/watch/hit/src
  频道  hk{ht,p,d,star,odds,engine} / tg{g,star,cov,pick,d} /
        hg{h,ht,p,d,star} / bd{h,ht,p,d,p_,star,odds} / jz{d,p,p3,d3,h,hcp,o,star}

用法: python3 publish/gen_v2.py [--pred dist/predictions.json] [--out dist/product/v2.json] [--check]
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

# 主推优先级：先 HKJC 主客和，再让球/总进球（星级最高的胜出，同星按此序）
PRIORITY = ("hk", "tg", "bd", "hg", "jz")
STAR_CH = ("hk", "tg", "bd", "hg", "jz")

# 旧看板 hk 频道名 / 让球盘方向字面
HK_HT = "HKJC 主客和"
ONE_TWO_THREE = ["主", "和", "客"]
TG_ORDER = "goals"


def _body(h):
    from compute.predict import fmt
    return fmt.handicap_body(h) if h is not None else ""


def _hk(rec, od):
    d = {"home": "主", "draw": "和", "away": "客"}.get(rec.get("pick"), "")
    return {
        "h": None, "ht": HK_HT, "p": rec.get("probs") or [], "d": d,
        "act": None, "star": rec.get("star"), "lg": 0, "dp": 0, "alt_adj": 0,
        "hit": None, "engine": "football-core/hk", "odds": od,
    }


def _tg(rec):
    top3 = rec.get("top3") or []
    g = [[int(x["total_goals"]), x["prob"]] for x in top3]
    return {
        "g": g, "hit": None, "hit1": None, "star": rec.get("star"),
        "cov": rec.get("cover_prob"),
        "pick": g[0][0] if g else None,
        "d": ("%d球" % g[0][0]) if g else "",
    }


def _hg(rec):
    h = rec.get("handicap")
    od = rec.get("odds") or None
    return {
        "h": h, "ht": _body(h), "p": rec.get("probs") or [],
        "d": "主" if rec.get("pick") == "home" else "客",
        "star": rec.get("star"), "lg": -1, "dp": 0, "alt_adj": 0, "hit": None,
        "odds": od,
        # 胜负过关主客是水位（SP - 1），不是 SP
        "water": ([round(float(x) - 1.0, 2) for x in od] if od else None),
        "wraw": None, "up": None,
    }


def _bd(rec, mk):
    h = rec.get("handicap")
    pick = rec.get("pick")
    return {
        "h": h, "ht": _body(h), "p": rec.get("probs") or [],
        "d": {"w": "主", "d": "和", "l": "客"}.get(pick, ""),
        "p_": rec.get("prob"), "star": rec.get("star"), "lg": -1, "dp": 0,
        "alt_adj": 0, "hit": None,
        "odds": (rec.get("odds") or (mk or {}).get("odds") or None), "up": None,
    }


def _jz(rec, mk, pred, pp):
    h = rec.get("handicap")
    p3_hcp = rec.get("probs") or []
    p3 = rec.get("p3") or []            # 无让球三向胜平负（对照盘）
    plain = rec.get("plain") or {}
    o = {"d": plain.get("pick_cn") or "", "p": plain.get("prob"),
         "p3": p3, "hit": None}
    hcp = {
        "h": h, "ht": ("让" + _body(h)) if h is not None else "",
        "p": p3_hcp, "d": rec.get("pick_cn"), "p_": rec.get("prob"),
        "hit": None, "o": o, "p3": p3_hcp,
    }
    return {
        "d": rec.get("pick_cn"), "p": rec.get("prob"),
        "gap": 1 if rec.get("gap_watch") else 0, "star": rec.get("star"),
        "h": int(h) if h is not None and float(h).is_integer() else h,
        "alt_adj": 0, "hit": None, "p3": p3,
        "d3": ["让胜", "让平", "让负"], "hcp": hcp, "o": o,
        # 竞彩官方赔率（缺则空数组，前端不显示）：jod=0 盘胜平负、jrd=让球胜平负
        "jod": mk.get("jod") or [],
        "jrd": mk.get("jrd") or [],
        "watch": 1 if rec.get("gap_watch") else 0,
    }


def _main_pick(chs):
    """主推 = 星级最高的频道记录（同星按 PRIORITY 序）。无任一频道 → (None, None)。"""
    best = None
    for ch in PRIORITY:
        r = chs.get(ch)
        if not r:
            continue
        key = (r.get("star") or 0)
        if best is None or key > best[0]:
            best = (key, ch, r)
    if best is None:
        return None, None, None
    _, ch, r = best
    cn = r.get("pick_cn") or ""
    if ch == "hk":
        cn = {"home": "主胜", "draw": "平局", "away": "客胜"}.get(r.get("pick"), "")
    elif ch == "bd":
        cn = {"w": "让胜", "d": "让平", "l": "让负"}.get(r.get("pick"), "")
    elif ch == "hg":
        cn = "主" if r.get("pick") == "home" else "客"
    elif ch == "tg":
        top = (r.get("top3") or [{}])[0].get("total_goals")
        cn = ("%d球" % top) if top is not None else ""
    return ch, cn, r.get("prob")


def _judge():
    """卡片级命中判定器：口径只一处 = evaluate/ledger.settle。

    返回 (fn, parse_score, v2_blocks)；任一依赖读不到 → (None, None, None)，
    下游一律留 null（不自己写第二套结算规则）。
    """
    try:
        if str(ROOT) not in sys.path:
            sys.path.insert(0, str(ROOT))
        from publish import v2_blocks
        from evaluate.ledger.ledger import parse_score
    except Exception:  # pragma: no cover
        return None, None, None
    return v2_blocks._settle(), parse_score, v2_blocks


def _hit(vb, fn, parse_score, ch, rec, sc):
    """true=命中 / false=未中 / null=待定（走盘·观望·无比分）；star<1 不计判定。"""
    if vb is None or fn is None or not rec or not sc:
        return None
    if int(rec.get("star") or 0) < 1 or not rec.get("pick"):
        return None
    ps = parse_score(sc)
    if not ps:
        return None
    r = vb._is_hit(fn, ch, rec, ps[0], ps[1])
    return True if r == "hit" else (False if r == "miss" else None)


def _db_scores(since=None):
    """赛果权威 = ingest/football.db facts.score（backfill 写这里）。

    快照不可变、可能缺赛果（赛后才回填），display.sc 为空时用它兜底；
    两侧都没赛果 → 仍留空（不猜）。
    """
    try:
        if str(ROOT) not in sys.path:
            sys.path.insert(0, str(ROOT))
        from ingest import db as idb
        c = idb.conn()
        q, args = "SELECT fid, score FROM facts", ()
        if since:
            q, args = q + " WHERE date>=?", (since,)
        out = {str(fid): (sc or "") for fid, sc in c.execute(q, args)}
        c.close()
        return out
    except Exception:
        return {}


def build(pred_doc, ledger=None, parlay_doc=None, rules=None):
    # 展示窗口唯一口径：config/rules.yaml 的 display.history_days（前端 meta.days 也读这里）。
    # 锚点用 generated_at（同 run 内稳定）→ 导出可复算；早于窗口的场次不导出、不展示。
    from compute.settings import history_days, history_since

    days = history_days()
    anchor = (pred_doc.get("generated_at") or "")[:10] or None
    floor = history_since(anchor)
    rows = [p for p in (pred_doc.get("predictions") or [])
            if not (p.get("date") or "") or (p.get("date") or "") >= floor]
    jfn, jparse, jvb = _judge()
    # 赛果兜底（单点）：快照不可变、赛后才有赛果 → display.sc 为空时用 db facts.score 补；
    # matches / factors / today 三处统计都读 pred_doc.display.sc，补在这里口径一致。
    dbs = _db_scores(floor)
    for _p in (pred_doc.get("predictions") or []):
        _disp = _p.get("display")
        if isinstance(_disp, dict) and not (_disp.get("sc") or ""):
            _sc = dbs.get(str(_p.get("fid") or ""), "")
            if _sc:
                _disp["sc"] = _sc
    out = []
    for r in rows:
        disp = r.get("display") or {}
        chs = r.get("channels") or {}
        eng = r.get("engine") or {}
        od = disp.get("od") or []
        _ch, pred, pp = _main_pick(chs)
        any_gap = any((v or {}).get("gap_watch") for v in chs.values())
        m = {
            "id": str(r.get("fid") or ""),
            "d": r.get("date") or "",
            "t": disp.get("t") or "",
            "sd": disp.get("sd") or "",
            "lg": disp.get("lg") or "",
            "h": disp.get("h") or "",
            "a": disp.get("a") or "",
            "sc": (dbs.get(str(r.get("fid") or "")) or disp.get("sc") or ""),
            "bn": disp.get("bn") or "",
            "jn": disp.get("jn") or "",
            "jzno": disp.get("jzno") or "",
            "pred": pred,
            "pp": pp,
            "od": od,
            "warn": "⚠️" if any_gap else "🟢",
            "src": "football-core",
            "imp": None,
            "ah": disp.get("ah") or {"t": "", "w": None},
            "lam": eng.get("lsum"),
            "dist": eng.get("dist") or [],
            "cns": None,
            "watch": 1 if any_gap else 0,
            "hit": None,
        }
        if chs.get("bd"):
            m["bd"] = _bd(chs["bd"], {})
        if chs.get("hg"):
            m["hg"] = _hg(chs["hg"])
        if chs.get("hk"):
            m["hk"] = _hk(chs["hk"], od)
        if chs.get("jz"):
            m["jz"] = _jz(chs["jz"], disp, pred, pp)
        if chs.get("tg"):
            m["tg"] = _tg(chs["tg"])
        # 命中判定（历史场次按比分回填；口径 = evaluate/ledger.settle，与战绩同源）
        sc_ = m["sc"]
        for ch in ("bd", "hg", "hk", "jz", "tg"):
            b = m.get(ch)
            if isinstance(b, dict):
                b["hit"] = _hit(jvb, jfn, jparse, ch, chs.get(ch), sc_)
        jz = m.get("jz")
        if isinstance(jz, dict):
            jr = chs.get("jz") or {}
            if isinstance(jz.get("hcp"), dict):
                jz["hcp"]["hit"] = jz.get("hit")
            plain = jr.get("plain") or {}
            if isinstance(jz.get("o"), dict):
                jz["o"]["hit"] = _hit(jvb, jfn, jparse, "hk",
                                     {"pick": plain.get("pick"), "star": jr.get("star")}, sc_)
        m["hit"] = _hit(jvb, jfn, jparse, _ch, chs.get(_ch), sc_)
        out.append(m)
    out.sort(key=lambda x: (x["d"], x["t"], x["id"]))
    v = pred_doc.get("versions") or {}
    doc = {
        "meta": {
            "generated": pred_doc.get("generated_at"),
            "run_id": pred_doc.get("run_id"),
            "since": (pred_doc.get("window") or {}).get("since"),
            "until": (pred_doc.get("window") or {}).get("until"),
            "days": days,
            "since_shown": floor,
            "count": len(out),
            "src": "football-core dist/predictions.json (只读)",
            "versions": v,
        },
        "matches": out,
    }
    # a5-B 六块（channels/factors/star_rule/parlay/parlay_view/today）
    if str(ROOT) not in sys.path:
        sys.path.insert(0, str(ROOT))
    from publish import v2_blocks
    doc.update(v2_blocks.build(pred_doc, ledger, parlay_doc, rules))
    # channels 改走展示窗口内 matches 现算（口径与页面/factors 一致）；无已结算行才退回 ledger 累计
    _chs = v2_blocks.channels_from_matches(doc.get("matches"))
    if _chs:
        doc["channels"] = _chs
    # 逐日战绩（候补⑧）：与 channels 同一遍历（v2_blocks._agg_by），一天一行、前端只渲染
    _dy = v2_blocks.daily_from_matches(doc.get("matches"))
    if _dy:
        doc["daily"] = _dy
    # 前端 todayStr() 读 meta.today；与 today 块同源（口径只有一处）
    doc["meta"]["today"] = ((doc.get("today") or {}).get("date")) or anchor
    return doc


def check(doc):
    """结构自检：字段齐、dist 8 档归一、fid 唯一、频道键合法。"""
    errs = []
    seen = set()
    for m in doc["matches"]:
        mid = m["id"]
        if mid in seen:
            errs.append("dup id %s" % mid)
        seen.add(mid)
        for k in ("id", "d", "t", "sd", "lg", "h", "a", "od", "ah", "lam", "dist", "pred", "pp", "warn"):
            if k not in m:
                errs.append("%s missing %s" % (mid, k))
        d = m.get("dist") or []
        if d and (len(d) != 8 or abs(sum(d) - 1.0) > 0.02):
            errs.append("%s dist bad len=%d sum=%.4f" % (mid, len(d), sum(d)))
        for ch in ("hk", "tg", "hg", "bd", "jz"):
            if ch in m and not isinstance(m[ch], dict):
                errs.append("%s %s not dict" % (mid, ch))
    if str(ROOT) not in sys.path:
        sys.path.insert(0, str(ROOT))
    from publish import v2_blocks
    errs.extend(v2_blocks.check_blocks(doc))
    return errs


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--pred", default=str(ROOT / "dist" / "predictions.json"))
    ap.add_argument("--out", default=str(ROOT / "dist" / "product" / "v2.json"))
    ap.add_argument("--ledger", default=str(ROOT / "evaluate" / "ledger" / "ledger.json"))
    ap.add_argument("--parlay", default=str(ROOT / "dist" / "parlay.json"))
    ap.add_argument("--rules", default=str(ROOT / "config" / "rules.yaml"))
    ap.add_argument("--check", action="store_true")
    a = ap.parse_args(argv)

    pred = json.loads(Path(a.pred).read_text())
    ledger = json.loads(Path(a.ledger).read_text()) if Path(a.ledger).exists() else None
    parlay_doc = json.loads(Path(a.parlay).read_text()) if Path(a.parlay).exists() else None
    rules = None
    if str(ROOT) not in sys.path:
        sys.path.insert(0, str(ROOT))
    if Path(a.rules).exists():
        from publish import v2_blocks
        rules = v2_blocks.load_rules(a.rules)
    doc = build(pred, ledger=ledger, parlay_doc=parlay_doc, rules=rules)
    errs = check(doc)
    Path(a.out).parent.mkdir(parents=True, exist_ok=True)
    Path(a.out).write_text(json.dumps(doc, ensure_ascii=False, separators=(",", ":")))
    cov = {ch: sum(1 for m in doc["matches"] if ch in m) for ch in ("hk", "tg", "hg", "bd", "jz")}
    print(json.dumps({"out": a.out, "count": doc["meta"]["count"], "coverage": cov,
                      "errors": errs[:10], "n_errors": len(errs)}, ensure_ascii=False))
    return 1 if (a.check and errs) else 0


if __name__ == "__main__":
    sys.exit(main())
