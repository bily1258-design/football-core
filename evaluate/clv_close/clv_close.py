#!/usr/bin/env python3
"""evaluate/clv_close/clv_close.py — CLV（仅评估，不改任何阈值）。

CLV = 收盘市场隐含概率 − 出单时市场隐含概率（按出单方向）。
数据来自 evaluate/clv_snapshot/snapshots/*.json（首份=出单价，末份=收盘价）。
快照不足两份时如实报 insufficient_history，不编数。
用法：python3 evaluate/clv_close/clv_close.py
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SNAP_DIR = ROOT / "evaluate" / "clv_snapshot" / "snapshots"
PRED = ROOT / "dist" / "predictions.json"
OUT = ROOT / "evaluate" / "clv_close" / "clv_close.json"

PICK2IDX = {"home": 0, "draw": 1, "away": 2}


def main() -> int:
    snaps = sorted(SNAP_DIR.glob("*.json")) if SNAP_DIR.exists() else []
    body = {"n_snapshots": len(snaps), "snapshots": [s.name for s in snaps],
            "rule": "CLV 只读，不进生产阈值；样本不足时报 insufficient_history"}

    if len(snaps) < 2:
        body.update({"status": "insufficient_history", "n": 0, "mean_clv": None,
                     "share_positive": None,
                     "note": "需要至少两份赔率快照（出单前 + 收盘前）才能算 CLV"})
        OUT.parent.mkdir(parents=True, exist_ok=True)
        OUT.write_text(json.dumps(body, ensure_ascii=False, sort_keys=True, indent=1), encoding="utf-8")
        print(json.dumps({"status": "insufficient_history", "n_snapshots": len(snaps)}, ensure_ascii=False))
        return 0

    first = json.loads(snaps[0].read_text())["fids"]
    last = json.loads(snaps[-1].read_text())["fids"]
    pred = json.loads(PRED.read_text()) if PRED.exists() else {}
    rows = pred.get("predictions", [])

    vals = []
    for r in rows:
        fid = str(r.get("fid"))
        hk = (r.get("channels") or {}).get("hk")
        if not hk or int(hk.get("star") or 0) < 1:
            continue
        idx = PICK2IDX.get(hk.get("pick"))
        a, b = first.get(fid), last.get(fid)
        if idx is None or not a or not b:
            continue
        if not a.get("implied") or not b.get("implied"):
            continue
        vals.append(round(b["implied"][idx] - a["implied"][idx], 4))

    body.update({
        "status": "ok" if vals else "no_overlap",
        "n": len(vals),
        "mean_clv": round(sum(vals) / len(vals), 4) if vals else None,
        "share_positive": round(sum(1 for v in vals if v > 0) / len(vals), 4) if vals else None,
    })
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps(body, ensure_ascii=False, sort_keys=True, indent=1), encoding="utf-8")
    print(json.dumps({k: body[k] for k in ("status", "n", "mean_clv", "share_positive")},
                     ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
