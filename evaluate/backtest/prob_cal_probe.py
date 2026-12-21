#!/usr/bin/env python3
"""只读诊断：概率温度标定样本外检验（评估旁路，不进生产链）。

口径与生产一致：样本由 `calibrate_thresholds.collect()` 重算（直接调
`compute.predict.channels.predict_fact`，取星级表作用的那一个 prob），
本模块只做拟合与报告，**不写 config / 不写 football.db / 不出单**。

用法：
    python3 -m evaluate.backtest.prob_cal_probe \
        --channels bd,jz,tg,hg --train 2026-08-01:2026-11-15 --test 2026-11-16:2026-12-21

`--source archive` 改读 `evaluate/offline/prob_hist/<date>.json`（当期 prob 快照，
recompute 算不出的旧日期/新频道唯一来源）；结算仍是 `ledger.settle` 单一来源。

结论口径：温度缩放 T 是**单调变换**，星级排序完全不变，只改 prob 数值
（→ 影响 edge/EV 口径的绝对值）；T>1 表示模型过自信。拟合不出 T（train
样本 <100）就如实打印 skip，不外推。
"""
from __future__ import annotations

import argparse
import json
import math
import sqlite3
import sys

from evaluate.backtest.calibrate_thresholds import collect
from evaluate.offline.offline import _ece

MIN_TRAIN = 100
MIN_TEST = 50


def _logit(p: float) -> float:
    p = min(max(p, 1e-6), 1 - 1e-6)
    return math.log(p / (1 - p))


def _sig(x: float) -> float:
    return 1 / (1 + math.exp(-x))


def _ll(ps) -> float:
    """平均 logloss；空样本抛 ValueError（调用方保证非空）。"""
    tot = 0.0
    for p, y in ps:
        q = min(max(p, 1e-9), 1 - 1e-9)
        tot -= y * math.log(q) + (1 - y) * math.log(1 - q)
    return tot / len(ps)


def _gap(ps) -> float:
    return sum(p for p, _ in ps) / len(ps) - sum(y for _, y in ps) / len(ps)


def fit_temperature(train, lo: float = 0.40, hi: float = 2.00, step: float = 0.01):
    """网格搜 T 最小化训练窗 logloss；返回 (T*, logloss)。"""
    best, best_ll = 1.0, None
    n = int(round((hi - lo) / step))
    for i in range(n + 1):
        T = round(lo + i * step, 4)
        v = _ll([(_sig(_logit(p) / T), y) for p, y in train])
        if best_ll is None or v < best_ll:
            best, best_ll = T, v
    return best, best_ll


def _apply(ps, T: float):
    return [(min(max(_sig(_logit(p) / T), 1e-9), 1 - 1e-9), y) for p, y in ps]


def archive_pairs(channel: str, since: str, until: str):
    """从 evaluate/offline/prob_hist/ 逐日概率快照取 (prob, hit) 样本。

    predictions.json 是滚动窗、recompute 也只有近月能算（bd 旧日期无赔率），
    所以「当期 prob 留痕」是长期拟合标的唯一来源；结算仍走 ledger.settle 单一来源。
    """
    from evaluate.ledger.ledger import settle, parse_score
    from evaluate.offline.offline import DB, PROBH
    con = sqlite3.connect(str(DB))
    scores = {str(f): sc for f, sc in con.execute(
        "select fid, score from facts where date>=? and date<=?", (since, until))}
    con.close()
    snaps = []                                  # (date, rows)：日档 + 月度派生档
    for f in sorted(PROBH.glob("*.json")):
        dd = json.loads(f.read_text(encoding="utf-8"))
        snaps.append((str(dd.get("date") or f.stem)[:10], dd.get("rows") or []))
    md = PROBH / "monthly"
    if md.exists():
        for mf in sorted(md.glob("*.json")):
            mm = json.loads(mf.read_text(encoding="utf-8")).get("days") or {}
            snaps.extend((str(k)[:10], v or []) for k, v in sorted(mm.items()))
    out = []
    for day, rows in sorted(snaps):
        if not (since <= day <= until):
            continue
        for r in rows:
            if r.get("ch") != channel or r.get("p") is None:
                continue
            sc = parse_score(scores.get(str(r.get("fid")), "") or "")
            if not sc:
                continue
            res = settle(channel, {"pick": r.get("pick"), "handicap": r.get("hcp"),
                                   "pick_cn": r.get("cn")}, sc[0], sc[1])
            if res in ("hit", "miss"):
                out.append((float(r["p"]), 1.0 if res == "hit" else 0.0))
    return out


