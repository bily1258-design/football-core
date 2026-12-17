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


def _content_sha(payload: dict) -> str:
    """内容 sha：剔除 created_at（时间戳不是内容），同输入重跑必须同 sha。"""
    body = {k: v for k, v in payload.items() if k != "created_at"}
    return _sha(json.dumps(body, ensure_ascii=False, sort_keys=True).encode())


def load_index() -> dict:
    if INDEX.exists():
        return json.loads(INDEX.read_text())
    return {"snapshots": {}}


def save_index(idx: dict):
    INDEX.write_text(json.dumps(idx, ensure_ascii=False, indent=1))


def write_snapshot(date: str, facts, watermark: dict = None, force=False) -> dict:
    d = str(date).replace("-", "")
    path = SNAP_DIR / f"matches_{d}.json"
    prev = None
    if path.exists():
        try:
            prev = json.loads(path.read_text())
        except Exception:
            prev = None
    # created_at 取「已有文件的值 / 否则现在」——不进 sha（否则同输入重跑永远算变更，
    # "unchanged" 分支永不触发，续跑等价直接失效）
    created_at = (prev or {}).get("created_at") or time.strftime("%Y-%m-%d %H:%M:%S")
    payload = {"snapshot_date": date, "created_at": created_at,
               "watermark": watermark or {}, "n": len(facts), "facts": facts}
    sha = _content_sha(payload)
    idx = load_index()
    if prev is not None:
        cur_sha = _content_sha(prev)
        if cur_sha == sha:
            return {"date": date, "status": "unchanged", "path": str(path), "sha256": sha,
                    "n": len(facts)}
        if not force:
            return {"date": date, "status": "refused_immutable", "path": str(path), "sha256": sha,
                    "existing_sha256": cur_sha}
    raw = json.dumps(payload, ensure_ascii=False, sort_keys=True).encode()
    if prev is not None:
        idx.setdefault("superseded", []).append({"date": date, "sha256": _content_sha(prev),
                                                 "at": time.strftime("%Y-%m-%d %H:%M:%S")})
    path.write_bytes(raw)
    idx["snapshots"][date] = {"file": path.name, "sha256": sha, "n": len(facts),
                              "watermark": watermark or {}, "written_at": created_at}
    save_index(idx)
    return {"date": date, "status": "written", "path": str(path), "sha256": sha, "n": len(facts)}


def list_snapshots(dates=None):
    idx = load_index()
    snap = idx["snapshots"]
    keys = sorted(snap) if dates is None else [d for d in dates if d in snap]
    return [(k, SNAP_DIR / snap[k]["file"]) for k in keys]
