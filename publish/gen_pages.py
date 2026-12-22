#!/usr/bin/env python3
"""publish/gen_pages.py — 组装 Pages 静态出口 dist/pages/（新仓唯一的线上出口）。

数据输入只有一份：dist/product/v2.json（publish/gen_v2.py 产出，只读）。
静态前端来自 publish/assets/（旧仓 docs 的只读副本；新仓不改前端逻辑，
要改前端必须先在旧仓改完再拷回来，避免两份分叉）。

产物（同输入逐字节一致，不写时间戳）：
  dist/pages/index.html        跳到 v2.html（副本）
  dist/pages/v2.html v2.js v2.css
  dist/pages/data/v2.json      与 dist/product/v2.json 逐字节相同
  dist/pages/data/v2_boot.json 首屏小包：全部顶层块 + 近 2 日场次, partial=true
  dist/pages/data/v2_stamp.json 内容指纹 {"v": sha256(v2.json)[:12]}
  dist/pages/data/parlay_hist/<date>.json 按销售日切出的串关票面（前端回看用，
                                只搬 parlay_view.ch，不重算）

用法：python3 publish/gen_pages.py [--v2 <path>] [--out <dir>] [--check]
"""
from __future__ import annotations

import argparse
import datetime
import hashlib
import json
import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DIST = ROOT / "dist"
ASSETS = ROOT / "publish" / "assets"
V2_DEF = DIST / "product" / "v2.json"
OUT_DEF = DIST / "pages"
FRONT = ("index.html", "v2.html", "v2.js", "v2.css")
BOOT_KEEP_DAYS = 1          # 首屏小包保留「昨天起」的场次（老前端口径）
DAY_DIR = "v2_day"          # 按日分块目录（候补⑥：前端按需逐日拉，不再吃 1.4MB 全量包）

if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
from publish.v2_blocks import parlay_hist_files  # noqa: E402


def sha12(b: bytes) -> str:
    return hashlib.sha256(b).hexdigest()[:12]


def build_boot(doc: dict, today: str | None = None) -> dict:
    """首屏小包：全部顶层块 + 近 2 日场次，标 partial=true。

    「今天」优先取 doc.meta.today（gen_v2 写死的运行日），不再用系统时钟：
    否则跨零点重跑会把 boot 的场次窗口挪一天，破坏「同输入重跑逐字节一致」。
    """
    t = (today or (doc.get("meta") or {}).get("today")
         or datetime.date.today().isoformat())
    keep_from = (datetime.date.fromisoformat(t)
                 - datetime.timedelta(days=BOOT_KEEP_DAYS)).isoformat()
    ms = [m for m in doc.get("matches", []) if (m.get("d") or "") >= keep_from]
    boot = {k: v for k, v in doc.items() if k != "matches"}
    boot["partial"] = True
    boot["matches"] = ms
    return boot


def dump(o: dict) -> str:
    return json.dumps(o, ensure_ascii=False, separators=(",", ":"))


def build_days(doc: dict) -> list[dict]:
    """按日分块（候补⑥）：一天一档 data/v2_day/<d>.json（该日 matches 数组 + d/n）。
    只搬 v2.json 里的 matches，不重算任何字段。"""
    buckets: dict[str, list] = {}
    for m in doc.get("matches") or []:
        buckets.setdefault(m.get("d") or "", []).append(m)
    out: list[dict] = []
    for d in sorted(buckets, reverse=True):
        arr = buckets[d]
        body = dump({"d": d, "n": len(arr), "matches": arr})
        out.append({"d": d, "n": len(arr),
                    "sha": sha12(body.encode("utf-8")), "body": body})
    return out


