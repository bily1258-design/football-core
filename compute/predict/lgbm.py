"""compute/predict/lgbm.py — LGBM v11 推理（自旧仓 scripts/ai_analysis.py 迁移）。

口径（与训练端一致，禁止本地改写）：
  - 模型资产 models/lgbm_v11.json = 旧仓 data/cache/lgbm_model.json 的只读副本
    (version 11 / 39 特征 / 120 树 × 3 类 / 深度 5 / lr 0.05 / test_acc 0.4995)
  - 特征 39 维，顺序见 FEATURE_NAMES（= 训练端 train_lgbm.py 同序）
  - final_w/d/l 由 calc_model_probs 生成（train/serve 同源），不是本仓 λ 模型输出
  - 缺数据的特征一律 0.0（训练端 missing 编码），不猜、不插补

只读旁路：本模块不改任何频道输出，产物写 dist/lgbm.json（--out）。
用法:
  python3 -m compute.predict.lgbm --snapshot ingest/snapshots/matches_20261219.json \
      --out dist/lgbm.json
"""
from __future__ import annotations

import argparse
import json
import sqlite3
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from compute.settings import ROOT

MODEL_PATH = ROOT / "models" / "lgbm_v11.json"
DB_PATH = ROOT / "ingest" / "football.db"

# ── 旧仓常量（ai_analysis.py L286-290 / L592），数值不可改 ──────────────
SMOOTH_ALPHA_BASE = 0.02
SMOOTH_ALPHA_SKEW = 0.35
HOME_ADJ = 0.01
LEAGUE_PRIOR_MIN_MATCHES = 10
LEAGUE_PRIOR_LAMBDA = 0.15
GLOBAL_PRIOR = (0.45, 0.24, 0.31)

FEATURE_NAMES = [
    "poisson_w", "poisson_d", "poisson_l",              # 0-2
    "final_w", "final_d", "final_l",                    # 3-5
    "implied_w", "implied_d", "implied_l",              # 6-8
    "pin_open_w", "pin_open_d", "pin_open_l",           # 9-11
    "pin_close_w", "pin_close_d", "pin_close_l",        # 12-14
    "pin_diff_w", "pin_diff_d", "pin_diff_l",           # 15-17
    "pin_margin",                                       # 18
    "poisson_market_margin", "poisson_market_draw_diff",  # 19-20
    "odds_level", "draw_premium",                       # 21-22
    "home_rank", "away_rank", "home_pts", "away_pts",   # 23-26
    "home_form_pts", "away_form_pts",                   # 27-28
    "home_form_gd", "away_form_gd",                     # 29-30
    "home_goals_3", "away_goals_3",                     # 31-32
    "home_conceded_3", "away_conceded_3",               # 33-34
    "xg_home_3", "xg_away_3", "xg_home_10", "xg_away_10",  # 35-38
]
assert len(FEATURE_NAMES) == 39, f"FEATURE_NAMES 长度 {len(FEATURE_NAMES)} ≠ 39"


# ── 概率工具（旧仓同名函数逐行搬运） ────────────────────────────────
def implied_from_odds(odds_w, odds_d, odds_l):
    """赔率 → 去水隐含概率；无效赔率返回 (None, None, None, 0.0)。"""
    if odds_w <= 0 or odds_d <= 0 or odds_l <= 0:
        return None, None, None, 0.0
    iw, id_, il = 1.0 / odds_w, 1.0 / odds_d, 1.0 / odds_l
    total = iw + id_ + il
    margin = total - 1.0
    return iw / total, id_ / total, il / total, margin


def _implied_from_odds(ow, od, ol):
    """赔率 → 去水隐含概率（特征端用，无效返回四个 0）。"""
    if ow <= 0 or od <= 0 or ol <= 0:
        return (0,) * 4
    inv = (1.0 / ow, 1.0 / od, 1.0 / ol)
    t = sum(inv)
    return (inv[0] / t, inv[1] / t, inv[2] / t, t - 1.0)


