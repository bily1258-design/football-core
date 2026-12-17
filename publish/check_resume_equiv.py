#!/usr/bin/env python3
"""publish/check_resume_equiv.py — 验收门槛 6：中断续跑 ≡ 全链重跑（逐字节）。

做法：
  1. 记录当前 dist/* 产物 sha256（基准）
  2. 删掉 compute/publish 的 stage_done 与 dist/ 产物（模拟中途断掉）
  3. run_pipeline.py --resume --verify 从断点续跑
  4. 逐字节比对：不一致即 exit 1

用法：python3 publish/check_resume_equiv.py [--since 2026-12-10] [--until 2026-12-17]
"""
from __future__ import annotations

import argparse
import hashlib
import json
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DIST = ROOT / "dist"
MANIFEST = ROOT / "manifest.json"
WATCH = ["predictions.json", "parlay.json", "config.json", "engine.final.js",
         "engine_version.json", "product/cards.json"]


def sha(p: Path) -> str:
    return hashlib.sha256(p.read_bytes()).hexdigest()


def snap() -> dict:
    return {f: sha(DIST / f) for f in WATCH if (DIST / f).exists()}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--since", default=None)
    ap.add_argument("--until", default=None)
    a = ap.parse_args()

    if not MANIFEST.exists():
        print("FAIL 无 manifest.json，先跑一次 run_pipeline.py")
        return 1

    before = snap()
    if not before:
        print("FAIL dist/ 无产物")
        return 1

    # 模拟中断：抹掉 compute/publish 的阶段标记 + 产物（ingest 保留，续跑要从水位接上）
    m = json.loads(MANIFEST.read_text())
    for st in ("compute", "publish"):
        if st in m.get("stages", {}):
            m["stages"][st] = {"status": "pending"}
    MANIFEST.write_text(json.dumps(m, ensure_ascii=False, indent=1))
    for f in ("predictions.json", "parlay.json", "config.json", "engine.final.js",
              "engine_version.json", "publish_stamp.json", "product/cards.json"):
        p = DIST / f
        if p.exists():
            p.unlink()
    if (DIST / "product").exists():
        shutil.rmtree(DIST / "product", ignore_errors=True)

    cmd = [sys.executable, str(ROOT / "run_pipeline.py"), "--resume", "--verify"]
    if a.since:
        cmd += ["--since", a.since]
    if a.until:
        cmd += ["--until", a.until]
    r = subprocess.run(cmd, capture_output=True, text=True, cwd=str(ROOT))
    if r.returncode != 0:
        print("FAIL 续跑本身失败:\n" + r.stdout[-800:] + r.stderr[-400:])
        return 1

    after = snap()
    diff = [f for f in WATCH if before.get(f) != after.get(f)]
    if diff:
        print("FAIL 续跑产物与全链重跑不一致: " + ", ".join(diff))
        for f in diff:
            print(f"  {f}: {before.get(f, '')[:12]} -> {after.get(f, '')[:12]}")
        return 1
    print(f"OK 续跑 ≡ 全链重跑：{len(after)} 个产物逐字节一致")
    return 0


if __name__ == "__main__":
    sys.exit(main())
