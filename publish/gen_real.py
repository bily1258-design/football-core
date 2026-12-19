#!/usr/bin/env python3
"""publish/gen_real.py — publish 阶段唯一出口（单文件产物 + 幂等校验）。

产物（全部派生可重放，写入方只有本脚本）：
  dist/config.json         口径快照（config/*.yaml → JSON，sort_keys，去掉绝对路径）
  dist/engine.final.js     引擎单文件（compute/engine/build.mjs 生成，自带内联口径）
  dist/product/cards.json  推演卡片（从 dist/predictions.json 派生，带 run_id/水位戳/版本）
  dist/publish_stamp.json  幂等印章（三个产物的 sha256 + versions）

用法：
  python3 publish/gen_real.py            # 构建并落章
  python3 publish/gen_real.py --check    # 重建后与印章比对，逐字节不一致 → exit 1
"""
from __future__ import annotations

import argparse
import hashlib
import json
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DIST = ROOT / "dist"
sys.path.insert(0, str(ROOT))

from compute.settings import CFG  # noqa: E402


def _sha(p: Path) -> str:
    return hashlib.sha256(p.read_bytes()).hexdigest()


def dump_config() -> Path:
    cfg = json.loads(json.dumps(CFG, ensure_ascii=False, sort_keys=True, default=str))
    meta = cfg.get("_meta", {})
    meta.pop("dir", None)          # 绝对路径不进产物，保证跨机逐字节一致
    cfg["_meta"] = meta
    out = DIST / "config.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(cfg, ensure_ascii=False, sort_keys=True, indent=1), encoding="utf-8")
    return out


def build_engine() -> Path:
    r = subprocess.run(["node", str(ROOT / "compute" / "engine" / "build.mjs")],
                       capture_output=True, text=True, cwd=str(ROOT))
    if r.returncode != 0:
        raise SystemExit(f"engine build failed:\n{r.stdout}\n{r.stderr}")
    out = DIST / "engine.final.js"
    if not out.exists():
        raise SystemExit("engine.final.js 未生成")
    return out


def engine_version() -> dict:
    """引擎版本 = engine.final.js 的 sha256 前 12 位（内容即版本，天然可追溯）。"""
    eng = DIST / "engine.final.js"
    v = {"engine_version": _sha(eng)[:12], "bytes": eng.stat().st_size} if eng.exists() else {}
    if v:
        (DIST / "engine_version.json").write_text(
            json.dumps(v, ensure_ascii=False, sort_keys=True, indent=1), encoding="utf-8")
    return v


def _manifest_watermark() -> dict:
    """只读 manifest 的水位戳（publish 不允许写 manifest）。"""
    mp = ROOT / "manifest.json"
    if not mp.exists():
        return {}
    try:
        w = json.loads(mp.read_text()).get("watermarks") or {}
    except Exception:
        return {}
    return w.get("ingest") or w


def build_product() -> Path:
    """推演卡片：只读 dist/predictions.json（publish 不做计算）。"""
    pred_p = DIST / "predictions.json"
    pred = json.loads(pred_p.read_text()) if pred_p.exists() else {}
    rows = pred.get("predictions", [])
    wm = _manifest_watermark()
    ev = (json.loads((DIST / "engine_version.json").read_text()).get("engine_version")
          if (DIST / "engine_version.json").exists() else None)
    vers = pred.get("versions") or {}
    prov = {                                   # 每条出单都要能追到这五项
        "run_id": pred.get("run_id"),
        "watermark": wm or pred.get("watermark"),
        "config_version": {k: vers.get(k) for k in
                           ("rule_version", "lambda_version", "channels_version")},
        "engine_version": ev,
        "rule_version": vers.get("rule_version"),
    }
    cards = []
    for r in rows:
        ch = r.get("channels", {})
        cards.append({
            "fid": r.get("fid"), "date": r.get("date"),
            "engine": {"lh": r.get("engine", {}).get("lh"), "la": r.get("engine", {}).get("la")},
            "picks": {k: {"pick": v.get("pick"), "pick_cn": v.get("pick_cn"),
                          "prob": v.get("prob"), "star": v.get("star")}
                      for k, v in ch.items()},
            "provenance": prov,
        })
    cards.sort(key=lambda c: (str(c.get("date")), str(c.get("fid"))))
    body = {
        "run_id": pred.get("run_id"),
        "window": pred.get("window"),
        "watermark": pred.get("watermark"),
        "versions": dict((pred.get("versions") or {}), **({"engine_version": ev} if ev else {})),
        "generated_at": pred.get("generated_at"),
        "n_cards": len(cards),
        "cards": cards,
    }
    out = DIST / "product" / "cards.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(body, ensure_ascii=False, sort_keys=True, indent=1), encoding="utf-8")
    return out