def check(doc: dict, out: Path) -> list[str]:
    """出口自检：结构齐、指纹对、前端资源齐、无本机绝对路径。"""
    errs: list[str] = []
    for f in FRONT:
        if not (out / f).exists():
            errs.append("missing %s" % f)
    for f in ("data/v2.json", "data/v2_boot.json", "data/v2_stamp.json"):
        if not (out / f).exists():
            errs.append("missing %s" % f)
    if errs:
        return errs
    v2b = (out / "data" / "v2.json").read_bytes()
    if sha12(v2b) != json.loads((out / "data" / "v2_stamp.json").read_text())["v"]:
        errs.append("stamp 与 data/v2.json 内容指纹不一致")
    d2 = json.loads(v2b)
    if (d2.get("meta") or {}).get("count") != len(d2.get("matches") or []):
        errs.append("meta.count 与 matches 长度不一致")
    boot = json.loads((out / "data" / "v2_boot.json").read_text())
    if boot.get("partial") is not True:
        errs.append("v2_boot.json 缺 partial=true")
    if len(boot.get("matches") or []) > len(d2.get("matches") or []):
        errs.append("v2_boot.json 场次数超过全量")
    # 按日分块（候补⑥）：清单/分块/首屏包三处必须严丝合缝
    manp = out / "data" / "v2_days.json"
    if not manp.exists():
        errs.append("missing data/v2_days.json")
    else:
        man = json.loads(manp.read_text())
        want: dict[str, int] = {}
        for m in d2.get("matches") or []:
            want[m.get("d") or ""] = want.get(m.get("d") or "", 0) + 1
        got = {e["d"]: e["n"] for e in man.get("days") or []}
        if got != want:
            errs.append("v2_days.json 各日场次数与 v2.json 不一致")
        if man.get("total") != len(d2.get("matches") or []):
            errs.append("v2_days.json total 与 matches 长度不一致")
        for e in man.get("days") or []:
            p = out / "data" / DAY_DIR / ("%s.json" % e["d"])
            if not p.exists():
                errs.append("missing data/%s/%s.json" % (DAY_DIR, e["d"]))
                continue
            b = p.read_bytes()
            if sha12(b) != e["sha"]:
                errs.append("v2_day/%s.json sha 与清单不符" % e["d"])
            o = json.loads(b)
            if len(o.get("matches") or []) != e["n"]:
                errs.append("v2_day/%s.json 场次数不符" % e["d"])
        if [e["d"] for e in (boot.get("days") or [])] != [e["d"] for e in man.get("days") or []]:
            errs.append("v2_boot.json days 清单与 v2_days.json 不一致")
    # 串关回看：parlay_view 里出现过的每个**销售日**都要有对应文件
    #（sales_date = 12:00 分界归日；node.date 是票面开球日，凌晨场会落在次日，不能拿来当档名）
    pv = d2.get("parlay_view") or {}
    want = sorted({((n or {}).get("sales_date") or (n or {}).get("date"))
                   for n in (pv.get("ch") or {}).values()
                   if ((n or {}).get("sales_date") or (n or {}).get("date"))})
    for d in want:
        p = out / "data" / "parlay_hist" / ("%s.json" % d)
        if not p.exists():
            errs.append("missing data/parlay_hist/%s.json" % d)
            continue
        o = json.loads(p.read_text())
        if o.get("date") != d:
            errs.append("parlay_hist/%s.json date 字段不符" % d)
        if sorted((o.get("ch") or {}).keys()) != ["bd", "hg", "hk", "jz"]:
            errs.append("parlay_hist/%s.json ch 键不全" % d)
    for f in FRONT:
        txt = (out / f).read_text(errors="ignore")
        if "/data/data/com.termux" in txt or "/home/" in txt:
            errs.append("%s 含本机绝对路径" % f)
    return errs


def build(v2_path: Path, out: Path, today: str | None = None) -> dict:
    doc = json.loads(v2_path.read_text())
    if out.exists():
        shutil.rmtree(out)
    (out / "data").mkdir(parents=True, exist_ok=True)
    for f in FRONT:
        shutil.copyfile(ASSETS / f, out / f)
    raw = v2_path.read_bytes()
    (out / "data" / "v2.json").write_bytes(raw)
    days = build_days(doc)
    dd = out / "data" / DAY_DIR
    dd.mkdir(parents=True, exist_ok=True)
    for e in days:
        (dd / ("%s.json" % e["d"])).write_text(e["body"], encoding="utf-8")
    man = {"manifest": True, "total": sum(e["n"] for e in days),
           "days": [{"d": e["d"], "n": e["n"], "sha": e["sha"]} for e in days]}
    (out / "data" / "v2_days.json").write_text(dump(man), encoding="utf-8")
    bootd = build_boot(doc, today)
    bootd["days"] = man["days"]          # 清单塞进首屏包，省一次往返
    (out / "data" / "v2_boot.json").write_text(dump(bootd), encoding="utf-8")
    (out / "data" / "v2_stamp.json").write_text(
        dump({"v": sha12(raw)}), encoding="utf-8")
    hist = parlay_hist_files(doc.get("parlay_view"),
                             (doc.get("meta") or {}).get("generated"))
    hd = out / "data" / "parlay_hist"
    hd.mkdir(parents=True, exist_ok=True)
    for d, obj in hist.items():
        (hd / ("%s.json" % d)).write_text(dump(obj), encoding="utf-8")
    try:                                   # 诊断页（只读旁路），失败不影响主看板
        from publish import gen_eval_page
        ev = gen_eval_page.build(out)
    except Exception as exc:               # noqa: BLE001
        ev = {"eval_html": False, "reason": "%s: %s" % (type(exc).__name__, exc)}
    return {"out": str(out), "eval_page": ev,
            "count": (doc.get("meta") or {}).get("count"),
            "v2_sha": sha12(raw),
            "boot_count": len(json.loads((out / "data" / "v2_boot.json").read_text())["matches"]),
            "parlay_hist": sorted(hist),
            "files": sorted(str(p.relative_to(out)) for p in out.rglob("*") if p.is_file())}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--v2", default=str(V2_DEF))
    ap.add_argument("--out", default=str(OUT_DEF))
    ap.add_argument("--check", action="store_true")
    a = ap.parse_args(argv)

    v2 = Path(a.v2)
    if not v2.exists():
        print(json.dumps({"error": "缺 %s（先跑 publish/gen_v2.py）" % v2}, ensure_ascii=False))
        return 2
    info = build(v2, Path(a.out))
    errs = check(json.loads(v2.read_text()), Path(a.out))
    info["errors"], info["n_errors"] = errs[:10], len(errs)
    print(json.dumps(info, ensure_ascii=False))
    return 1 if (a.check and errs) else 0


if __name__ == "__main__":
    sys.exit(main())
