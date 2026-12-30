"""ingest/sources/legacy_bridge.py — 迁移期桥接：从现有 football-dashboard 读已抓数据。

迁移阶段 ingest/sources 里的网络源可以逐个替换；在替换完成前，
所有历史事实统一从这个桥接器读（只读，不改旧仓库任何文件）。

水位戳 = 该文件里最新一场比赛的 match_time（或 generated_at）。
"""
from __future__ import annotations

import json
from pathlib import Path

LEGACY = Path("/data/data/com.termux/files/home/football-core/archive/legacy-dashboard")
DATA = LEGACY / "docs" / "data"

FILES = {
    "results": DATA / "results.json",
    "bjdc_pool": DATA / "bjdc_pool.json",
    "jingcai_onsale": DATA / "jingcai_onsale.json",
}


def available() -> dict:
    return {k: (p.exists(), p.stat().st_size if p.exists() else 0) for k, p in FILES.items()}


def read_results():
    d = json.loads(FILES["results"].read_text())
    return d


def read_bjdc_pool():
    return json.loads(FILES["bjdc_pool"].read_text())


def read_jingcai_onsale():
    return json.loads(FILES["jingcai_onsale"].read_text())


def watermark() -> dict:
    """输入水位戳：results.json 的 generated_at + 最新 match_time。"""
    r = read_results()
    ms = r.get("matches") or []
    latest = max((m.get("match_time") or "") for m in ms) if ms else ""
    return {"results_generated_at": r.get("generated_at"), "latest_match_time": latest,
            "total_matches": r.get("total_matches")}


def run_legacy_fetch(script: str, args=()):
    """显式调用旧仓库抓取脚本（需要新抓数据时用；生产默认走本地数据）。"""
    import subprocess

    cmd = ["python3", str(LEGACY / "scripts" / script), *map(str, args)]
    p = subprocess.run(cmd, capture_output=True, text=True, timeout=900)
    return {"cmd": cmd, "rc": p.returncode, "stdout": p.stdout[-2000:], "stderr": p.stderr[-2000:]}
