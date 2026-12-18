"""evaluate/shadow/lgbm_backtest.py — LGBM v11 在新仓事实层上的只读回测（评估旁路）。

用途：迁移后确认「模型能跑、概率有区分度」并给出与旧仓口径的对照数据。
只读 ingest/football.db，只写一份 JSON 报告；`auto_apply: false`，不参与出单。

口径说明（必须随报告一起看）：
  - 新仓历史上只有 `markets.1x2`，`markets.hk` 仅最近在售日沉淀 → 特征填充约 16/39，
    旧仓 v11 训练时用的是 pinnacle open/close + 排名/积分/近3场/xG（新仓历史无此源，按约定置 0.0）。
  - 因此这里的命中率/LogLoss **不能**与旧仓 test_acc 0.4995 直接对比，只作「同输入下
    新仓推理链路是否自洽」的基线（同批对照：market 隐含 argmax 与 calc_model_probs argmax）。
"""
from __future__ import annotations

import argparse
import json
import math
import sqlite3
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from compute.predict import lgbm as L  # noqa: E402

DB = ROOT / "ingest" / "football.db"
OUT = Path(__file__).with_name("lgbm_backtest.json")


def _facts(db_path):
    con = sqlite3.connect(str(db_path))
    rows = con.execute(
        "select fid, date, league, home, away, score, markets_json, form_json "
        "from facts where score is not null and score != '' order by date, fid").fetchall()
    con.close()
    out = []
    for fid, date, league, home, away, score, mj, fj in rows:
        s = (score or "").replace(" ", "")
        if "-" not in s:
            continue
        a, _, b = s.partition("-")
        try:
            hs, as_ = int(a), int(b)
        except ValueError:
            continue
        try:
            mk = json.loads(mj) if mj else {}
        except Exception:
            mk = {}
        try:
            fm = json.loads(fj) if fj else {}
        except Exception:
            fm = {}
        out.append({"fid": str(fid), "date": date, "league": league or "",
                    "home": home, "away": away, "markets": mk, "form": fm,
                    "y": 0 if hs > as_ else (1 if hs == as_ else 2)})
    return out


def _ll(probs, y):
    p = max(1e-15, min(1.0, probs[y]))
    return -math.log(p)


def _brier(probs, y):
    return sum((probs[i] - (1.0 if i == y else 0.0)) ** 2 for i in range(3))


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--db", default=str(DB))
    ap.add_argument("--out", default=str(OUT))
    ap.add_argument("--since", default=None)
    ap.add_argument("--until", default=None)
    a = ap.parse_args(argv)

    facts = _facts(a.db)
    if a.since:
        facts = [f for f in facts if f["date"] >= a.since]
    if a.until:
        facts = [f for f in facts if f["date"] <= a.until]

    priors = L.league_priors_from_db(a.db)
    model = L.load_model()

    agg = {"lgbm": {"n": 0, "hit": 0, "ll": 0.0, "brier": 0.0},
           "market": {"n": 0, "hit": 0, "ll": 0.0, "brier": 0.0},
           "model_base": {"n": 0, "hit": 0, "ll": 0.0, "brier": 0.0}}
    filled_hist = {}
    by_src = {}
    n_skip = 0

    for f in facts:
        feats, meta = L.features_from_fact(f, priors)
        if feats is None:
            n_skip += 1
            continue
        pr = L.predict_proba(model, feats)
        if pr is None:
            n_skip += 1
            continue
        y = f["y"]
        mk = f["markets"]
        imp = L._implied_from_odds(*(
            (mk.get("hk") or {}).get("odds") or (mk.get("1x2") or {}).get("odds") or [0, 0, 0]))
        win_draw_loss = L.calc_model_probs(*(
            (mk.get("hk") or {}).get("odds") or (mk.get("1x2") or {}).get("odds") or [0, 0, 0]),
            priors, L.LEAGUE_PRIOR_LAMBDA, f["league"])[:3]

        for key, probs in (("lgbm", pr), ("market", list(imp[:3])),
                           ("model_base", list(win_draw_loss))):
            if not probs or any(p is None or p != p for p in probs):
                continue
            g = agg[key]
            g["n"] += 1
            g["hit"] += 1 if max(range(3), key=lambda i: probs[i]) == y else 0
            g["ll"] += _ll(probs, y)
            g["brier"] += _brier(probs, y)

        filled_hist[meta["filled"]] = filled_hist.get(meta["filled"], 0) + 1
        by_src[meta["odds_src"]] = by_src.get(meta["odds_src"], 0) + 1

    rep = {
        "engine": {"model": "lgbm_v11", "n_features": 39,
                   "model_version": (model or {}).get("version")},
        "sample": {"since": a.since, "until": a.until,
                   "n_facts": len(facts), "n_used": agg["lgbm"]["n"], "n_skip": n_skip,
                   "odds_src": by_src,
                   "feature_filled_hist": {str(k): v for k, v in sorted(filled_hist.items())}},
        "metrics": {k: {"n": g["n"],
                        "acc": (g["hit"] / g["n"]) if g["n"] else None,
                        "logloss": (g["ll"] / g["n"]) if g["n"] else None,
                        "brier": (g["brier"] / g["n"]) if g["n"] else None}
                    for k, g in agg.items()},
        "caveat": "新仓历史仅有 1x2 盘、缺 pinnacle 开收盘/排名/积分/近3场/xG（按约定置 0.0）"
                  "→ 不能与旧仓 v11 test_acc 0.4995 直接对比；本报告用于同批自洽性对照。",
        "auto_apply": False,
        "note": "只读旁路：不参与出单、不改 config/rules/λ。",
    }
    Path(a.out).write_text(json.dumps(rep, ensure_ascii=False, indent=1, sort_keys=True) + "\n")
    print(json.dumps({"n_used": rep["sample"]["n_used"], "n_skip": n_skip,
                      "acc_lgbm": rep["metrics"]["lgbm"]["acc"],
                      "acc_market": rep["metrics"]["market"]["acc"]}, ensure_ascii=False))


if __name__ == "__main__":
    main()