def probe(channel: str, train_win, test_win, source: str = "recompute") -> dict:
    """单频道：两窗样本 → 拟合 T → 样本外 ECE/gap/logloss 对比。"""
    fn = archive_pairs if source == "archive" else collect
    tr = fn(channel, *train_win)
    te = fn(channel, *test_win)
    res = {"channel": channel, "source": source, "n_train": len(tr), "n_test": len(te),
           "ece_train": _ece(tr), "ece_test": _ece(te),
           "gap_train": round(_gap(tr), 4) if tr else None,
           "gap_test": round(_gap(te), 4) if te else None}
    if len(tr) < MIN_TRAIN or len(te) < MIN_TEST:
        # 样本不足就如实 skip：不拟合、不外推（bd 08-11 月零样本即走这条）
        _short = ",".join(f"{k} {len(v)}<{m}"
                          for k, v, m in (("train", tr, MIN_TRAIN), ("test", te, MIN_TEST))
                          if len(v) < m)
        res.update({"skip": True, "skip_reason": f"{_short} (不足不拟合、不外推 T)"})
        return res
    T, ll_tr = fit_temperature(tr)
    cal = _apply(te, T)
    res.update({"skip": False, "T": T, "ll_train": round(_ll(tr), 4),
                "ll_train_cal": round(ll_tr, 4),
                "ece_test_cal": _ece(cal),
                "gap_test_cal": round(_gap(cal), 4),
                "ll_test": round(_ll(te), 4), "ll_test_cal": round(_ll(cal), 4)})
    return res


def _win(s: str):
    a, _, b = s.partition(":")
    return (a, b)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--channels", default="bd,jz,tg,hk,hg")
    ap.add_argument("--train", default="2026-08-01:2026-11-15")
    ap.add_argument("--test", default="2026-11-16:2026-12-21")
    ap.add_argument("--source", choices=("recompute", "archive"), default="recompute",
                    help="recompute=collect() 重算（口径同生产，只有近月）；archive=prob_hist 当期快照")
    ap.add_argument("--windows", choices=("fixed", "auto"), default="fixed",
                    help="fixed=用 --train/--test；auto=按归档日对半切（门槛与 offline.cal_readiness 同口径）")
    a = ap.parse_args(argv)
    tr_win, te_win = _win(a.train), _win(a.test)
    if a.windows == "auto":
        from evaluate.offline.offline import _cal_readiness
        rd = _cal_readiness()
        if len(rd["train"]) == 2 and len(rd["test"]) == 2:
            tr_win, te_win = tuple(rd["train"]), tuple(rd["test"])
        print(f"auto windows: train {tr_win[0]}..{tr_win[1]} / test {te_win[0]}..{te_win[1]}"
              f" (archive days={rd['days']}, split={rd['split']})")
    for ch in [c.strip() for c in a.channels.split(",") if c.strip()]:
        r = probe(ch, tr_win, te_win, a.source)
        if r["skip"]:
            print(f"{ch} skip {r['skip_reason']} (ece_test={r['ece_test']} gap_test={r['gap_test']})")
        else:
            print(f"{ch} T*={r['T']:.2f} train n={r['n_train']} | test n={r['n_test']} "
                  f"gap {r['gap_test']:+.4f}->{r['gap_test_cal']:+.4f} "
                  f"ece {r['ece_test']}->{r['ece_test_cal']} "
                  f"ll {r['ll_test']}->{r['ll_test_cal']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
