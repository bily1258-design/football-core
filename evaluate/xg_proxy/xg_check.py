#!/usr/bin/env python3
"""xG 代理只读对照：ingest/derived/livedetail 的 xG 代理 vs 模型 λ vs 实际进球。

定位（与 evaluate 其它模块一致）：
  - 只读旁路：读派生层 livedetail + dist/predictions.json + facts.score；
  - 不写 config / 不写 football.db / 不出单 / 不推外部；
  - 一天一档（evaluate/xg_proxy/daily/<date>.json），一天只写一次，终档不可变；
  - 终档与新算不一致只进 report.json::daily_drift，绝不覆盖；
  - --rebuild-daily 强制重写，--recheck-daily 才重算终档比对；final = 当日预测场次全部已出比分。

用途：livedetail 的 xG 代理目前只落库未喂进 λ（ARCHITECTURE 待拍板项）。
本报告只给「喂进去值不值」的证据：代理 λ 与模型 λ 的相关性、两者对实际进球的 MAE。
n==0 / 无已结算样本 → 指标一律 null，不补 0、不编数。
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

LIVE = ROOT / "ingest" / "derived" / "livedetail"
PRED = ROOT / "dist" / "predictions.json"
DB = ROOT / "ingest" / "football.db"
OUT = ROOT / "evaluate" / "xg_proxy"
DAILY = OUT / "daily"

RULE = "xG 代理只读对照：不喂进 λ、不改 config、不出单；仅提供是否值得接入的证据"


def _pearson(xs, ys):
    n = len(xs)
    if n < 3:
        return None
    mx = sum(xs) / n
    my = sum(ys) / n
    sx = math.sqrt(sum((x - mx) ** 2 for x in xs))
    sy = math.sqrt(sum((y - my) ** 2 for y in ys))
    if sx <= 1e-12 or sy <= 1e-12:
        return None
    return round(sum((a - mx) * (b - my) for a, b in zip(xs, ys)) / (sx * sy), 4)


def _mae(pairs):
    if not pairs:
        return None
    return round(sum(abs(a - b) for a, b in pairs) / len(pairs), 4)


def _score(s):
    try:
        a, b = str(s).replace(" ", "").split("-")
        return int(a), int(b)
    except Exception:
        return None


def load_model_lambdas():
    """dist/predictions.json → {fid: (lh, la)}（engine.lambda 优先，退回 engine.lh/la）。"""
    if not PRED.exists():
        return {}
    doc = json.loads(PRED.read_text(encoding="utf-8"))
    out = {}
    for p in doc.get("predictions") or []:
        e = p.get("engine") or {}
        lam = e.get("lambda") or {}
        lh = lam.get("lh", e.get("lh"))
        la = lam.get("la", e.get("la"))
        if lh is None or la is None:
            continue
        out[str(p.get("fid"))] = (float(lh), float(la))
    return out


def load_scores(since, until):
    """facts.score → {fid: (gh, ga)}（只读 SELECT）。"""
    out = {}
    if not DB.exists():
        return out
    con = sqlite3.connect(f"file:{DB}?mode=ro", uri=True)
    try:
        for fid, sc in con.execute(
            "select fid, score from facts where date>=? and date<=? and score is not null and score!=''",
            (since, until),
        ):
            v = _score(sc)
            if v:
                out[str(fid)] = v
    finally:
        con.close()
    return out


def day_metrics(date, lams, scores):
    """单日对照指标。任一序列样本不足 → 对应指标 null。"""
    f = LIVE / f"{date}.json"
    if not f.exists():
        return None
    doc = json.loads(f.read_text(encoding="utf-8"))
    ph, pa, mh, ma = [], [], [], []
    eh, ea, ph_act, pa_act, mh_act, ma_act = [], [], [], [], [], []
    for fid, row in doc.items():
        xg = row.get("xg") or {}
        ml = lams.get(str(fid))
        if not ml:
            continue
        if xg.get("xg_h3") is None or xg.get("xg_a3") is None:
            continue
        p_h, p_a = float(xg["xg_h3"]), float(xg["xg_a3"])
        m_h, m_a = ml
        ph.append(p_h); pa.append(p_a); mh.append(m_h); ma.append(m_a)
        sc = scores.get(str(fid))
        if sc:
            ph_act.append((p_h, sc[0])); pa_act.append((p_a, sc[1]))
            mh_act.append((m_h, sc[0])); ma_act.append((m_a, sc[1]))
    n = len(ph)
    n_score = len(ph_act)
    role = {
        "hg": {"proxy": [round(x, 3) for x in ph], "model": [round(x, 3) for x in mh]},
        "ag": {"proxy": [round(x, 3) for x in pa], "model": [round(x, 3) for x in ma]},
        "goals_h": [s for _, s in ph_act],
        "goals_a": [s for _, s in pa_act],
    }
    mae_p_h = _mae(ph_act)
    mae_m_h = _mae(mh_act)
    mae_p_a = _mae(pa_act)
    mae_m_a = _mae(ma_act)
    doc_out = {
        "date": date,
        "n": n,
        "n_score": n_score,
        "corr": {"lh": _pearson(ph, mh), "la": _pearson(pa, ma)},
        "ratio": {
            "lh": round(sum(ph) / sum(mh), 4) if n and sum(mh) > 0 else None,
            "la": round(sum(pa) / sum(ma), 4) if n and sum(ma) > 0 else None,
        },
        "mae": {"proxy_h": mae_p_h, "model_h": mae_m_h, "proxy_a": mae_p_a, "model_a": mae_m_a},
        "mae_delta": {
            "h": round(mae_p_h - mae_m_h, 4) if (mae_p_h is not None and mae_m_h is not None) else None,
            "a": round(mae_p_a - mae_m_a, 4) if (mae_p_a is not None and mae_m_a is not None) else None,
        },
        "raw": role,
    }
    doc_out["verdict"] = _verdict(doc_out)
    return doc_out


def _verdict(d):
    """证据结论：负 delta = 代理比模型更贴实际进球（代理有增益）。"""
    n_score = d.get("n_score") or 0
    if n_score < 25:
        return {"state": "insufficient_data", "note": f"已结算样本 n={n_score} < 25，不下结论"}
    dh, da = (d.get("mae_delta") or {}).get("h"), (d.get("mae_delta") or {}).get("a")
    if dh is None or da is None:
        return {"state": "insufficient_data", "note": "MAE 缺失"}
    if dh < 0 and da < 0:
        return {"state": "proxy_better", "note": "主客两侧 MAE 均低于模型：接入值得进一步验证"}
    if dh > 0 and da > 0:
        return {"state": "model_better", "note": "主客两侧 MAE 均高于模型：暂不建议接入"}
    return {"state": "mixed", "note": "主客方向不一致：不下结论"}


def archive_daily(by_day, today, *, rebuild=False, recheck=False, existing=()):
    """一天一档、只写一次、终档不可变；drift 只记录不覆盖。

    final = 「该日预测场次全部已有比分（n_score==n 且 n>0）」——不按 date<today 提前冻结：
    补录比分回来晚，提前冻会把欠采样的日（12-21 归档时 n=21/n_score=0，指标全 null）永久钉死。
    """
    DAILY.mkdir(parents=True, exist_ok=True)
    idx, drift = [], []
    for d in sorted(set(list(by_day.keys()) + list(existing))):
        f = DAILY / f"{d}.json"
        old = json.loads(f.read_text(encoding="utf-8")) if f.exists() else None
        row = by_day.get(d)
        final = bool(row and row.get("n_score") == row.get("n") and row.get("n"))
        skip_recompute = old and old.get("final") and not rebuild and not (recheck and row)
        if skip_recompute:
            idx.append({"date": d, "file": f.name, "recheck": "skipped", "final": True,
                        "n": old.get("n"), "verdict": (old.get("verdict") or {}).get("state")})
            continue
        if row is None:
            continue
        doc = dict(row)
        doc.pop("raw", None)
        doc["final"] = final
        doc["rule"] = RULE
        if old and old.get("final") and not rebuild:
            same = old.get("mae") == doc.get("mae") and old.get("n") == doc.get("n")
            if not same:
                drift.append({"date": d, "archived_n": old.get("n"), "recomputed_n": doc.get("n"),
                              "archived_mae": old.get("mae"), "recomputed_mae": doc.get("mae")})
            idx.append({"date": d, "file": f.name, "recheck": "same" if same else "drift",
                        "final": True, "n": old.get("n"),
                        "verdict": (old.get("verdict") or {}).get("state")})
        else:
            f.write_text(json.dumps(doc, ensure_ascii=False, sort_keys=True, indent=1), encoding="utf-8")
            idx.append({"date": d, "file": f.name, "recheck": "updated" if old else "written",
                        "final": final, "n": doc.get("n"),
                        "verdict": (doc.get("verdict") or {}).get("state")})
    return idx, drift


def _totals(by_day):
    n = sum((v or {}).get("n") or 0 for v in by_day.values())
    n_score = sum((v or {}).get("n_score") or 0 for v in by_day.values())
    return {"n": n, "n_score": n_score}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--today", default=None, help="锚定「今天」以判 final（缺省=系统日）")
    ap.add_argument("--rebuild-daily", dest="rebuild_daily", action="store_true")
    ap.add_argument("--recheck-daily", dest="recheck_daily", action="store_true")
    a = ap.parse_args(argv)

    import datetime as _dt
    today = a.today or _dt.date.today().isoformat()
    dates = sorted(p.stem for p in LIVE.glob("*.json")) if LIVE.exists() else []
    lams = load_model_lambdas()
    scores = load_scores("2026-01-01", today)
    by_day = {}
    for d in dates:
        m = day_metrics(d, lams, scores)
        if m and m["n"] > 0:
            by_day[d] = m

    existing = [p.stem for p in DAILY.glob("*.json")] if DAILY.exists() else []
    idx, drift = archive_daily(by_day, today, rebuild=a.rebuild_daily,
                               recheck=a.recheck_daily, existing=existing)

    # 汇总只用「已归档日档」（终档优先），保证口径单点
    merged = {}
    for it in idx:
        fp = DAILY / it["file"]
        if fp.exists():
            doc = json.loads(fp.read_text(encoding="utf-8"))
            merged[it["date"]] = doc
    mae_h = _mae([(d["mae"]["proxy_h"], d["mae"]["model_h"]) for d in merged.values()
                  if d.get("mae", {}).get("proxy_h") is not None and d["mae"].get("model_h") is not None])
    body = {
        "generated_at": _dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "today": today,
        "source": {"livedetail_days": len(dates), "model_days": len(by_day)},
        "totals": _totals(merged),
        "days": idx,
        "daily_drift": drift,
        "rule": RULE,
        "note": "xG 代理为 livedetail 派生（xg_h3/xg_a3 近 3 场）；对照模型 λ = predictions.engine.lambda；"
                "MAE 对实际进球；delta = 代理 − 模型，负值=代理更贴。只读，不接入生产。",
    }
    OUT.mkdir(parents=True, exist_ok=True)
    (OUT / "report.json").write_text(json.dumps(body, ensure_ascii=False, sort_keys=True, indent=1),
                                     encoding="utf-8")
    print("XG_PROXY " + json.dumps(
        {"days": len(idx), "totals": body["totals"], "drift": len(drift),
         "verdicts": {d: (v or {}).get("verdict", {}).get("state") for d, v in merged.items()}},
        ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
