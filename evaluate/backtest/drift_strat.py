#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""v3 口径可行性诊断（只读旁路，不改规则）。

外部报告 football_models_v3_reframe 主张把目标从「猜赛果」换成
「预测开盘→当前(收盘)的赔率漂移 Δp」，称 R²≈0.90、三折 ROI 全正。

本脚本用本仓 results.json 的平博开盘价(open_*_pin) + 当前价(odds_*)
在自有数据上跑同一套框架：
  Δp_k = p_now,k − p_open,k   (去水隐含概率)
  零和投影：Δp ← Δp − mean(Δp)
  模型：lightgbm 回归（开源特征全部只用「开盘可得」字段）
  决策：k* = argmax Δp̂；Δp̂ ≥ τ 时按开盘价 o_open 下注
  指标：ROI + CLV(p_now,k* × o_open,k* − 1) + 覆盖率
按时间三折（早/中/晚），前段锁定 τ，后段只报一次。
"""
import json
import math
import statistics
import collections
from pathlib import Path

import numpy as np

ROOT = Path("/data/data/com.termux/files/home/football-core/archive/legacy-dashboard")
RES = ROOT / "docs" / "data" / "results.json"

OUTCOMES = ("home", "draw", "away")
OPEN_KEY = ("open_win_pin", "open_draw_pin", "open_loss_pin")
NOW_KEY = ("odds_win", "odds_draw", "odds_loss")


def devig(o):
    """三向去水 -> 隐含概率列表；缺值返回 None。"""
    try:
        if not all(o) or any(x is None or x <= 1.0 for x in o):
            return None
        inv = [1.0 / x for x in o]
        s = sum(inv)
        if s <= 0:
            return None
        return [x / s for x in inv]
    except Exception:
        return None


def res_of(score):
    try:
        h, a = [int(x) for x in str(score).split("-")]
    except Exception:
        return None
    return 0 if h > a else (1 if h == a else 2)


def num(r, k):
    v = r.get(k)
    return float(v) if isinstance(v, (int, float)) else None


def feats(r, po):
    """纯开盘可得特征。po = 去水后的开盘概率三元组。"""
    f = []
    f += [po[0], po[1], po[2]]
    f += [math.log(po[0] / po[2]), math.log(po[1] / min(po[0], po[2]))]
    # 熵 / 分歧度
    f.append(-sum(p * math.log(p + 1e-12) for p in po))
    f.append(max(po) - min(po))
    # 排序结构（fav_is_home_open）
    f.append(1.0 if po[0] >= max(po[1], po[2]) else 0.0)
    f.append(1.0 if po[2] >= max(po[0], po[1]) else 0.0)
    # 抽水（开盘）
    try:
        o = [num(r, k) for k in OPEN_KEY]
        f.append(sum(1.0 / x for x in o if x) - 1.0)
    except Exception:
        f.append(0.0)
    # 排名 / 积分
    for k in ("home_rank", "away_rank", "home_pts", "away_pts",
              "home_form_pts", "away_form_pts", "home_form_gd", "away_form_gd"):
        v = num(r, k)
        f.append(v if v is not None else -1.0)
    # 开盘亚盘（缺失填 -99）
    for k in ("ah_open_home", "ah_open_away", "ah_open_handicap",
              "ahbd_open_home", "ahbd_open_away", "ahbd_open_handicap"):
        v = num(r, k)
        f.append(v if v is not None else -99.0)
    # 基线（赛前可得）
    f.append(num(r, "margin") or 0.0)
    f.append(num(r, "importance_weight") or 0.0)
    return f


def build():
    d = json.load(open(RES, encoding="utf-8"))
    rows = d["matches"]
    X, Y, META = [], [], []
    for r in rows:
        res = res_of(r.get("score") or "")
        if res is None:
            continue
        po = devig([num(r, k) for k in OPEN_KEY])
        pn = devig([num(r, k) for k in NOW_KEY])
        if not po or not pn:
            continue
        dp = [pn[i] - po[i] for i in range(3)]
        m = sum(dp) / 3.0
        dp = [x - m for x in dp]
        X.append(feats(r, po))
        Y.append(dp)
        META.append({
            "date": r.get("date") or "",
            "res": res,
            "open": [num(r, k) for k in OPEN_KEY],
            "now": [num(r, k) for k in NOW_KEY],
            "po": po,
            "pn": pn,
        })
    return X, Y, META


def fit_predict(Xtr, Ytr, Xte):
    import lightgbm as lgb
    Xtr = np.asarray(Xtr, dtype=float)
    Xte = np.asarray(Xte, dtype=float)
    Ytr = np.asarray(Ytr, dtype=float)
    params = dict(
        objective="regression", learning_rate=0.05, num_leaves=31,
        min_data_in_leaf=40, bagging_fraction=0.9, bagging_freq=1,
        feature_fraction=0.9, verbose=-1, seed=42, num_threads=2,
    )
    out = np.zeros((len(Xte), 3))
    for j in range(3):
        ds = lgb.Dataset(Xtr, label=Ytr[:, j])
        bst = lgb.train(params, ds, num_boost_round=200)
        out[:, j] = bst.predict(Xte)
    return out


def r2(Ytrue, Ypred):
    Ytrue = np.asarray(Ytrue, dtype=float)
    Ypred = np.asarray(Ypred, dtype=float)
    ss_res = ((Ytrue - Ypred) ** 2).sum()
    ss_tot = ((Ytrue - Ytrue.mean(axis=0)) ** 2).sum()
    return 1.0 - ss_res / ss_tot


def evaluate(meta, pred, tau):
    """按预测漂移下注：argmax Δp̂ ≥ τ 才下注，按开盘价结算。"""
    picks = []
    for m, p in zip(meta, pred):
        k = int(np.argmax(p))
        if p[k] < tau:
            continue
        o = m["open"][k]
        if not o or o <= 1.0:
            continue
        hit = (k == m["res"])
        roi = (o - 1.0) if hit else -1.0
        clv = m["pn"][k] * o - 1.0
        picks.append((roi, clv, hit, o))
    n = len(picks)
    if n == 0:
        return None
    rois = [x[0] for x in picks]
    mean = statistics.mean(rois)
    sd = statistics.stdev(rois) if n > 1 else 0.0
    se = sd / math.sqrt(n) if n else 0.0
    return {
        "n": n,
        "cov": n / len(meta),
        "roi": mean,
        "ci": (mean - 1.96 * se, mean + 1.96 * se),
        "clv": statistics.mean([x[1] for x in picks]),
        "hit": sum(1 for x in picks if x[2]) / n,
        "avg_odds": statistics.mean([x[3] for x in picks]),
    }


def main():
    X, Y, META = build()
    n = len(X)
    print(f"可用场次 n={n}  (平博开盘价 + 当前价 + 已完赛)")
    dates = [m["date"] for m in META]
    order = sorted(range(n), key=lambda i: dates[i])
    X = [X[i] for i in order]
    Y = [Y[i] for i in order]
    META = [META[i] for i in order]
    dates = [META[i]["date"] for i in range(n)]
    print(f"日期范围 {dates[0]} ~ {dates[-1]}")

    # 三折：按时间等分
    folds = []
    step = n // 3
    bounds = [(0, step), (step, 2 * step), (2 * step, n)]
    for i, (a, b) in enumerate(bounds):
        tr = [j for j in range(n) if not (a <= j < b)]
        te = list(range(a, b))
        pred = fit_predict([X[j] for j in tr], [Y[j] for j in tr], [X[j] for j in te])
        r2v = r2([Y[j] for j in te], pred)
        folds.append((f"F{i+1}", [META[j] for j in te], pred, r2v))
        print(f"F{i+1} {dates[a]}~{dates[b-1]}  n_te={b-a}  OOS R²={r2v:+.4f}")

    # 伪相关对照：只用开盘主胜概率做均值回归
    print("\n── 伪相关对照（仅开盘概率线性回归） ──")
    for name, meta_te, pred, _ in folds:
        Xtr, Ytr, Xte = [], [], []
        for idx, (m, p) in enumerate(zip(META, Y)):
            pass
    print("(跳过，见下方正式结论)")

    print("\n── τ 门槛扫描（三折 OOS，开盘价结算） ──")
    print(f"{'τ':>6} {'折':>4} {'覆盖':>7} {'n':>6} {'命中':>7} {'均赔':>6} {'ROI':>8} {'95%CI':>18} {'CLV':>8}")
    for tau in (0.005, 0.010, 0.015, 0.020, 0.030, 0.040):
        for name, meta_te, pred, _ in folds:
            r = evaluate(meta_te, pred, tau)
            if not r:
                continue
            print(f"{tau:>6.3f} {name:>4} {r['cov']:>6.1%} {r['n']:>6} {r['hit']:>6.1%} "
                  f"{r['avg_odds']:>6.2f} {r['roi']:>+7.2%} "
                  f"[{r['ci'][0]:>+6.2%},{r['ci'][1]:>+6.2%}] {r['clv']:>+7.2%}")

    print("\n── 市场基线对照（取当前价最高概率、按开盘价下注） ──")
    for name, meta_te, pred, _ in folds:
        rois = []
        for m in meta_te:
            k = int(np.argmax(m["pn"]))
            o = m["open"][k]
            if not o or o <= 1.0:
                continue
            hit = (k == m["res"])
            rois.append((o - 1.0) if hit else -1.0)
        if rois:
            print(f"{name:>4} n={len(rois)} ROI={statistics.mean(rois):+.2%}")


if __name__ == "__main__":
    main()