def calc_model_probs(ow, od, ol, league_priors=None, lambda_=LEAGUE_PRIOR_LAMBDA, league=""):
    """模型概率：隐含 → 方差自适应平滑+主场修正 → 联赛基准混合。
    训练端与推理端共用，保证 LGBM final_* 特征同源。返回 (w, d, l, baseline)。
    """
    if ow <= 0 or od <= 0 or ol <= 0:
        return 1 / 3, 1 / 3, 1 / 3, None
    imp_w, imp_d, imp_l, _ = implied_from_odds(ow, od, ol)
    if imp_w is None:
        return 1 / 3, 1 / 3, 1 / 3, None
    skew = max(imp_w, imp_d, imp_l) - 1 / 3
    alpha = min(SMOOTH_ALPHA_BASE + skew * SMOOTH_ALPHA_SKEW, 0.40)
    sw = imp_w * (1 - alpha) + alpha / 3 + HOME_ADJ
    sd = imp_d * (1 - alpha) + alpha / 3 - HOME_ADJ * 0.3
    sl = imp_l * (1 - alpha) + alpha / 3 - HOME_ADJ * 0.3
    st = sw + sd + sl
    model_w, model_d, model_l = sw / st, sd / st, sl / st
    league_baseline = None
    if lambda_ > 0 and league:
        priors = league_priors or {}
        prior = priors.get(league, GLOBAL_PRIOR)
        pw, pd_, pl = prior
        fw = model_w * (1 - lambda_) + pw * lambda_
        fd = model_d * (1 - lambda_) + pd_ * lambda_
        fl = model_l * (1 - lambda_) + pl * lambda_
        ft = fw + fd + fl
        model_w, model_d, model_l = (fw / ft, fd / ft, fl / ft) if ft else (1 / 3, 1 / 3, 1 / 3)
        league_baseline = prior
    return model_w, model_d, model_l, league_baseline


# ── 特征构造（旧仓 extract_lgbm_features 逐行搬运） ─────────────────
def extract_features(ow, od, ol, model_w, model_d, model_l, margin,
                     open_w=None, open_d=None, open_l=None,
                     poisson_w=None, poisson_d=None, poisson_l=None,
                     implied_w=None, implied_d=None, implied_l=None,
                     home_rank=None, away_rank=None,
                     home_pts=None, away_pts=None,
                     home_form_pts=None, away_form_pts=None,
                     home_form_gd=None, away_form_gd=None,
                     home_goals_3=None, away_goals_3=None,
                     home_conceded_3=None, away_conceded_3=None,
                     xg_home_3=None, xg_away_3=None,
                     xg_home_10=None, xg_away_10=None):
    h_g3 = float(home_goals_3) if home_goals_3 else 0.0
    a_g3 = float(away_goals_3) if away_goals_3 else 0.0
    h_c3 = float(home_conceded_3) if home_conceded_3 else 0.0
    a_c3 = float(away_conceded_3) if away_conceded_3 else 0.0
    xg_h3 = float(xg_home_3) if xg_home_3 else 0.0
    xg_a3 = float(xg_away_3) if xg_away_3 else 0.0
    xg_h10 = float(xg_home_10) if xg_home_10 else 0.0
    xg_a10 = float(xg_away_10) if xg_away_10 else 0.0
    cw, cd, cl, _ = _implied_from_odds(ow, od, ol)

    if open_w and open_w > 1 and open_d and open_d > 1 and open_l and open_l > 1:
        pw, pd_, pl, pin_margin = _implied_from_odds(open_w, open_d, open_l)
    else:
        pw = pd_ = pl = pin_margin = 0.0

    diff_w = cw - pw if pw > 0 else 0.0
    diff_d = cd - pd_ if pd_ > 0 else 0.0
    diff_l = cl - pl if pl > 0 else 0.0

    p_w = float(poisson_w) if poisson_w and float(poisson_w) > 0 else 0.0
    p_d = float(poisson_d) if poisson_d and float(poisson_d) > 0 else 0.0
    p_l = float(poisson_l) if poisson_l and float(poisson_l) > 0 else 0.0

    iw = float(implied_w) if implied_w and float(implied_w) > 0 else cw
    id_ = float(implied_d) if implied_d and float(implied_d) > 0 else cd
    il = float(implied_l) if implied_l and float(implied_l) > 0 else cl

    poisson_market_margin = (
        abs(p_w - iw) + abs(p_d - id_) + abs(p_l - il) if p_w > 0 else 0.0)
    poisson_market_draw_diff = p_d - id_ if p_d > 0 else 0.0

    odds_level = 1.0 / max(ow, 1.01)
    draw_premium = (((od - (ow + ol) / 2) / max((ow + ol) / 2, 0.01))
                    if ow > 1.01 and ol > 1.01 else 0.0)

    hr = float(home_rank) if home_rank and float(home_rank) > 0 else 0.0
    ar = float(away_rank) if away_rank and float(away_rank) > 0 else 0.0
    hp = float(home_pts) if home_pts and float(home_pts) > 0 else 0.0
    ap = float(away_pts) if away_pts and float(away_pts) > 0 else 0.0

    hfp = float(home_form_pts) if home_form_pts else 0.0
    afp = float(away_form_pts) if away_form_pts else 0.0
    hfg = float(home_form_gd) if home_form_gd else 0.0
    afg = float(away_form_gd) if away_form_gd else 0.0

    return [
        p_w, p_d, p_l,
        model_w, model_d, model_l,
        iw, id_, il,
        pw, pd_, pl,
        cw, cd, cl,
        diff_w, diff_d, diff_l,
        pin_margin,
        poisson_market_margin, poisson_market_draw_diff,
        odds_level, draw_premium,
        hr, ar, hp, ap,
        hfp, afp, hfg, afg,
        h_g3, a_g3, h_c3, a_c3,
        xg_h3, xg_a3, xg_h10, xg_a10,
    ]


