"""compute/manifest.py — 链路身份与阶段标记的唯一写入方（调度器）。

硬规则（见 ARCHITECTURE.md）：
  · manifest.json 只由调度器（run_pipeline.py）写；ingest/compute/publish 只能调本模块追加自己的块。
  · 每次写入原子替换（tmp + os.replace），中断不会留半截 JSON。
  · 每个 stage 写 state/<stage>.stage_done.json，续跑时按它判断是否可跳过。
"""
from __future__ import annotations

import hashlib
import json
import os
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
MANIFEST = ROOT / "manifest.json"
STATE_DIR = ROOT / "state"
STAGES = ("ingest", "compute", "publish")


def sha256_file(p, n=16) -> str:
    h = hashlib.sha256()
    with open(p, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()[:n]


def _atomic_write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + f".tmp{os.getpid()}")
    tmp.write_text(text)
    os.replace(tmp, path)


def product(path, root: Path | None = None) -> dict:
    """产物指纹：相对路径 + sha256 前 16 位 + 字节数。文件缺失 → exists:false。"""
    p = Path(path)
    if not p.is_absolute():
        p = (root or ROOT) / p
    if not p.exists():
        return {"path": str(p.relative_to(root or ROOT)), "exists": False}
    return {"path": str(p.relative_to(root or ROOT)), "exists": True,
            "bytes": p.stat().st_size, "sha256": sha256_file(p)}


def new_run(since: str, until: str, channels) -> dict:
    """开一次新链路。run_id = 时间戳 + 输入窗口哈希，可读且可复算。"""
    stamp = time.strftime("%Y%m%dT%H%M%S")
    from compute.settings import CFG

    meta = CFG["_meta"]
    cfg_hash = hashlib.sha256(
        json.dumps(meta["hashes"], sort_keys=True).encode()).hexdigest()[:6]
    run_id = f"{stamp}_{since}_{until}_{cfg_hash}"
    return {
        "run_id": run_id,
        "created_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "window": {"since": since, "until": until},
        "channels": list(channels),
        "watermarks": {},
        "config": {name: {"version": meta["versions"][name], "sha256": meta["hashes"][name]}
                   for name in meta["versions"]},
        "versions": {"rule_version": meta["versions"]["rules.yaml"],
                     "lambda_version": meta["versions"]["lambda.yaml"],
                     "channels_version": meta["versions"]["channels.yaml"],
                     "engine_version": "none"},   # compute/engine 尚未迁入（见 ARCHITECTURE 缺口）
        "stages": {s: {"status": "pending"} for s in STAGES},
        "anomalies": [],
    }


def load(path: Path | None = None) -> dict | None:
    p = Path(path or MANIFEST)
    if not p.exists():
        return None
    try:
        return json.loads(p.read_text())
    except Exception:
        return None


def save(m: dict, path: Path | None = None) -> Path:
    p = Path(path or MANIFEST)
    m["updated_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
    _atomic_write(p, json.dumps(m, ensure_ascii=False, indent=1))
    return p


def stage_start(m: dict, stage: str) -> None:
    m["stages"][stage] = {"status": "running", "started_at": time.strftime("%Y-%m-%d %H:%M:%S")}
    save(m)


def stage_done(m: dict, stage: str, products=(), watermark: str | None = None,
               extra: dict | None = None) -> dict:
    """写阶段完成标记 + 产物指纹 + 水位戳。这是续跑判断的唯一依据。"""
    rec = {"status": "done", "finished_at": time.strftime("%Y-%m-%d %H:%M:%S"),
           "products": [product(p) for p in products]}
    if watermark:
        rec["watermark"] = watermark
        m.setdefault("watermarks", {})[stage] = watermark
    if extra:
        rec.update(extra)
    m["stages"][stage] = rec
    save(m)
    _atomic_write(STATE_DIR / f"{stage}.stage_done.json",
                  json.dumps({"run_id": m["run_id"], "stage": stage, **rec},
                             ensure_ascii=False, indent=1))
    return rec


def stage_ok(m: dict, stage: str) -> bool:
    """可跳过条件：stage_done 标记存在 且 run_id 一致 且 产物指纹全部对得上。"""
    rec = (m.get("stages") or {}).get(stage) or {}
    mark = STATE_DIR / f"{stage}.stage_done.json"
    if rec.get("status") != "done" or not mark.exists():
        return False
    try:
        tag = json.loads(mark.read_text())
    except Exception:
        return False
    if tag.get("run_id") != m.get("run_id"):
        return False
    for prod in rec.get("products") or []:
        if not prod.get("exists", False):
            return False
        cur = product(prod["path"])
        if cur.get("exists") and cur.get("sha256") != prod.get("sha256"):
            return False
    return True


def anomaly(m: dict, stage: str, kind: str, detail) -> None:
    """异常一律进 anomalies[]（as_completed 无超时 / DNS 不覆盖 / 缺源这类不吞掉）。"""
    m.setdefault("anomalies", []).append(
        {"stage": stage, "kind": kind, "detail": detail,
         "at": time.strftime("%Y-%m-%d %H:%M:%S")})
    save(m)
