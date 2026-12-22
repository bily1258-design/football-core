#!/usr/bin/env python3
"""evaluate/ledger/ledger.py — 战绩账本（只读评估出口，永不写生产 config）。

输入：dist/predictions.json（本次预测） + ingest/football.db（facts.score 赛果）
输出：evaluate/ledger/ledger.json

口径（保留硬约束）：
  - 各频道独立结算、命中率不跨频道合并
  - tg 是「覆盖概率」不是中奖率 → 单独记 coverage_hit
  - 星 0（观望桶）不计战绩
用法：python3 evaluate/ledger/ledger.py [--since 2026-07-12] [--until 2026-12-17]
"""
from __future__ import annotations

import argparse
import json
from datetime import date
import sqlite3
import sys
from collections import defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

DB = ROOT / "ingest" / "football.db"
PRED = ROOT / "dist" / "predictions.json"
OUT = ROOT / "evaluate" / "ledger" / "ledger.json"
DAILY = ROOT / "evaluate" / "ledger" / "daily"
MANIFEST = ROOT / "manifest.json"


def _manifest() -> dict:
    """manifest 只读引用：predictions.json 不带水位戳时从这里兜底，保证台账可追溯。"""
    try:
        return json.loads(MANIFEST.read_text(encoding="utf-8"))
    except Exception:
        return {}


def _ingest_watermark():
    return (_manifest().get("watermarks") or {}).get("ingest")


def parse_score(s: str):
    if not s or "-" not in s:
        return None
    try:
        a, b = s.split("-")[:2]
        return int(a), int(b)
    except ValueError:
        return None