# ── 模型与推理（旧仓 predict_lgbm / _predict_tree_iter 逐行搬运） ────
_MODEL_CACHE = {}


def load_model(path=None):
    p = str(path or MODEL_PATH)
    if p in _MODEL_CACHE:
        return _MODEL_CACHE[p]
    fp = Path(p)
    if not fp.exists():
        return None
    m = json.loads(fp.read_text())
    _MODEL_CACHE[p] = m
    return m


def _predict_tree_iter(x, node):
    while isinstance(node, dict) and "feature" in node:
        feat = node["feature"]
        if feat < len(x) and x[feat] <= node["threshold"]:
            node = node.get("left", 0.0)
        else:
            node = node.get("right", 0.0)
    if not isinstance(node, dict):
        return float(node)
    return float(node.get("value", 0.0))


def predict_proba(model, features):
    """纯 Python 推理，返回 [主胜, 平, 客胜]；模型缺失返回 None。"""
    if not model:
        return None
    trees = model.get("trees", [])
    if not trees:
        return None
    init_pred = model.get("init_pred", [1 / 3] * 3)
    lr = model.get("learning_rate", 0.1)
    x = [0.0 if (v is None or v != v or v in (float("inf"), float("-inf"))) else float(v)
         for v in features]
    raw = [float(init_pred[0]), float(init_pred[1]), float(init_pred[2])]
    for cls in range(3):
        if cls >= len(trees):
            continue
        for tree in trees[cls]:
            raw[cls] += lr * _predict_tree_iter(x, tree)
    top = max(raw)
    e = [pow(2.718281828459045, r - top) for r in raw]
    s = sum(e)
    return [v / s for v in e]


# ── 新仓事实行 → 39 维（数据源映射，缺项 0.0） ──────────────────────
def league_priors_from_db(db_path=None, min_matches=LEAGUE_PRIOR_MIN_MATCHES):
    """联赛基准率先验：由 facts 表完场赛果统计（主/平/客），样本 <min_matches 不入表。"""
    p = Path(db_path or DB_PATH)
    if not p.exists():
        return {}
    con = sqlite3.connect(str(p))
    rows = con.execute(
        "select league, score from facts where score != '' and score is not null").fetchall()
    con.close()
    tally = {}
    for league, score in rows:
        s = (score or "").replace(" ", "")
        if "-" not in s:
            continue
        a, _, b = s.partition("-")
        try:
            hs, as_ = int(a), int(b)
        except ValueError:
            continue
        t = tally.setdefault(league, [0, 0, 0])
        t[0 if hs > as_ else (1 if hs == as_ else 2)] += 1
    out = {}
    for league, (w, d, l) in tally.items():
        n = w + d + l
        if n >= min_matches:
            out[league] = (w / n, d / n, l / n)
    return out


