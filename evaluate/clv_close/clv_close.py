#!/usr/bin/env python3
"""evaluate/clv_close/clv_close.py — CLV（仅评估，不改任何阈值）。

CLV = 收盘市场隐含概率 − 出单时市场隐含概率（按出单方向）。
数据来自 evaluate/clv_snapshot/snapshots/*.json：
  · 出单价 = 时刻最接近 dist/predictions.json 的 generated_at 的那份快照
  · 收盘价 = 该场开赛前最后一份含它的快照（开赛后水位冻结，故取不到就退化为最新一份）
快照不足两份 / 无交集时如实报 insufficient_history / no_overlap，不编数。
用法：python3 evaluate/clv_close/clv_close.py
"""
from __future__ import annotations

import json
import sys
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SNAP_DIR = ROOT / "evaluate" / "clv_snapshot" / "snapshots"
PRED = ROOT / "dist" / "predictions.json"
OUT = ROOT / "evaluate" / "clv_close" / "clv_close.json"
DAILY = ROOT / "evaluate" / "clv_close" / "daily"

PICK2IDX = {"home": 0, "draw": 1, "away": 2}


def _stamp_key(s: str) -> str:
    """水位戳可比：'2026-12-17 12:24:36' → '20261217T122436'。"""
    d = s.replace("-", "").replace(":", "").replace(" ", "T")
    return d.rstrip("Z")


def _ts(s: str):
    try:
        return datetime.strptime(_stamp_key(s)[:15], "%Y%m%dT%H%M%S")
    except (ValueError, IndexError):
        return None


def load_snaps():
    out = []
    if not SNAP_DIR.exists():
        return out
    for p in sorted(SNAP_DIR.glob("*.json")):
        try:
            b = json.loads(p.read_text(encoding="utf-8"))
        except (ValueError, OSError):
            continue
        out.append({"file": p.name, "stamp": b.get("stamp") or p.stem,
                    "ts": _ts(b.get("stamp") or p.stem) or None,
                    "fids": b.get("fids") or {}, "live": bool(b.get("live"))})
    out.sort(key=lambda s: _stamp_key(str(s["stamp"])))
    return out


AH_SIDE = {"home": 0, "away": 1}


def clv_ah(rows, snaps):
    """让球盘（两向）CLV：只覆盖 hg 频道（盘口/水位与 500 皇冠盘 asian.hg 同源）。

    硬约束（缺一条即 skip，不编数）：
      ① 频道 star>=1 且 pick ∈ {home, away}
      ② live 快照里存在 ah 结构（静态快照的 ah 只是 facts 盘口数字，剔掉）
      ③ 开盘/收盘盘口与 book 一致，且与频道 handicap 一致（盘口漂移 → 隐含不可比）
      ④ 开/收不是同一份快照
    bd 是让球三向，市场侧没有同盘的「让胜/让平/让负」真实价，故不判定。
    """
    vals, detail, skipped = [], [], 0
    for r in rows:
        fid = str(r.get("fid"))
        c = (r.get("channels") or {}).get("hg")
        if not c or int(c.get("star") or 0) < 1 or c.get("pick") not in AH_SIDE:
            continue
        side = AH_SIDE[c["pick"]]
        ch_hcp = c.get("handicap")
        have = []
        for s in snaps:
            if not s.get("live"):
                continue
            e = s["fids"].get(fid)
            if e and isinstance(e.get("ah"), dict) and e["ah"].get("implied"):
                have.append((s, e))
        if len(have) < 2:
            skipped += 1
            continue
        kick = None
        for _, e in have:
            if e.get("match_time"):
                kick = _ts(e["match_time"])
                break
        op_s, op = have[0]
        pre = [se for se in have if (not kick or not se[0]["ts"] or se[0]["ts"] <= kick)]
        cl_s, cl = (pre[-1] if pre else have[-1])
        if op_s is cl_s:
            skipped += 1
            continue
        a_op, a_cl = op["ah"], cl["ah"]
        try:
            if a_op.get("book") != a_cl.get("book"):
                skipped += 1
                continue
            if float(a_op.get("handicap")) != float(a_cl.get("handicap")):
                skipped += 1
                continue
            if ch_hcp is not None and float(a_op.get("handicap")) != float(ch_hcp):
                skipped += 1
                continue
        except (TypeError, ValueError):
            skipped += 1
            continue
        clv = round(a_cl["implied"][side] - a_op["implied"][side], 4)
        vals.append(clv)
        if len(detail) < 40:
            detail.append({"fid": fid, "pick": c["pick"], "star": c.get("star"),
                           "handicap": a_op.get("handicap"), "book": a_op.get("book"),
                           "open": a_op["implied"][side], "close": a_cl["implied"][side],
                           "clv": clv})
    return {"n": len(vals), "skipped": skipped,
            "mean_clv": round(sum(vals) / len(vals), 4) if vals else None,
            "share_positive": round(sum(1 for v in vals if v > 0) / len(vals), 4) if vals else None,
            "detail": detail}


