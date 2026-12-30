"""evaluate/backtest/league_strat.py — 联赛可预测性跨期稳定性诊断（只读旁路，参考性信息，不改规则）。

背景：
  外部「6 万场四模型回测」报告 §6 用 19 个欧美联赛证明「联赛可预测性的相对排序跨期稳定」
  （测试段按时间劈前后两半分别排名再算 Spearman ρ=0.733、p=0.00035）。
  本脚本用自有 facts 库（11k 场、2026-07~12）做同构检验：
    * 各联赛 × 各频道（hk / hg / bd / jz）的模型命中率（生产口径 predict_fact，不重算概率）；
    * 时间对半劈成前后两段各自排名，算 Spearman ρ（联赛可预测性排序跨期稳不稳）；
    * 只出参考信息，**不改 config、不参与任何门禁、不影响生产链**。
      判读口径：ρ 高只说明「哪些联赛好预测」这件事稳定，**不等于**「应该按联赛分层调阈值」——
      是否分层仍按既有纪律走（小样本不折腾、改阈值须先过门禁）。

用法：
    python3 -m evaluate.backtest.league_strat            # 全窗
    python3 -m evaluate.backtest.league_strat --since 2026-08-01 --until 2026-12-31 --out dist/league_strat.json

口径与既有旁路一致：
  * 命中判定复用 calibrate_thresholds._hit（与 evaluate/ledger 同口径）；
  * 概率只走生产 compute.predict.channels.predict_fact（不自己重算）；
  * 联赛名沿用 LEAGUE_NORMALIZE 规范（英→中 41 条映射，与 ingest 同一套）。
"""
from __future__ import annotations

import argparse
import json
import math
import sys
from collections import defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from evaluate.backtest.calibrate_thresholds import _hit, _score        # noqa: E402
from ingest import db as dbmod                                          # noqa: E402

CHANNELS = ("hk", "hg", "bd", "jz")
MIN_N = 40                     # 联赛×频道最小样本：低于此不计入排名（se≈8pp，纯噪声）


def _collect(rows_by_ch: dict, since: str, until: str) -> dict:
    """一次遍历 facts，产出 {ch: [(date, league, p, hit, star)]}。

    星级与 gap_watch 与台账同口径（star≥1 才结算）；prob 为星级表作用的那个数值。
    """
    from compute.predict import channels as ch_mod
    from compute.predict import stars as star_mod
    out = {ch: [] for ch in CHANNELS}
    facts = dbmod.facts_from_db(since, until)
    for f in facts:
        sc = _score(f.get("score") or "")
        if not sc:
            continue
        for ch in CHANNELS:
            rec = (ch_mod.predict_fact(f, channels=(ch,)).get("channels") or {}).get(ch) or {}
            if rec.get("status") != "ok":
                continue
            p = rec.get("prob")
            hit = _hit(ch, rec, sc)
            if p is None or hit is None:
                continue
            raw = star_mod._star_of_raw(ch, float(p), None)
            st, _ = star_mod.apply_adjust(raw, handicap=rec.get("handicap"))
            if int(st) < 1:
                continue
            out[ch].append((str(f.get("date")), f.get("league") or "", float(p), int(hit), int(st)))
    return out


def _rank(rows: list, key) -> dict:
    """key(row) → 联赛 {league: {n, hit, rate}}（只算 n≥MIN_N）。"""
    agg = defaultdict(lambda: [0, 0])
    for r in rows:
        lg = key(r)
        if not lg:
            continue
        b = agg[lg]
        b[0] += 1
        b[1] += r[3]
    out = {}
    for lg, (n, h) in agg.items():
        if n >= MIN_N:
            out[lg] = {"n": n, "hit": h, "rate": round(h / n, 4)}
    return out


def _spearman(xs: dict, ys: dict) -> tuple:
    """两套同键命中率 dict 之间的 Spearman ρ（按命中率排名，键 = 联赛）。"""
    def ranks(d):
        out, i = {}, 0
        keys = sorted(d, key=lambda k: -d[k]["rate"])
        while i < len(keys):
            j = i
            base = d[keys[i]]["rate"]
            while j + 1 < len(keys) and d[keys[j + 1]]["rate"] == base:
                j += 1
            avg_rank = (i + j + 2) / 2
            for k in range(i, j + 1):
                out[keys[k]] = avg_rank
            i = j + 1
        return out
    common = [k for k in sorted(set(xs) & set(ys))]
    if len(common) < 5:
        return None, len(common)
    rx, ry = ranks(xs), ranks(ys)
    n = len(common)
    num = sum((rx[k] - ry[k]) ** 2 for k in common)
    return round(1 - 6 * num / (n * (n * n - 1)), 4), n


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--since", default="2026-07-12")
    ap.add_argument("--until", default="2026-12-31")
    ap.add_argument("--out", default="", help="不写则只打印")
    a = ap.parse_args(argv)

    rows = _collect({ch: [] for ch in CHANNELS}, a.since, a.until)
    out = {"window": [a.since, a.until], "min_n": MIN_N, "channels": {}}
    for ch in CHANNELS:
        r = rows[ch]
        dates = sorted({x[0] for x in r})
        if not dates:
            out[ch] = {"n": 0, "note": "无已结算样本"}
            continue
        half = len(dates) // 2
        cut = dates[half]
        first, second = [x for x in r if x[0] < cut], [x for x in r if x[0] >= cut]
        seg1 = _rank(first, lambda x: x[1])
        seg2 = _rank(second, lambda x: x[1])
        rho, rho_n = _spearman(seg1, seg2)
        top = sorted(seg2.items(), key=lambda kv: -kv[1]["rate"])[:8]
        bottom = sorted(seg2.items(), key=lambda kv: kv[1]["rate"])[:8]
        out[ch] = {
            "n": len(r), "n_settled": sum(x[3] for x in r),
            "overall": round(sum(x[3] for x in r) / len(r), 4) if r else None,
            "split": [dates[0], cut, dates[-1]],
            "segs_days": [half, len(dates) - half],
            "spearman": {"rho": rho, "n_leagues": rho_n,
                          "note": "ρ 只衡量「联赛可预测性排序跨期稳不稳」，不等于该分层调阈值"},
            "top2_seg2": {k: v for k, v in top},
            "bottom2_seg2": {k: v for k, v in bottom},
        }
    print(json.dumps(out, ensure_ascii=False, indent=1))
    if a.out:
        p = Path(a.out)
        p.write_text(json.dumps(out, ensure_ascii=False, indent=1), encoding="utf-8")
        print("written", p)
    return 0


if __name__ == "__main__":
    sys.exit(main())