def _pair(v):
    """赔率三元组取值：长度 3 且全为正才算有效。"""
    if not v or len(v) < 3:
        return None
    try:
        o = [float(v[0]), float(v[1]), float(v[2])]
    except (TypeError, ValueError):
        return None
    return o if all(x > 0 for x in o) else None


def features_from_fact(fact, league_priors=None, poisson=None):
    """新仓事实行 → (features, meta)；缺 1x2 赔率则 (None, meta)。

    数据源映射（新仓 markets 只有 1x2 均值盘 与 hk 主客和）：
      close/open : hk 盘口(odds+open) 优先 → 1x2(odds+open)，与旧仓"HKJC 优先"同序
      final_*    : calc_model_probs(同源)
      implied_*  : 收盘隐含（旧仓 implied_prob_* 即同一赔率来源）
      poisson_*  : 由调用方传入本仓泊松概率，缺则 0.0
      form_gd    : facts.form.home_gd/away_gd
      rank/pts/goals_3/conceded_3/xg_* : 新仓无此源 → 0.0（如实置零，不猜）
    """
    mk = (fact.get("markets") or {})
    hk = mk.get("hk") or {}
    x2 = mk.get("1x2") or {}
    close = _pair(hk.get("odds")) or _pair(x2.get("odds"))
    meta = {"fid": fact.get("fid"), "odds_src": None, "filled": 0}
    if not close:
        return None, meta
    if _pair(hk.get("odds")):
        src, openp = "hk", _pair(hk.get("open"))
    else:
        src, openp = "1x2", _pair(x2.get("open"))
    meta["odds_src"] = src
    ow, od, ol = close
    open_w, open_d, open_l = openp if openp else (None, None, None)

    league = fact.get("league") or ""
    model_w, model_d, model_l, baseline = calc_model_probs(
        ow, od, ol, league_priors, LEAGUE_PRIOR_LAMBDA, league)
    meta["league_baseline"] = list(baseline) if baseline else None

    form = fact.get("form") or {}
    _imp = _implied_from_odds(ow, od, ol)
    feats = extract_features(
        ow, od, ol, model_w, model_d, model_l, _imp[3],
        open_w=open_w, open_d=open_d, open_l=open_l,
        poisson_w=(poisson or {}).get("w"), poisson_d=(poisson or {}).get("d"),
        poisson_l=(poisson or {}).get("l"),
        home_form_gd=form.get("home_gd"), away_form_gd=form.get("away_gd"),
    )
    meta["filled"] = sum(1 for v in feats if v != 0.0)
    return feats, meta


def predict_facts(facts, league_priors=None, model_path=None, poisson_by_fid=None):
    model = load_model(model_path)
    out = []
    for f in facts:
        fid = str(f.get("fid") or "")
        poisson = (poisson_by_fid or {}).get(fid)
        feats, meta = features_from_fact(f, league_priors, poisson)
        rec = {"fid": fid, "date": f.get("date"), "league": f.get("league"),
               "home": f.get("home"), "away": f.get("away"),
               "odds_src": meta["odds_src"], "n_filled": meta["filled"]}
        if feats is None:
            rec["status"] = "no_odds"
            rec["probs"] = None
            rec["dir"] = None
        else:
            pr = predict_proba(model, feats) if model else None
            if pr is None:
                rec["status"] = "no_model"
                rec["probs"] = None
                rec["dir"] = None
            else:
                rec["status"] = "ok"
                rec["probs"] = [round(v, 6) for v in pr]
                rec["dir"] = ["home", "draw", "away"][pr.index(max(pr))]
        out.append(rec)
    return out


