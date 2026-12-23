#!/usr/bin/env python3
"""evaluate/shadow/shadow_eval.py — 影子评估（只读，结论绝不自动改写生产阈值）。

当前影子变体：hk 频道温度 T=1.0（关掉温度校准） vs 生产 T（config/rules.yaml 现值）。
输出 evaluate/shadow/report.json，带 "auto_apply": false。
改生产阈值必须人工 patch + 复验（这是硬边界）。
用法：python3 evaluate/shadow/shadow_eval.py --since 2026-07-12 --until 2026-12-17
"""
from __future__ import annotations

import argparse
import json
import math
import sqlite3
import sys
from datetime import date as _date
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from compute.settings import CFG, history_since  # noqa: E402
from compute.predict import channels as CH  # noqa: E402
from compute.predict import poisson, stars as star_mod  # noqa: E402

DB = ROOT / "ingest" / "football.db"
OUT = ROOT / "evaluate" / "shadow" / "report.json"
DAILY = ROOT / "evaluate" / "shadow" / "daily"     # 候补⑦：一天一档，只写一次、终档不可变
IDX = {"home": 0, "draw": 1, "away": 2}


def calibrate_at(p3, T):
    if not T:
        return list(p3)
    q = [x ** (1.0 / T) for x in p3]
    s = sum(q)
    return [x / s for x in q]


def metrics(probs, outcome):
    eps = 1e-12
    ll = -math.log(max(eps, probs[outcome]))
    br = sum((probs[i] - (1.0 if i == outcome else 0.0)) ** 2 for i in range(3))
    pick = max(range(3), key=lambda i: probs[i])
    return ll, br, 1 if pick == outcome else 0


def run_variant(rows, T):
    n = 0
    ll = br = hit = 0.0
    for fact, outcome in rows:
        ctx, err = CH.base_engine(fact)
        if err:
            continue
        p3 = calibrate_at(ctx["tri"], T)
        a, b, c = metrics(p3, outcome)
        ll += a; br += b; hit += c; n += 1
    if not n:
        return None
    return {"n": n, "logloss": round(ll / n, 4), "brier": round(br / n, 4),
            "hit_rate": round(hit / n, 4)}


def daily_metrics(rows, T_prod, T_shadow):
    """按日累积 prod/shadow 指标（候补⑦）。

    rows: [(date, fact, outcome)] —— 单次 base_engine、两变体共用量化结果，
    比「两变体各跑一遍」省一半 engine 调用。返回 {date: {prod:{...}, shadow:{...}}}。
    注意：日档只在「当日 facts + 当日温度配置」上重算，不引未来信息（T 是配置常量非拟合值）。
    """
    agg: dict = {}
    for d, fact, outcome in rows:
        ctx, err = CH.base_engine(fact)
        if err:
            continue
        tri = ctx["tri"]
        a = agg.setdefault(d, {"prod": [0.0, 0.0, 0.0, 0], "shadow": [0.0, 0.0, 0.0, 0]})
        for key, T in (("prod", T_prod), ("shadow", T_shadow)):
            p3 = calibrate_at(tri, T)
            ll, br, h = metrics(p3, outcome)
            c = a[key]
            c[0] += ll; c[1] += br; c[2] += h; c[3] += 1
    out = {}
    for d, a in sorted(agg.items()):
        row = {}
        for key in ("prod", "shadow"):
            ll, br, h, n = a[key]
            row[key] = None if not n else {"n": n, "logloss": round(ll / n, 4),
                                           "brier": round(br / n, 4), "hit_rate": round(h / n, 4)}
        out[d] = row
    return out


def _verdict(prod, shadow):
    if not (prod and shadow):
        return None
    return {
        "logloss_delta_shadow_minus_prod": round(shadow["logloss"] - prod["logloss"], 4),
        "brier_delta_shadow_minus_prod": round(shadow["brier"] - prod["brier"], 4),
        "hit_rate_delta_shadow_minus_prod": round(shadow["hit_rate"] - prod["hit_rate"], 4),
        "shadow_better_on_logloss": shadow["logloss"] < prod["logloss"],
    }