def main(argv=None) -> int:
    import argparse
    ap = argparse.ArgumentParser()
    ap.add_argument("--rebuild-daily", action="store_true",
                    help="强制重写 evaluate/clv_close/daily/<date>.json（默认按日归档只写一次、不可变）")
    ap.add_argument("--today", default=None, help="交易日锚(默认今天)，只用于判 final")
    a = ap.parse_args(argv)
    snaps = load_snaps()
    body = {"n_snapshots": len(snaps),
            "snapshots": [s["file"] for s in snaps],
            "n_live": sum(1 for s in snaps if s["live"]),
            "rule": "CLV 只读，不进生产阈值；auto_apply=false；样本不足时报 insufficient_history"}

    if len(snaps) < 2:
        body.update({"status": "insufficient_history", "n": 0, "mean_clv": None,
                     "share_positive": None,
                     "note": "需要至少两份赔率快照（出单时 + 收盘前）才能算 CLV"})
        return _write(body, a)

    pred = json.loads(PRED.read_text(encoding="utf-8")) if PRED.exists() else {}
    rows = pred.get("predictions", [])
    gen = _ts(pred.get("generated_at") or "") or (snaps[-1]["ts"] or None)

    vals, detail, skipped, by_ch = [], [], 0, {}
    for r in rows:
        fid = str(r.get("fid"))
        chans = r.get("channels") or {}
        rec = None
        ch_used = None
        for ch in ("hk", "tg"):
            c = chans.get(ch)
            if c and int(c.get("star") or 0) >= 1 and c.get("pick") in PICK2IDX:
                rec = c
                ch_used = ch
                break
        if not rec:
            skipped += 1
            continue
        idx = PICK2IDX[rec["pick"]]

        have = []
        for s in snaps:
            e = s["fids"].get(fid)
            if e and e.get("implied"):
                have.append((s, e))
        if not have:
            skipped += 1
            continue

        kick = None
        for _, e in have:
            if e.get("match_time"):
                kick = _ts(e["match_time"])
                break
        # 只有 live 快照（titan007 即时欧赔）能观测水位变动；静态快照只是 facts 价格的复制，
        # 拿它当开/收盘 = 恒 0，必须剔掉（否则 mean_clv 被 0 值淹没）。
        have = [se for se in have if se[0].get("live")]
        if not have:
            skipped += 1
            continue
        # 开盘价：最早观测到的那份（初盘）。不能用「最贴近 generated_at」——
        # 预测每轮重算，generated_at 永远是 now，会退化成 op==cl、CLV 恒 0。
        op_s, op = have[0]
        # 收盘价：开赛前最后一份；都在开赛后则取最新一份
        pre = [se for se in have if (not kick or not se[0]["ts"] or se[0]["ts"] <= kick)]
        cl_s, cl = (pre[-1] if pre else have[-1])
        # 同一份快照当开/收盘 = 没有任何水位变动可观测，不计入（否则 0 值稀释 mean_clv）
        if op_s is cl_s:
            skipped += 1
            continue

        if not op.get("implied") or not cl.get("implied"):
            skipped += 1
            continue
        clv = round(cl["implied"][idx] - op["implied"][idx], 4)
        vals.append(clv)
        by_ch.setdefault(ch_used, []).append(clv)
        if len(detail) < 40:
            detail.append({"fid": fid, "pick": rec["pick"], "star": rec.get("star"),
                           "open": op["implied"][idx], "close": cl["implied"][idx], "clv": clv})

    body.update({
        "status": "ok" if vals else "no_overlap",
        "n": len(vals),
        "skipped": skipped,
        "mean_clv": round(sum(vals) / len(vals), 4) if vals else None,
        "share_positive": round(sum(1 for v in vals if v > 0) / len(vals), 4) if vals else None,
        "out_ts": str(gen) if gen else None,
        "detail": detail,
        "auto_apply": False,
    })
    ah = clv_ah(rows, snaps)
    body["ah"] = ah
    body["ah_rule"] = ("两向 CLV 仅覆盖 hg 频道（皇冠盘，与 500 asian.hg 同源），"
                       "盘口须开/收/频道三处一致；bd 是让球三向、市场无同盘真实价 → 不判定")

    def _agg(vs):
        return {"n": len(vs),
                "mean_clv": round(sum(vs) / len(vs), 4) if vs else None,
                "share_positive": round(sum(1 for v in vs if v > 0) / len(vs), 4) if vs else None}

    bch = {k: _agg(v) for k, v in sorted(by_ch.items())}
    if ah.get("n"):
        bch["hg"] = _agg_ah(ah)
    body["by_channel"] = bch
    body["by_channel_rule"] = "按频道拆 CLV（三向 hk/tg + 两向 hg），供 evaluate/offline 连续窗口判定"
    return _write(body, a)