def settle(ch: str, rec: dict, sh: int, sa: int):
    """返回 'hit' | 'miss' | 'push' | None(无法结算)"""
    pick = rec.get("pick")
    hcap = rec.get("handicap")
    if ch == "hk":
        got = "home" if sh > sa else ("draw" if sh == sa else "away")
        return "hit" if pick == got else "miss"
    if ch == "tg":
        want = {int(x) for x in str(rec.get("pick_cn", "")).split("/") if x.strip().isdigit()}
        return None if not want else ("hit" if (sh + sa) in want else "miss")
    if hcap is None:
        return None
    hcap = float(hcap)
    adj = (sh - sa) - hcap          # canonical: 主让为正
    if ch == "hg":
        if pick == "home":
            return "hit" if adj > 0 else ("push" if adj == 0 else "miss")
        if pick == "away":
            return "hit" if adj < 0 else ("push" if adj == 0 else "miss")
        return None
    got = "w" if adj > 0 else ("d" if adj == 0 else "l")
    return "hit" if pick == got else "miss"


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--since", default="2026-07-12")
    ap.add_argument("--until", default="2026-12-17")
    ap.add_argument("--today", default=date.today().isoformat(),
                    help="判定某日是否已收盘（date < today 才落终档）；默认系统当日")
    ap.add_argument("--rebuild-daily", action="store_true",
                    help="强制重写 evaluate/ledger/daily/<date>.json（默认按日归档只写一次、不可变）")
    a = ap.parse_args()

    pred = json.loads(PRED.read_text()) if PRED.exists() else {}
    rows = pred.get("predictions", [])

    con = sqlite3.connect(str(DB))
    info = {str(fid): (sc, d) for fid, sc, d in con.execute(
        "select fid, score, date from facts where date>=? and date<=?", (a.since, a.until))}
    con.close()

    agg = defaultdict(lambda: {"n": 0, "hit": 0, "push": 0, "miss": 0, "pending": 0})
    day_agg = defaultdict(lambda: defaultdict(
        lambda: {"n": 0, "hit": 0, "push": 0, "miss": 0, "pending": 0}))
    # 每日落结算的场次 id（去重）：日档漂移判定用「场次集合」比「场数」强，
    # 单纯数量相等可能掩盖「漏一场又补一场」的真实数据漂移。
    day_ids = defaultdict(set)
    detail_n = 0
    for r in rows:
        pair = info.get(str(r.get("fid")))
        sc = parse_score(pair[0] if pair else "")
        day = pair[1] if pair else None
        for ch, rec in (r.get("channels") or {}).items():
            if int(rec.get("star") or 0) < 1:
                continue
            key = (ch, int(rec["star"]))
            b = agg[key]
            db_ = day_agg[day][key] if day else None
            if sc is None:
                b["pending"] += 1
                if db_:
                    db_["pending"] += 1
                continue
            res = settle(ch, rec, sc[0], sc[1])
            if res is None:
                continue
            b["n"] += 1
            b[res] += 1
            if db_:
                db_["n"] += 1
                db_[res] += 1
                day_ids[day].add(str(r.get("fid")))
            detail_n += 1

    out = {"run_id": pred.get("run_id") or _manifest().get("run_id"),
           "window": [a.since, a.until],
           "watermark": pred.get("watermark") or _ingest_watermark(),
           "versions": pred.get("versions") or _manifest().get("versions"),
           "settled": detail_n,
           "rule": "各频道独立结算；命中率不跨频道合并；tg 为覆盖概率非中奖率；★0 观望不计战绩",
           "by_channel_star": {}}
    for (ch, star), b in sorted(agg.items()):
        denom = b["hit"] + b["miss"]
        rate = round(b["hit"] / denom, 4) if denom else None
        out["by_channel_star"].setdefault(ch, {})[f"star{star}"] = {
            **b, "hit_rate": rate}
    # ── 按日归档（候补④）：一天一档，只写一次、不可变；历史判定不随当前水位/规则漂移
    #    按日重算 = 每天用的仍是「当日 facts.score + 当日 predictions」的 settle 口径；
    #    已有档与新算不一致只记 daily_drift，绝不覆盖（要覆盖得显式 --rebuild-daily）。
    DAILY.mkdir(parents=True, exist_ok=True)
    idx, drift = [], []
    for d in sorted(x for x in day_agg if x):
        dws = {}
        for (ch, star), b in sorted(day_agg[d].items()):
            denom = b["hit"] + b["miss"]
            dws.setdefault(ch, {})[f"star{star}"] = {
                **b, "hit_rate": round(b["hit"] / denom, 4) if denom else None}
        settled = sum(v["n"] for stars in dws.values() for v in stars.values())
        pend = sum(v["pending"] for stars in dws.values() for v in stars.values())
        # 只有「该日已无待赛(pending==0)且有结算」才落终档；终档才不可变。
        # 不能按 date<today 提前冻结：赛后补录的比分要几天才回来（12-20 当晚
        # pending=75、次日补到 244 场），一冻结就必然变成 daily_drift，
        # 而且日档合计永远追不上 ledger.settled（差额 = 漏掉的补录场次）。
        final = bool(settled > 0 and pend == 0)
        doc = {"date": d,
               "rule_version": (pred.get("versions") or {}).get("rule_version")
                               or (out.get("versions") or {}).get("rule_version"),
               "watermark": out.get("watermark"),
               "settled": settled,
               "settled_ids": sorted(day_ids.get(d, ())),
               "pending": pend,
               "final": final,
               "rule": out["rule"],
               "by_channel_star": dws}
        f = DAILY / f"{d}.json"
        old = json.loads(f.read_text(encoding="utf-8")) if f.exists() else None
        if old and old.get("final") and not a.rebuild_daily:
            same = old.get("by_channel_star") == dws
            # 规则版本变了（如 bd/jz 加 star_cap）→ 星级分布按定义会变，这不是漂移：
            # 历史日档记录的是当时发出的星，冻结不动；只要结算场数一致就记 rule_changed。
            old_rv = old.get("rule_version")
            # 旧档没有 rule_version（迁移前的存量档）时不能当成「规则变了」：那会把
            # 任何「结算数恰好相同」的真实漂移静默记成 rule_changed。缺版本号按未知处理，
            # 走严格比对（不一致就进 drift）。
            rv_changed = bool(old_rv) and old_rv != doc["rule_version"]
            if old.get("settled_ids") is not None:
                ids_same = sorted(old["settled_ids"]) == sorted(doc["settled_ids"])
                id_mode = "ids"
            else:
                ids_same = old.get("settled") == settled
                id_mode = "count"
            frozen_ok = rv_changed and ids_same
            if not same and not frozen_ok:
                drift.append({"date": d, "archived_settled": old.get("settled"),
                              "recomputed_settled": settled,
                              "archived_rule_version": old.get("rule_version"),
                              "rule_version": doc["rule_version"]})
            entry = {"date": d, "file": f.name, "settled": old.get("settled"),
                     "recomputed": settled,
                     "recheck": "same" if same else ("rule_changed" if frozen_ok else "drift"),
                     "final": True}
            if frozen_ok:
                # 星档差异被冻结丢弃，至少留下「哪些频道形状变了」，好和真漂移区分开
                entry["rule_changed"] = {
                    "from": old_rv, "to": doc["rule_version"], "id_check": id_mode,
                    "star_changed": sorted(
                        ch for ch in set(old.get("by_channel_star") or {}) | set(dws)
                        if (old.get("by_channel_star") or {}).get(ch) != dws.get(ch))}
            idx.append(entry)
        else:
            f.write_text(json.dumps(doc, ensure_ascii=False, sort_keys=True, indent=1),
                         encoding="utf-8")
            idx.append({"date": d, "file": f.name, "settled": settled,
                        "recomputed": settled,
                        "recheck": "updated" if old else "written",
                        "final": final})
    out["daily"] = idx
    out["daily_drift"] = drift
    out["daily_note"] = ("按日归档 evaluate/ledger/daily/<date>.json：一天一档；"
                         "只有 pending==0 且 settled>0 的日才落 final 终档、终档不可变（补录未回齐前可重写）；"
                         "终档与新算不一致只进 daily_drift 不覆盖；--rebuild-daily 才强制重写；"
                         "日档 rule_version 与当前规则不同且结算场次集合一致 → 记 rule_changed（历史星级冻结、不算漂移），"
                         "并在 index 的 rule_changed 字段留下星级形状变了的频道；旧档缺 rule_version 不享受该豁免")

    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps(out, ensure_ascii=False, sort_keys=True, indent=1), encoding="utf-8")
    print(json.dumps({"out": str(OUT), "settled": detail_n,
                      "channels": list(out["by_channel_star"].keys()),
                      "daily_days": len(idx), "daily_drift": len(drift)}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
