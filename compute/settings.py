"""compute/settings.py — 唯一口径源加载器。

所有模块禁止硬编码阈值；必须 from compute.settings import CFG。
config/*.yaml 三个文件的 version + sha256 进入 manifest.json。
"""
from __future__ import annotations

import hashlib
import os
from datetime import date, timedelta
from functools import lru_cache
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
CONFIG_DIR = ROOT / "config"
CONFIG_FILES = ("lambda.yaml", "rules.yaml", "channels.yaml")


class Config(dict):
    """点号读取的只读字典视图。"""

    def __getattr__(self, k):
        try:
            return self[k]
        except KeyError as e:  # pragma: no cover
            raise AttributeError(k) from e


def _wrap(o):
    if isinstance(o, dict):
        return Config({k: _wrap(v) for k, v in o.items()})
    if isinstance(o, list):
        return [_wrap(v) for v in o]
    return o


@lru_cache(maxsize=1)
def load_config() -> Config:
    merged: dict = {}
    versions: dict = {}
    hashes: dict = {}
    for name in CONFIG_FILES:
        p = CONFIG_DIR / name
        raw = p.read_bytes()
        data = yaml.safe_load(raw) or {}
        versions[name] = data.get("version", "0.0.0")
        hashes[name] = hashlib.sha256(raw).hexdigest()[:12]
        for k, v in data.items():
            if k in ("version", "updated"):
                continue
            merged.setdefault(k, {}) if isinstance(v, dict) and isinstance(merged.get(k), dict) else None
            if isinstance(v, dict) and isinstance(merged.get(k), dict):
                merged[k].update(v)
            else:
                merged[k] = v
    merged["_meta"] = {"versions": versions, "hashes": hashes, "dir": str(CONFIG_DIR)}
    return _wrap(merged)


CFG = load_config()


def history_days() -> int:
    """看板展示窗口（天）。唯一口径：config/rules.yaml 的 display.history_days。"""
    disp = CFG.get("display") or {}
    return int(disp.get("history_days") or 30)


def history_since(ref=None) -> str:
    """以 ref（ISO 串 / date，缺省今天）为锚点回溯 history_days-1 天，返回窗口起点 ISO。"""
    d = ref or date.today()
    if isinstance(d, str):
        d = date.fromisoformat(d[:10])
    return (d - timedelta(days=history_days() - 1)).isoformat()


def emit_flag(name: str, default: bool = False) -> bool:
    """环境变量可临时关掉某条规则（如 GAP_WATCH_OFF=1）。"""
    return os.environ.get(name, "").strip() in ("1", "true", "TRUE", "yes")


if __name__ == "__main__":
    import json

    print(json.dumps({"meta": CFG["_meta"], "channels": list(CFG["channels"].keys())},
                     ensure_ascii=False, indent=1))
