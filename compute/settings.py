"""compute/settings.py — 唯一口径源加载器。

所有模块禁止硬编码阈值；必须 from compute.settings import CFG。
config/*.yaml 三个文件的 version + sha256 进入 manifest.json。
"""
from __future__ import annotations

import hashlib
import json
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


def paused_by_offline() -> set:
    """自动下线生效的频道集合（唯一口径 evaluate/offline/offline.json）。

    只有 config/rules.yaml::offline.auto_apply=true 且该频道有 actionable breach 才算停，
    且离线执行体自己不写任何生产配置——这里只是把它的结论读进开关判定。
    """
    off = CFG.get("offline") or {}
    if not off.get("auto_apply"):
        return set()
    p = ROOT / "evaluate" / "offline" / "offline.json"
    if not p.exists():
        return set()
    try:
        d = json.loads(p.read_text(encoding="utf-8"))
    except Exception:
        return set()
    return {b.get("channel") for b in (d.get("breaches") or []) if b.get("channel")}


def channel_enabled(ch: str) -> bool:
    """频道是否出单。两处开关叠加后唯一判定：channels.yaml::<ch>.enabled ∧ 未被自动下线停掉。"""
    cfg = (CFG.get("channels") or {}).get(ch) or {}
    if cfg.get("enabled") is False:
        return False
    return ch not in paused_by_offline()


def disabled_channels(chs=("hk", "tg", "hg", "bd", "jz")) -> list:
    """被关掉/被停的频道清单（审计用，落 manifest 与 predictions.meta）。"""
    return [ch for ch in chs if not channel_enabled(ch)]


def emit_flag(name: str, default: bool = False) -> bool:
    """环境变量可临时关掉某条规则（如 GAP_WATCH_OFF=1）。"""
    return os.environ.get(name, "").strip() in ("1", "true", "TRUE", "yes")


if __name__ == "__main__":
    import json

    print(json.dumps({"meta": CFG["_meta"], "channels": list(CFG["channels"].keys())},
                     ensure_ascii=False, indent=1))
