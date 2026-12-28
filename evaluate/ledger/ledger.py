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
import time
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
# 已发布终档被 --rebuild-daily 重写时，旧档整份留档在这里（append-only，永不删）。
SUPERSEDED = DAILY / "_superseded"
MANIFEST = ROOT / "manifest.json"

RULE = "各频道独立结算；命中率不跨频道合并；tg 为覆盖概率非中奖率；★0 观望不计战绩"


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

    day_agg = defaultdict(lambda: defaultdict(
        lambda: {"n": 0, "hit": 0, "push": 0, "miss": 0, "pending": 0}))
    # 没有 facts 行的场次（day 未知）：只能记 pending，不参与按日归档与命中率
    orphan = defaultdict(lambda: {"n": 0, "hit": 0, "push": 0, "miss": 0, "pending": 0})
    # 每日落结算的场次 id（去重）：日档漂移判定用「场次集合」比「场数」强，
    # 单纯数量相等可能掩盖「漏一场又补一场」的真实数据漂移。
    day_ids = defaultdict(set)
    # 逐场结果（fid → hit/miss/push）。judge round-2 F6：只比「场次集合」会漏掉
    # 「同一场次命中↔未中翻转」这种真漂移（集合没变、比分却变了）。
    day_res = defaultdict(dict)
    for r in rows:
        pair = info.get(str(r.get("fid")))
        sc = parse_score(pair[0] if pair else "")
        day = pair[1] if pair else None
        for ch, rec in (r.get("channels") or {}).items():
            if int(rec.get("star") or 0) < 1:
                continue
            key = (ch, int(rec["star"]))
            b = day_agg[day][key] if day else orphan[key]
            if sc is None:
                b["pending"] += 1
                continue
            res = settle(ch, rec, sc[0], sc[1])
            if res is None:
                continue
            b["n"] += 1
            b[res] += 1
            if day:
                day_ids[day].add(str(r.get("fid")))
                day_res[day][f"{r.get('fid')}:{ch}"] = res

    DAILY.mkdir(parents=True, exist_ok=True)
    # ── 按日归档（候补④）：一天一档，只写一次、不可变。
    #    ★ 口径升级（撤档解封，2026-12-23）：final:true 的日档是「当天发出的方向」的唯一凭证。
    #    之后重算只做漂移体检（场次集合 + 同规则下聚合一致），**不再改写合计**：
    #      台账合计 = Σ 终档（当时口径，冻结）+ Σ 未终档日（今日口径，可重算）
    #    规则撤档 / 抬 p_floor 会让重算结果「变小」（重算集合 ⊆ 终档集合），那是规则变更不是数据漂移；
    #    出现「终档没有、重算才有」的场次（集合变多）= 真漂移，照旧进 daily_drift。
    arch_days = set()
    for f in DAILY.glob("*.json"):
        nm = f.stem
        if not (a.since <= nm <= a.until):
            continue
        try:
            if json.loads(f.read_text(encoding="utf-8")).get("final"):
                arch_days.add(nm)
        except Exception:
            pass
    days = sorted(set(x for x in day_agg if x) | arch_days)
    idx, drift = [], []
    agg = defaultdict(lambda: {"n": 0, "hit": 0, "push": 0, "miss": 0, "pending": 0})
    total_settled = 0
    rule_rv = ((pred.get("versions") or {}).get("rule_version")
               or (_manifest().get("versions") or {}).get("rule_version"))
    for d in days:
        dws = {}
        for (ch, star), b in sorted((day_agg.get(d) or {}).items()):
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
               "rule_version": rule_rv,
               "watermark": pred.get("watermark") or _ingest_watermark(),
               "settled": settled,
               "settled_ids": sorted(day_ids.get(d, ())),
               "settled_res": dict(sorted(day_res.get(d, {}).items())),
               "pending": pend,
               "final": final,
               "rule": RULE,
               "by_channel_star": dws}
        f = DAILY / f"{d}.json"
        old = json.loads(f.read_text(encoding="utf-8")) if f.exists() else None
        # ★ 已发布终档（final:true）永不就地改写：那是当天发出方向的唯一凭证。
        #   --rebuild-daily 也只允许「留档 + 追加更正记录」：旧档整份落到
        #   daily/_superseded/<date>.<ts>.json，新档 corrections[] 追加一条
        #   （旧的 by_channel_star 与 settled 一并留在新档里，可逐档对照）。
        superseded_note = None
        if old and old.get("final") and a.rebuild_daily:
            SUPERSEDED.mkdir(parents=True, exist_ok=True)
            bak = SUPERSEDED / f"{d}.{time.strftime('%Y%m%dT%H%M%S')}.json"
            bak.write_text(json.dumps(old, ensure_ascii=False, sort_keys=True, indent=1),
                           encoding="utf-8")
            superseded_note = {
                "at": time.strftime("%Y-%m-%dT%H:%M:%S"),
                "reason": "rebuild-daily",
                "backup": str(bak.relative_to(ROOT)),
                "old_settled": old.get("settled"),
                "old_settled_ids": old.get("settled_ids"),
                "old_rule_version": old.get("rule_version"),
                "old_by_channel_star": old.get("by_channel_star"),
            }
        if old and old.get("final") and not a.rebuild_daily:
            same = old.get("by_channel_star") == dws
            # 规则版本变了（如撤档 / 抬 floor / 合并档位）→ 星级分布按定义会变，这不是漂移：
            # 历史日档记录当时发出的方向，冻结不动。
            old_rv = old.get("rule_version")
            # 旧档没有 rule_version（迁移前的存量档）时不能当成「规则变了」：那会把
            # 任何「结算数恰好相同」的真实漂移静默记成 rule_changed。缺版本号按未知处理，
            # 走严格比对（不一致就进 drift）。
            rv_changed = bool(old_rv) and old_rv != rule_rv
            if old.get("settled_ids") is not None:
                old_set, new_set = set(old["settled_ids"]), set(doc["settled_ids"])
                extra = sorted(new_set - old_set)      # 终档没有、重算才有 → 真漂移
                gone = sorted(old_set - new_set)       # 撤档/抬 floor 导致的规则性缩小
                ids_same = not extra and not gone
                id_mode = "ids"
            else:
                extra, gone = [], []
                ids_same = old.get("settled") == settled
                id_mode = "count"
            frozen_ok = rv_changed and ids_same            # 集合相同、只是星级形状变了
            shrink_ok = rv_changed and not extra           # 集合只变小（重算 ⊆ 终档）
            # F6：逐场结果比对。集合没变但命中↔未中翻转 = 比分/盘口被改，是真漂移。
            old_res = old.get("settled_res") or {}
            new_res = doc.get("settled_res") or {}
            flipped = sorted(k for k in set(old_res) & set(new_res)
                             if old_res[k] != new_res[k])
            res_mode = "res" if (old_res and new_res) else "ids"
            if flipped:
                drift.append({"date": d, "archived_settled": old.get("settled"),
                              "recomputed_settled": settled,
                              "result_flipped": flipped[:20],
                              "result_flipped_n": len(flipped),
                              "archived_rule_version": old_rv,
                              "rule_version": rule_rv})
            elif not same and not (frozen_ok or shrink_ok):
                drift.append({"date": d, "archived_settled": old.get("settled"),
                              "recomputed_settled": settled,
                              "too_many_ids": extra,
                              "archived_rule_version": old_rv,
                              "rule_version": rule_rv})
            entry = {"date": d, "file": f.name, "settled": old.get("settled"),
                     # 终档为准：台账取用的合计就是终档值（不可变），今日重算值另存备查
                     "recomputed": old.get("settled"),
                     "recomputed_today": settled,
                     "recheck": ("drift" if flipped else ("same" if same else
                                ("rule_changed" if (frozen_ok or shrink_ok) else "drift"))),
                     "final": True}
            if frozen_ok or shrink_ok:
                # 星档差异被冻结丢弃，至少留下「哪些频道形状变了」和缩了多少场，好和真漂移区分开
                entry["rule_changed"] = {
                    "from": old_rv, "to": rule_rv, "id_check": id_mode,
                    "result_check": res_mode,
                    "ids_dropped": len(gone), "ids_added": len(extra),
                    "star_changed": sorted(
                        ch for ch in set(old.get("by_channel_star") or {}) | set(dws)
                        if (old.get("by_channel_star") or {}).get(ch) != dws.get(ch))}
            idx.append(entry)
            auth_ws = old.get("by_channel_star") or {}
            total_settled += int(old.get("settled") or 0)
        else:
            if superseded_note:
                # 追加式更正：保留历史更正记录，不覆盖（已发布终档的唯一合法改写路径）
                doc["corrections"] = list((old or {}).get("corrections") or []) + [superseded_note]
            f.write_text(json.dumps(doc, ensure_ascii=False, sort_keys=True, indent=1),
                         encoding="utf-8")
            idx.append({"date": d, "file": f.name, "settled": settled,
                        "recomputed": settled, "recomputed_today": settled,
                        "recheck": "updated" if old else "written",
                        "final": final,
                        **({"superseded": superseded_note["backup"]} if superseded_note else {})})
            auth_ws = dws
            total_settled += settled
        for ch, stars in (auth_ws or {}).items():
            for sk, v in stars.items():
                b = agg[(ch, int(str(sk).replace("star", "")))]
                for k in ("n", "hit", "push", "miss", "pending"):
                    b[k] += int(v.get(k) or 0)
    for key, b in orphan.items():
        for k in ("n", "hit", "push", "miss", "pending"):
            agg[key][k] += b[k]

    out = {"run_id": pred.get("run_id") or _manifest().get("run_id"),
           "window": [a.since, a.until],
           "watermark": pred.get("watermark") or _ingest_watermark(),
           "versions": pred.get("versions") or _manifest().get("versions"),
           "settled": total_settled,
           "rule": RULE,
           "by_channel_star": {}}
    for (ch, star), b in sorted(agg.items()):
        denom = b["hit"] + b["miss"]
        rate = round(b["hit"] / denom, 4) if denom else None
        out["by_channel_star"].setdefault(ch, {})[f"star{star}"] = {
            **b, "hit_rate": rate}
    out["daily"] = idx
    out["daily_drift"] = drift
    out["daily_note"] = ("按日归档 evaluate/ledger/daily/<date>.json：一天一档；"
                         "只有 pending==0 且 settled>0 的日才落 final 终档、终档不可变（补录未回齐前可重写）；"
                         "台账合计 = Σ 终档（当时发出的方向、冻结）+ Σ 未终档日（今日规则、可重算）；"
                         "终档与新算不一致只进 daily_drift 不覆盖；--rebuild-daily 才强制重写，"
                         "但重写前旧档整份留到 daily/_superseded/<date>.<ts>.json 并在新档追加 corrections 记录；"
                         "日档 rule_version 与当前规则不同且「重算场次集合 ⊆ 终档集合」→ 记 rule_changed"
                         "（历史等级冻结、不算漂移，rule_changed.ids_dropped 记缩了多少场），"
                         "只有重算多出终档没有的场次或同规则下聚合不一致才算漂移；"
                         "新日档还带 settled_res（逐 fid 命中/未中），与终档逐场比对，"
                         "集合没变但命中↔未中翻转同样算漂移（result_flipped）；"
                         "旧档缺 rule_version 不享受该豁免")

    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps(out, ensure_ascii=False, sort_keys=True, indent=1), encoding="utf-8")
    print(json.dumps({"out": str(OUT), "settled": total_settled,
                      "channels": list(out["by_channel_star"].keys()),
                      "daily_days": len(idx), "daily_drift": len(drift)}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
