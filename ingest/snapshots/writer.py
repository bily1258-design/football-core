"""ingest/snapshots/writer.py — 不可变事实层：matches_YYYYMMDD.json + INDEX.json。

规则：
  * 一个比赛日一个文件；已存在且内容不同 → 默认拒绝覆盖（事实层不可变），
    只有显式 force=True 才覆盖，并在 INDEX 里记 superseded 历史。
  * INDEX.json 记录每个快照的 sha256 / 行数 / 写入时间 / 输入水位戳。
"""
from __future__ import annotations

import hashlib
import json
import time
from pathlib import Path

SNAP_DIR = Path(__file__).resolve().parent
INDEX = SNAP_DIR / "INDEX.json"


def _sha(b: bytes) -> str:
    return hashlib.sha256(b).hexdigest()


def load_index() -> dict:
    if INDEX.exists():
        return json.loads(INDEX.read_text())
    return {"snapshots": {}}


def save_index(idx: dict):
    INDEX.write_text(json.dumps(idx, ensure_ascii=False, indent=1))


def write_snapshot(date: str, facts, watermark: dict = None, force=False) -> dict:
    d = str(date).replace("-", "")
    path = SNAP_DIR / f"matches_{d}.json"
    payload = {"snapshot_date": date, "created_at": time.strftime("%Y-%m-%d %H:%M:%S"),
               "watermark": watermark or {}, "n": len(facts), "facts": facts}
    raw = json.dumps(payload, ensure_ascii=False, sort_keys=True).encode()
    sha = _sha(raw)
    idx = load_index()
    rec = idx["snapshots"].get(date)
    if path.exists() and rec and rec.get("sha256") != sha and not force:
        return {"date": date, "status": "refused_immutable", "path": str(path), "sha256": sha,
                "existing_sha256": rec.get("sha256")}
    if path.exists() and rec and rec.get("sha256") == sha:
        return {"date": date, "status": "unchanged", "path": str(path), "sha256": sha, "n": len(facts)}
    if path.exists() and rec and rec.get("sha256") != sha:
        idx.setdefault("superseded", []).append({"date": date, "sha256": rec.get("sha256"),
                                                 "at": time.strftime("%Y-%m-%d %H:%M:%S")})
    path.write_bytes(raw)
    idx["snapshots"][date] = {"file": path.name, "sha256": sha, "n": len(facts),
                              "watermark": watermark or {}, "written_at": payload["created_at"]}
    save_index(idx)
    return {"date": date, "status": "written", "path": str(path), "sha256": sha, "n": len(facts)}


def list_snapshots(dates=None):
    idx = load_index()
    snap = idx["snapshots"]
    keys = sorted(snap) if dates is None else [d for d in dates if d in snap]
    return [(k, SNAP_DIR / snap[k]["file"]) for k in keys]