def _agg_ah(ah: dict) -> dict:
    """把 ah（两向 hg）汇总成与三向 by_channel 同构的一项；n==0 时均值必须是 None。"""
    n = int(ah.get("n") or 0)
    return {"n": n,
            "mean_clv": ah.get("mean_clv") if n else None,
            "share_positive": ah.get("share_positive") if n else None}


def _archive(body: dict, a=None) -> None:
    """按日归档（候补⑤）：evaluate/clv_close/daily/<date>.json 一天一档、只写一次、不可变。
    date 取出单日 out_ts[:10]；final = date < today（收盘后不再变）。
    已有 final 档与新算不一致只记 daily_drift，绝不覆盖（--rebuild-daily 才重写）。"""
    import datetime as _dt
    today = (getattr(a, "today", None) if a else None) or _dt.date.today().isoformat()
    d = (body.get("out_ts") or "")[:10] or today
    ah = body.get("ah") or {}
    doc = {"date": d,
           "out_ts": body.get("out_ts"),
           "status": body.get("status"),
           "n": body.get("n"),
           "mean_clv": body.get("mean_clv"),
           "share_positive": body.get("share_positive"),
           "skipped": body.get("skipped"),
           "n_snapshots": body.get("n_snapshots"),
           "by_channel": body.get("by_channel") or {},
           "ah": {"n": ah.get("n"), "mean_clv": ah.get("mean_clv"),
                  "share_positive": ah.get("share_positive")},
           "final": bool(d < today),
           "rule": body.get("rule")}
    DAILY.mkdir(parents=True, exist_ok=True)
    f = DAILY / f"{d}.json"
    key = ("n", "mean_clv", "share_positive", "by_channel", "ah")
    old = json.loads(f.read_text(encoding="utf-8")) if f.exists() else None
    if old and old.get("final") and not (getattr(a, "rebuild_daily", False) if a else False):
        same = all(old.get(k) == doc[k] for k in key)
        idx = {"date": d, "file": f.name, "n": old.get("n"), "recomputed": doc["n"],
               "recheck": "same" if same else "drift", "final": True}
        drift = [] if same else [{"date": d, "archived_n": old.get("n"),
                                  "recomputed_n": doc["n"],
                                  "archived_mean_clv": old.get("mean_clv"),
                                  "recomputed_mean_clv": doc["mean_clv"]}]
    else:
        f.write_text(json.dumps(doc, ensure_ascii=False, sort_keys=True, indent=1), encoding="utf-8")
        idx = {"date": d, "file": f.name, "n": doc["n"], "recomputed": doc["n"],
               "recheck": "updated" if old else "written", "final": doc["final"]}
        drift = []
    body["daily"] = idx
    body["daily_drift"] = drift
    body["daily_note"] = ("按日归档 evaluate/clv_close/daily/<date>.json：一天一档、只写一次；"
                          "date<today 落 final 终档不可变，与新算不一致只进 daily_drift 不覆盖，"
                          "--rebuild-daily 才强制重写")


def _write(body: dict, a=None) -> int:
    _archive(body, a)
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps(body, ensure_ascii=False, sort_keys=True, indent=1), encoding="utf-8")
    print(json.dumps({k: body.get(k) for k in ("status", "n", "mean_clv", "share_positive")},
                     ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