def archive_daily(by_day, T_prod, today, *, rebuild=False, pending_days=(), unscored=None,
                  since=None):
    """写 evaluate/shadow/daily/<date>.json（一天一档、只写一次、终档不可变）。

    pending_days：待算日（已 final 且已存在的日默认跳过重算，省 engine 调用）。
    终档与新算不一致只进 report.json::daily_drift，绝不覆盖；--rebuild-daily 才强制重写；
    --recheck-daily 才重算终档做比对。
    final = 该日「未收官场次(无比分)==0 且有样本」——不按 date<today 提前冻结：
    补录比分回来晚，提前冻结会把欠采样的日（12-21 n=21 却 0 已结算）永久钉死。
    """
    DAILY.mkdir(parents=True, exist_ok=True)
    unscored = unscored or {}
    idx, drift = [], []
    vers = CFG["_meta"]["versions"]
    rule = "影子只读：按日重算温度校准变体指标，结论不自动改写 config"
    UNPARSED = []
    if since:  # 派生层可重放：窗口外的日档剪掉，保持目录 == 30 天窗口（先算窗口内的，再剪）
        for p in sorted(DAILY.glob("*.json")):
            if p.stem < since:
                # final: true 的日档是已发布归档，窗口滑动不得删除（删了就丢历史战绩）
                # 注：本目录对 final 日变成「只增不删」，30 天窗口约束只作用于未 final 的日档
                try:
                    if json.loads(p.read_text(encoding="utf-8")).get("final"):
                        continue
                except Exception as e:                      # 解析失败：宁可保留也不误删，但要报出来
                    UNPARSED.append(p.name)
                    print("[shadow prune] skip unparsable: %s (%s)" % (p.name, e))
                    continue
                p.unlink()
    for d in sorted(x for x in set(list(by_day.keys()) + list(pending_days))
                    if not since or x >= since):
        f = DAILY / f"{d}.json"
        old = json.loads(f.read_text(encoding="utf-8")) if f.exists() else None
        if old and old.get("final") and not rebuild and d not in by_day:
            idx.append({"date": d, "file": f.name, "recheck": "skipped",
                        "final": True, "prod": old.get("prod"), "shadow": old.get("shadow")})
            continue
        row = by_day.get(d) or {}
        prod, shadow = row.get("prod"), row.get("shadow")
        if not prod and old:  # 今日/无样本：绝不把已有档覆盖成 null
            idx.append({"date": d, "file": f.name, "recheck": "skipped",
                        "final": old.get("final"), "prod": old.get("prod"),
                        "shadow": old.get("shadow")})
            continue
        pend = int(unscored.get(d) or 0)
        final = bool(pend == 0 and (prod or {}).get("n"))
        doc = {"date": d, "prod": prod, "shadow": shadow,
               "unscored": pend,
               "verdict": _verdict(prod, shadow),
               "variant": {"channel": "hk", "prod_T": T_prod, "shadow_T": 1.0},
               "final": final, "rule": rule, "config_versions": vers}
        if old and old.get("final") and not rebuild:
            same = old.get("prod") == prod and old.get("shadow") == shadow
            if not same:
                drift.append({"date": d, "archived_prod": old.get("prod"),
                              "recomputed_prod": prod})
            idx.append({"date": d, "file": f.name, "recheck": "same" if same else "drift",
                        "final": True, "prod": old.get("prod"), "shadow": old.get("shadow")})
        else:
            f.write_text(json.dumps(doc, ensure_ascii=False, sort_keys=True, indent=1),
                         encoding="utf-8")
            idx.append({"date": d, "file": f.name,
                        "recheck": "updated" if old else "written",
                        "final": final, "prod": prod, "shadow": shadow})
    return idx, drift


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--since", default="2026-07-12")
    ap.add_argument("--until", default="2026-12-17")
    ap.add_argument("--limit", type=int, default=1500)
    ap.add_argument("--daily-since", dest="daily_since", default=None,
                    help="日档窗口起点（缺省=display.history_days 天）")
    ap.add_argument("--today", default=None, help="锚定「今天」以判 final（缺省=系统日）")
    ap.add_argument("--rebuild-daily", dest="rebuild_daily", action="store_true",
                    help="强制重写日档（默认终档不可变）")
    ap.add_argument("--recheck-daily", dest="recheck_daily", action="store_true",
                    help="连终档一起重算比对（默认跳过已 final 的日，省 engine 调用）")
    a = ap.parse_args()

    con = sqlite3.connect(str(DB))
    raw = con.execute(
        "select fid, markets_json, form_json, score from facts "
        "where date>=? and date<=? and score is not null and score != '' "
        "order by date desc limit ?", (a.since, a.until, a.limit)).fetchall()
    con.close()

    rows = []
    for fid, mj, fj, sc in raw:
        try:
            sh, sa = (int(x) for x in sc.split("-")[:2])
        except Exception:
            continue
        outcome = 0 if sh > sa else (1 if sh == sa else 2)
        rows.append(({"fid": fid, "markets": json.loads(mj or "{}"),
                      "form": json.loads(fj or "{}")}, outcome))

    T_prod = CFG.cal_t.get("hk")
    prod = run_variant(rows, T_prod)
    shadow = run_variant(rows, 1.0)

    verdict = None
    if prod and shadow:
        verdict = {
            "logloss_delta_shadow_minus_prod": round(shadow["logloss"] - prod["logloss"], 4),
            "brier_delta_shadow_minus_prod": round(shadow["brier"] - prod["brier"], 4),
            "hit_rate_delta_shadow_minus_prod": round(shadow["hit_rate"] - prod["hit_rate"], 4),
            "shadow_better_on_logloss": shadow["logloss"] < prod["logloss"],
        }

    body = {
        "window": [a.since, a.until],
        "variant": {"channel": "hk", "prod_T": T_prod, "shadow_T": 1.0},
        "prod": prod, "shadow": shadow, "verdict": verdict,
        "auto_apply": False,
        "note": "影子只读：结论不自动改写 config；要改必须人工 patch rules.yaml 并重跑 evaluate/backtest 全窗口复验",
        "config_versions": CFG["_meta"]["versions"],
    }
    # ── 按日归档（候补⑦）：一天一档、只写一次、终档不可变
    #    既有铁律「历史不得用当前球队 rate 重算」→ 这里按日重算，且温度 T 是配置常量（非当日拟合值）；
    #    已 final 的日默认跳过 engine 重算（--recheck-daily 才比对，--rebuild-daily 才覆盖）。
    today = a.today or _date.today().isoformat()
    dsince = a.daily_since or history_since(a.until)
    skip = set()
    if not (a.rebuild_daily or a.recheck_daily) and DAILY.exists():
        for p in sorted(DAILY.glob("*.json")):
            try:
                if json.loads(p.read_text(encoding="utf-8")).get("final"):
                    skip.add(p.stem)
            except Exception:
                pass
    con = sqlite3.connect(str(DB))
    draw = con.execute(
        "select date, fid, markets_json, form_json, score from facts "
        "where date>=? and date<=? and score is not null and score != '' order by date",
        (dsince, a.until)).fetchall()
    unscored = {r[0]: r[1] for r in con.execute(
        "select date, count(*) from facts where date>=? and date<=? "
        "and (score is null or score = '') group by date", (dsince, a.until)).fetchall()}
    con.close()
    drows = []
    for d, fid, mj, fj, sc in draw:
        if d in skip:
            continue
        try:
            sh, sa = (int(x) for x in sc.split("-")[:2])
        except Exception:
            continue
        outcome = 0 if sh > sa else (1 if sh == sa else 2)
        drows.append((d, {"fid": fid, "markets": json.loads(mj or "{}"),
                          "form": json.loads(fj or "{}")}, outcome))
    by_day = daily_metrics(drows, T_prod, 1.0) if drows else {}
    idx, drift = archive_daily(by_day, T_prod, today, rebuild=a.rebuild_daily,
                               pending_days=sorted(skip), unscored=unscored, since=dsince)
    body["daily"] = idx
    body["daily_drift"] = drift
    body["daily_window"] = [dsince, a.until]
    body["daily_note"] = ("按日归档 evaluate/shadow/daily/<date>.json：一天一档；"
                          "只有该日未收官场次(unscored)==0 且有样本的日才落 final 终档、终档不可变"
                          "（补录未回齐前可重写）；终档与新算不一致只进 daily_drift 不覆盖；"
                          "--rebuild-daily 强制重写，--recheck-daily 才重算终档比对（默认跳过，省 engine）；"
                          "窗口(daily_window)外的日档自动剪掉——派生层可重放，无样本的日不出档")

    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps(body, ensure_ascii=False, sort_keys=True, indent=1), encoding="utf-8")
    print(json.dumps({"out": str(OUT), "prod": prod, "shadow": shadow,
                      "daily_days": len(idx), "daily_drift": len(drift)}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
