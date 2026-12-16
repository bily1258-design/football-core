"""ingest/align/dedup.py — 去重：dedup_same_match(盘口号 + 日期键)。

旧系统问题：同一场比赛在不同源/不同日期的 fid 不同，导致重复计数。
键优先级： (beidan_no, date) → (jingcai_no, date) → (归一队名 + date)。
"""
from __future__ import annotations

import re
import unicodedata


def _norm_name(s) -> str:
    s = unicodedata.normalize("NFKC", str(s or ""))
    s = re.sub(r"[\s·\-\.\(\)（）]", "", s)
    return s.lower()


def match_key(fact) -> tuple:
    ids = fact.get("ids") or {}
    d = fact.get("date") or ""
    if ids.get("beidan_no"):
        return ("bn", str(ids["beidan_no"]), d)
    if ids.get("jingcai_no"):
        return ("jz", str(ids["jingcai_no"]), d)
    return ("nm", _norm_name(fact.get("home")), _norm_name(fact.get("away")), d)


def dedup_same_match(facts):
    """保留信息最全的一条（markets 键数最多 → 有比分 → fid 小）。返回 (kept, dropped_report)"""
    buckets = {}
    for f in facts:
        buckets.setdefault(match_key(f), []).append(f)
    kept, dropped = [], []
    for k, group in buckets.items():
        if len(group) == 1:
            kept.append(group[0])
            continue
        group.sort(key=lambda f: (-len(f.get("markets") or {}), f.get("score") is None, str(f.get("fid"))))
        kept.append(group[0])
        dropped.extend({"key": list(k), "fid": f.get("fid"), "reason": "dup"} for f in group[1:])
    kept.sort(key=lambda f: (f.get("match_time") or "", f.get("fid") or ""))
    return kept, dropped
