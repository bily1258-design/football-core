#!/usr/bin/env python3
"""publish/check_resume_equiv.py — 验收门槛 6：中断续跑 ≡ 全链重跑（逐字节）。

做法（**在临时目录的仓库副本里跑，绝不碰线上 dist/**）：
  1. 把仓库（除 .git）复制到 ~/resume_equiv_tmp_<ts>/
  2. 在副本里：删掉 compute/publish 的 stage_done + dist/ 产物（模拟中途断掉）
  3. 在副本里 run_pipeline.py --resume --verify 从断点续跑
  4. 逐字节比对副本里的产物 vs 副本原样（= 生产那次全链重跑的产物）：不一致即 exit 1
  5. 结束删掉副本（--keep 保留）

为什么必须用副本：旧版直接在线上仓库里删 dist/ 再续跑，一旦 --since/--until 与
manifest.json 的窗口不一致，就等于用另一个窗口的产物覆盖线上 dist/，既报假 FAIL
又把历史日档写脏（11-16~11-20 会被拉进来）。副本模式从根上隔离。

窗口口径：续跑用的是 manifest.json 里记的那个窗口。给 --since/--until 时必须与
manifest 一致，否则 exit 2（不删任何东西）。

用法：python3 publish/check_resume_equiv.py [--keep] [--since 2026-12-28] [--until 2026-12-29]
"""
from __future__ import annotations

import argparse
import hashlib
import json
import shutil
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
MANIFEST = ROOT / "manifest.json"
WATCH = ["predictions.json", "parlay.json", "config.json", "engine.final.js",
         "engine_version.json", "product/cards.json"]
IGNORE = shutil.ignore_patterns(".git", "__pycache__", "node_modules", "*.pyc")


def sha(p: Path) -> str:
    return hashlib.sha256(p.read_bytes()).hexdigest()


def snap(dist: Path) -> dict:
    return {f: sha(dist / f) for f in WATCH if (dist / f).exists()}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--since", default=None, help="必须与 manifest.json 的窗口一致（或不给）")
    ap.add_argument("--until", default=None)
    ap.add_argument("--keep", action="store_true", help="保留副本目录便于排查")
    a = ap.parse_args()

    if not MANIFEST.exists():
        print("FAIL 无 manifest.json，先跑一次 run_pipeline.py")
        return 1

    m = json.loads(MANIFEST.read_text())
    win = m.get("window") or {}
    for k, v in (("since", a.since), ("until", a.until)):
        if v and v != win.get(k):
            print(f"FAIL --{k} {v} 与 manifest.json 窗口 {win.get(k)} 不一致 → "
                  f"续跑产物必然对不上（旧版会因此写脏线上 dist/）。"
                  f"要么不给窗口参数，要么先按 {v} 跑一次生产管道。")
            return 2

    tmp = ROOT.parent / f"resume_equiv_tmp_{time.strftime('%Y%m%dT%H%M%S')}"
    print(f"copy {ROOT} -> {tmp} (不含 .git)")
    shutil.copytree(ROOT, tmp, ignore=IGNORE, symlinks=True)

    try:
        dist = tmp / "dist"
        before = snap(dist)
        if not before:
            print("FAIL 副本 dist/ 无产物")
            return 1

        # 模拟中断：抹掉 compute/publish 的阶段标记 + 产物（ingest 保留，续跑要从水位接上）
        mm = json.loads((tmp / "manifest.json").read_text())
        for st in ("compute", "publish"):
            if st in mm.get("stages", {}):
                mm["stages"][st] = {"status": "pending"}
        (tmp / "manifest.json").write_text(json.dumps(mm, ensure_ascii=False, indent=1))
        for f in ("predictions.json", "parlay.json", "config.json", "engine.final.js",
                  "engine_version.json", "publish_stamp.json", "product/cards.json"):
            p = dist / f
            if p.exists():
                p.unlink()
        if (dist / "product").exists():
            shutil.rmtree(dist / "product", ignore_errors=True)

        cmd = [sys.executable, str(tmp / "run_pipeline.py"), "--resume", "--verify"]
        r = subprocess.run(cmd, capture_output=True, text=True, cwd=str(tmp))
        if r.returncode != 0:
            print("FAIL 续跑本身失败:\n" + (r.stdout or "")[-800:] + (r.stderr or "")[-400:])
            return 1

        after = snap(dist)
        diff = [f for f in WATCH if before.get(f) != after.get(f)]
        if diff:
            print("FAIL 续跑产物与全链重跑不一致: " + ", ".join(diff))
            for f in diff:
                print(f"  {f}: {before.get(f, '')[:12]} -> {after.get(f, '')[:12]}")
            return 1
        print(f"OK 续跑 ≡ 全链重跑：{len(after)} 个产物逐字节一致"
              f"（窗口 {win.get('since')}..{win.get('until')}，在副本里跑，线上 dist/ 未动）")
        return 0
    finally:
        if a.keep:
            print(f"副本保留在 {tmp}")
        else:
            shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    sys.exit(main())
