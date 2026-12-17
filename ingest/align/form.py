#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""ingest/align/form.py — 状态(form)由历史赛果内算，不外取。

口径（与旧仓 backfill_form.get_form 逐字一致，也是 ai_analysis._get_form）:
  · 每队近 window=5 场，取 严格 早于 该场 date 的已完赛场次（防前视）
  · gd = 场均净胜球（主队视角 gf-ga；客队取反）
  · pts = 场均积分（胜3平1负0）
facts.form = {"home_gd":.., "away_gd":..} —— 引擎只吃 gd（form_lh_weight 可配 0）。

这么做的原因: form 是「派生量」，只需 fact 里的 date+score，不该再挂外网源；
外网 form 一旦口径不同，λ 就漂了（parity 破）。
"""
from __future__ import annotations

import glob
import json
import re
from collections import defaultdict
from pathlib import Path

WINDOW = 5


def parse_score(s):
    """'1 - 2' / '1-2' → (1,2)；非比分(推迟/空) → None"""
    if not s:
        return None
    m = re.match(r"^\s*(\d+)\s*-\s*(\d+)\s*$", str(s))
    return (int(m.group(1)), int(m.group(2))) if m else None


def timeline_from_facts(facts):
    """facts → {team: [(date, gf, ga)]} 按 date 升序。"""
    tl = defaultdict(list)
    for f in facts:
        sc = parse_score(f.get("score"))
        if not sc:
            continue
        d = f.get("date") or ""
        gh, ga = sc
        tl[f.get("home")].append((d, gh, ga))
        tl[f.get("away")].append((d, ga, gh))
    for t in tl:
        tl[t].sort(key=lambda x: x[0])
    return tl


def load_history(root=None, exclude_dates=None):
    """读 ingest/snapshots/matches_*.json 历史 → timeline（只读，不改快照）。"""
    root = Path(root or Path(__file__).resolve().parent.parent.parent)
    exclude_dates = set(exclude_dates or ())
    facts = []
    for p in sorted(glob.glob(str(root / "ingest" / "snapshots" / "matches_*.json"))):
        d = Path(p).stem.replace("matches_", "")
        if d in {x.replace("-", "") for x in exclude_dates}:
            continue
        try:
            doc = json.load(open(p))
        except Exception:
            continue
        facts.extend(doc.get("facts") or [])
    return timeline_from_facts(facts)


def form_of(timeline, team, cutoff, window=WINDOW):
    """严格早于 cutoff 的近 window 场 → (pts/场, gd/场)；无历史 → (0.0, 0.0)"""
    ms = [m for m in timeline.get(team, []) if m[0] < cutoff][-window:]
    if not ms:
        return 0.0, 0.0
    pts = gd = 0
    for _, gf, ga in ms:
        gd += gf - ga
        pts += 3 if gf > ga else (1 if gf == ga else 0)
    n = len(ms)
    return round(pts / n, 2), round(gd / n, 2)


def attach_form(facts, timeline, window=WINDOW, overwrite=False):
    """给 facts 挂 form（已算好的默认跳过）。返回统计。"""
    st = {"filled": 0, "kept": 0, "no_team": 0}
    for f in facts:
        fm = f.get("form") or {}
        if not overwrite and fm.get("home_gd") is not None and fm.get("away_gd") is not None:
            st["kept"] += 1
            continue
        d = f.get("date") or ""
        h, a = f.get("home"), f.get("away")
        if not h or not a:
            st["no_team"] += 1
            continue
        _, hg = form_of(timeline, h, d, window)
        _, ag = form_of(timeline, a, d, window)
        f["form"] = {"home_gd": hg, "away_gd": ag}
        st["filled"] += 1
    return st