def facts_from_db(db_path, since, until):
    """从 ingest/football.db::facts 读窗口内事实（与快照 facts 同形：DB 列 ↔ 顶层键一一对应）。

    为什么要这条路：快照只留最近若干天（matches_YYYYMMDD.json），而展示窗口 30 天；
    DB facts 有整月赔率 → LGBM 旁路才能对齐看板窗口内的每一场，不是只算两三天。
    确定性：只按 (date, fid) 排序，不写 now()。
    """
    con = sqlite3.connect(str(db_path))
    try:
        rows = con.execute(
            "select fid,date,match_time,league,home,away,score,markets_json,form_json,"
            "flags_json,ids_json,asian_source,src,snapshot_date from facts "
            "where date>=? and date<=? order by date, fid", (since, until)).fetchall()
    finally:
        con.close()
    out, stamps = [], []
    for r in rows:
        f = {"fid": r[0], "date": r[1], "match_time": r[2], "league": r[3],
             "home": r[4], "away": r[5], "score": r[6]}
        for k, i in (("markets", 7), ("form", 8), ("flags", 9), ("ids", 10)):
            v = r[i]
            try:
                f[k] = json.loads(v) if v else None
            except Exception:
                f[k] = None
        f["asian_source"] = r[11]
        f["src"] = r[12]
        out.append(f)
        if r[13]:
            stamps.append(str(r[13]))
    return out, stamps


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--snapshot", nargs="+", default=None)
    ap.add_argument("--since", default=None, help="不给 --snapshot 时：DB 窗口起点")
    ap.add_argument("--until", default=None, help="不给 --snapshot 时：DB 窗口终点")
    ap.add_argument("--db", default=str(DB_PATH))
    ap.add_argument("--model", default=str(MODEL_PATH))
    # 产物落 dist/lgbm.json（compute 中间产物位置；对外产物目录只允许 publish 写，
    # publish_guard 硬规则：单一 publish 出口）
    ap.add_argument("--out", default=str(ROOT / "dist" / "lgbm.json"))
    a = ap.parse_args(argv)

    facts = []
    created = []
    src_mode = "snapshot"
    if a.snapshot:
        for s in a.snapshot:
            d = json.loads(Path(s).read_text())
            facts.extend(d.get("facts") or d.get("rows") or [])
            if d.get("created_at"):
                created.append(str(d["created_at"]))
    elif a.since and a.until:
        src_mode = "db"
        facts, stamps = facts_from_db(a.db, a.since, a.until)
        created.extend(stamps)
    else:
        raise SystemExit("lgbm: 需要 --snapshot，或 --since/--until 走 DB 窗口")
    priors = league_priors_from_db(a.db)
    model = load_model(a.model)
    recs = predict_facts(facts, priors, a.model)
    recs.sort(key=lambda r: (r.get("date") or "", r.get("fid") or ""))
    ok = [r for r in recs if r["status"] == "ok"]
    out = {
        # 确定性硬规则: 不写 now(), 取输入快照的 created_at (同输入重跑逐字节一致)
        "generated_at": max(created) if created else None,
        "engine": {"model": str(Path(a.model).name),
                   "model_version": (model or {}).get("version"),
                   "n_features": (model or {}).get("n_features"),
                   "rule_version": "lgbm_v11",
                   "in_channels": False,
                   "note": "只读旁路: 结果不进频道输出/不进 v2.json"},
        "n_facts": len(facts), "n_ok": len(ok),
        "source": src_mode,
        "window": ({"since": a.since, "until": a.until} if src_mode == "db" else None),
        "n_no_odds": sum(1 for r in recs if r["status"] == "no_odds"),
        "n_no_model": sum(1 for r in recs if r["status"] == "no_model"),
        "coverage": {
            "odds_hk": sum(1 for r in recs if r["odds_src"] == "hk"),
            "odds_1x2": sum(1 for r in recs if r["odds_src"] == "1x2"),
            "mean_filled": (round(sum(r["n_filled"] for r in recs) / len(recs), 2)
                            if recs else 0.0),
        },
        "records": recs,
    }
    Path(a.out).parent.mkdir(parents=True, exist_ok=True)
    Path(a.out).write_text(json.dumps(out, ensure_ascii=False))
    print(json.dumps({k: out[k] for k in
                      ("n_facts", "n_ok", "n_no_odds", "n_no_model", "coverage")},
                     ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