def stamp(paths: list[Path]) -> dict:
    return {
        "versions": {
            "config": CFG["_meta"]["versions"],
            "config_hashes": CFG["_meta"]["hashes"],
            "engine_builder": "1.0.0",
            "engine": (json.loads((DIST / "engine_version.json").read_text())
                       if (DIST / "engine_version.json").exists() else {}),
        },
        "products": {str(p.relative_to(ROOT)): {"sha256": _sha(p), "bytes": p.stat().st_size}
                     for p in paths},
    }


def build_v2() -> Path | None:
    """v2 同构导出（旧看板字段）。predictions.json 缺失则跳过；结构自检失败只告警不阻塞。"""
    pred = DIST / "predictions.json"
    if not pred.exists():
        return None
    import gen_v2
    ledger_p = ROOT / "evaluate" / "ledger" / "ledger.json"
    parlay_p = DIST / "parlay.json"
    rules_p = ROOT / "config" / "rules.yaml"
    ledger = json.loads(ledger_p.read_text()) if ledger_p.exists() else None
    parlay_doc = json.loads(parlay_p.read_text()) if parlay_p.exists() else None
    rules = None
    if rules_p.exists():
        try:
            import yaml
            rules = yaml.safe_load(rules_p.read_text()) or {}
        except Exception:
            rules = None
    doc = gen_v2.build(json.loads(pred.read_text()), ledger=ledger,
                       parlay_doc=parlay_doc, rules=rules)
    errs = gen_v2.check(doc)
    out = DIST / "product" / "v2.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(doc, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    if errs:
        print(f"WARN v2 导出结构自检 {len(errs)} 项: {errs[:3]}")
    return out


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--check", action="store_true", help="幂等校验：重建后与印章逐字节比对")
    a = ap.parse_args()

    dump_config()
    eng = build_engine()
    engine_version()
    prod = build_product()
    evp = DIST / "engine_version.json"
    paths = [DIST / "config.json", eng, prod] + ([evp] if evp.exists() else [])
    v2 = build_v2()
    if v2:
        paths.append(v2)
    now = stamp(paths)

    sp = DIST / "publish_stamp.json"
    if a.check:
        if not sp.exists():
            print("FAIL 无 publish_stamp.json（先跑一次 gen_real.py）")
            return 1
        old = json.loads(sp.read_text())
        diff = []
        for k, v in now["products"].items():
            ov = old.get("products", {}).get(k)
            if not ov or ov["sha256"] != v["sha256"]:
                diff.append(k)
        if diff:
            print("FAIL 幂等校验不一致: " + ", ".join(diff))
            return 1
        print(f"OK 幂等校验通过：{len(now['products'])} 个产物逐字节一致")
        return 0

    sp.write_text(json.dumps(now, ensure_ascii=False, sort_keys=True, indent=1), encoding="utf-8")
    print(f"OK publish 完成：{len(now['products'])} 个产物 + 印章")
    for k, v in now["products"].items():
        print(f"  {k}  {v['bytes']}B  {v['sha256'][:12]}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
