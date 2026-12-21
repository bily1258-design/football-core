#!/usr/bin/env python3
"""evaluate 旁路诊断页：把 evaluate/offline/offline.json 渲染成静态 eval.html。

只读：本模块只写 dist/pages/eval.html（线上诊断页），**不碰 config、不改判定、不出单**。
页面数据全部内联（无 fetch、无 ?v= 缓存问题），口径逐字来自 offline.json：
ECE 幅度（value/threshold）+ cal 方向（gap = mean_p - hit）+ 跨日 gap 序列。

用法：
    python3 publish/gen_eval_page.py            # 单独重生 dist/pages/eval.html
    （gen_pages.build() 也会顺带调用它，线上出口仍是 dist/pages/）
"""
from __future__ import annotations

import argparse
import hashlib
import html
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

OFF = ROOT / "evaluate" / "offline" / "offline.json"
OUT_DEF = ROOT / "dist" / "pages"
CHS = ("hk", "tg", "hg", "bd", "jz")
CN = {"hk": "港彩 HKJC", "tg": "体育 TG", "hg": "盘口 HG", "bd": "北单 BD", "jz": "竞足 JZ"}

BADGE = {"ok": ("ok", "正常"), "breach": ("bad", "超阈"), "warn": ("warn", "只报 warn"),
         "insufficient_data": ("dim", "样本不足")}

CSS = """
:root{--bg:#f4f6f9;--card:#fff;--ink:#1a2332;--dim:#6b7684;--line:#e3e8ef;
      --ok:#1f7a4d;--bad:#c0392b;--warn:#b26a00}
*{box-sizing:border-box}
body{margin:0;padding:14px 12px 40px;background:var(--bg);color:var(--ink);
     font:14px/1.55 -apple-system,BlinkMacSystemFont,"PingFang SC","Noto Sans SC",sans-serif}
h1{font-size:17px;margin:2px 0 4px}
h2{font-size:15px;margin:18px 0 8px}
.sub{color:var(--dim);font-size:12.5px}
.card{background:var(--card);border:1px solid var(--line);border-radius:12px;padding:12px;margin:10px 0}
table{width:100%;border-collapse:collapse;font-size:13px}
th,td{padding:7px 6px;border-bottom:1px solid var(--line);text-align:right;white-space:nowrap}
th:first-child,td:first-child{text-align:left}
th{background:#fafbfd;color:var(--dim);font-weight:600;font-size:12px}
.badge{display:inline-block;padding:1px 7px;border-radius:999px;font-size:11.5px;font-weight:600}
.badge.ok{background:#e6f5ec;color:var(--ok)}
.badge.bad{background:#fdecea;color:var(--bad)}
.badge.warn{background:#fff4e0;color:var(--warn)}
.badge.dim{background:#eef1f5;color:var(--dim)}
.over{color:var(--bad)}
.under{color:var(--ok)}
.note{color:var(--dim);font-size:12px;margin-top:8px}
.series{display:flex;align-items:center;gap:8px;margin:6px 0}
.series .v{font-variant-numeric:tabular-nums;font-size:12.5px;color:var(--dim)}
.wrapt{overflow-x:auto}
"""


def _fmt_pp(x) -> str:
    return "—" if x is None else "%+.1fpp" % (x * 100.0)


def _fmt(x, n=4) -> str:
    return "—" if x is None else ("%.*f" % (n, x))


def _badge(verdict: str | None) -> str:
    cls, txt = BADGE.get(verdict or "", ("dim", verdict or "—"))
    return '<span class="badge %s">%s</span>' % (cls, html.escape(txt))


def _spark(series: list) -> str:
    """cal_trend 的 gap 序列 → 内联 SVG 折线（0 轴居中，只画点与连线，不插值）。"""
    ys = [float(p[1]) for p in series]
    if len(ys) < 2:
        return ""
    w, h, pad = 120, 30, 4
    lo, hi = min(ys + [0.0]), max(ys + [0.0])
    span = (hi - lo) or 1.0
    pts = []
    for i, y in enumerate(ys):
        x = pad + (w - 2 * pad) * i / (len(ys) - 1)
        yy = h - pad - (h - 2 * pad) * (y - lo) / span
        pts.append("%.1f,%.1f" % (x, yy))
    zero = h - pad - (h - 2 * pad) * (0.0 - lo) / span
    return ('<svg width="%d" height="%d" viewBox="0 0 %d %d">'
            '<line x1="0" y1="%.1f" x2="%d" y2="%.1f" stroke="#dfe5ec" stroke-width="1"/>'
            '<polyline fill="none" stroke="#2a6fb5" stroke-width="1.6" points="%s"/></svg>'
            % (w, h, w, h, zero, w, zero, " ".join(pts)))


def _v_of(doc: dict) -> str:
    """内容指纹：offline.json 规范序列化的 sha256[:8]（同口径写进 eval.json 与页面）。"""
    blob = json.dumps(doc, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()[:8]


def build_payload(doc: dict) -> dict:
    """data/eval.json：页面同一份口径的机读载荷（不含时间戳，便于日间 diff）。"""
    by = {}
    for v in (doc.get("verdicts") or []):
        by.setdefault(v.get("channel"), {})[v.get("rule")] = v
    ct = doc.get("cal_trend") or {}
    ctc = ct.get("channels") or {}
    chans = {}
    for ch in CHS:
        r = by.get(ch) or {}
        ece = r.get("ece") or {}
        chans[ch] = {"ece": ece.get("value"), "gap": ece.get("gap"), "bias": ece.get("bias"),
                     "n": ece.get("n"), "verdict": ece.get("verdict"),
                     "star_monotone": (r.get("star_monotone") or {}).get("verdict"),
                     "clv_neg_windows": (r.get("clv_neg_windows") or {}).get("verdict"),
                     "thr_dispersion": (r.get("thr_dispersion") or {}).get("verdict")}
    return {"v": _v_of(doc), "date": doc.get("date"), "status": doc.get("status"),
            "action": doc.get("action"), "auto_apply": bool(doc.get("auto_apply")),
            "breaches": doc.get("breaches") or [],
            "channels": chans,
            "cal_trend": {"min_days": ct.get("min_days"),
                          "channels": {ch: {k: (ctc.get(ch) or {}).get(k)
                                            for k in ("n_days", "ready", "delta", "mean_gap",
                                                      "gap_first", "gap_last")}
                                       for ch in ctc}},
            "cal_readiness": doc.get("cal_readiness"),
            "prob_hist_days": doc.get("prob_hist_days"),
            "thresholds": doc.get("thresholds")}


def build_html(doc: dict) -> str:
    """offline.json → 单页 HTML（数据内联，移动端优先）。"""
    by = {}
    for v in (doc.get("verdicts") or []):
        by.setdefault(v.get("channel"), {})[v.get("rule")] = v
    ct = doc.get("cal_trend") or {}
    ctc = ct.get("channels") or {}
    th = doc.get("thresholds") or {}

    rows = []
    for ch in CHS:
        r = by.get(ch) or {}
        ece = r.get("ece") or {}
        mono = r.get("star_monotone") or {}
        clv = r.get("clv_neg_windows") or {}
        disp = r.get("thr_dispersion") or {}
        bias = ece.get("bias") or "flat"
        stars = "".join("★%d" % s for s in (mono.get("assessed") or []))
        rows.append(
            "<tr><td>" + html.escape(CN.get(ch, ch)) + "</td>"
            + "<td>" + _fmt(ece.get("value")) + "<br>" + _badge(ece.get("verdict")) + "</td>"
            + "<td class='" + bias + "'>" + ("—" if bias == "flat" else bias) + "</td>"
            + "<td>" + _fmt_pp(ece.get("gap"))
            + " <span class='sub'>(n=" + str(ece.get("n", "—")) + ")</span></td>"
            + "<td>" + _badge(mono.get("verdict"))
            + (" <span class='sub'>" + stars + "</span>" if stars else "") + "</td>"
            + "<td>" + _badge(clv.get("verdict")) + "</td>"
            + "<td>" + _badge(disp.get("verdict")) + "</td></tr>")

    ser = []
    for ch in CHS:
        c = ctc.get(ch)
        if not c:
            continue
        ready = c.get("ready")
        ser.append(
            "<div class='series'><div style='width:88px'>%s</div>%s"
            "<div class='v'>%s → %s · Δ%s · %d 天 %s</div></div>"
            % (html.escape(CN.get(ch, ch)), _spark(c.get("series") or []),
               _fmt_pp(c.get("gap_first")), _fmt_pp(c.get("gap_last")),
               _fmt_pp(c.get("delta")), int(c.get("n_days") or 0),
               ('<span class="badge ok">可判</span>' if ready
                else '<span class="badge dim">积累中</span>')))

    tpl = """<!DOCTYPE html>
<html lang="zh-CN"><head><meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>AI+ Core 足球 · 评估旁路诊断</title>
<style>@@CSS@@</style></head><body>
<h1>AI+ Core 足球 · 评估旁路诊断</h1>
<div class="sub">只读旁路（evaluate）：不改生产配置、不出单、不改判定。数据日 @@DATE@@ · 窗口 @@WIN@@ · v=@@V@@</div>
<div class="card">
  <div><span class="badge @@SCLS@@">@@STATUS@@</span>
  <span class="sub"> auto_apply=@@AUTO@@ · history_windows=@@HW@@</span></div>
  <div class="sub" style="margin-top:4px">建议动作：<b>@@ACTION@@</b>（只报警，不停频道；要停需人改 config/channels.yaml）</div>
  <div class="note">@@RULE@@</div>
</div>
<h2>① 概率校准 ECE（幅度 + 方向）</h2>
<div class="card wrapt"><table>
<thead><tr><th>频道</th><th>ECE<br>值/判定</th><th>方向</th><th>gap<br>mean_p−hit</th>
<th>★单调</th><th>CLV 连负</th><th>前向离散</th></tr></thead>
<tbody>@@ROWS@@</tbody></table>
<div class="note">ECE 阈值 @@ECEMAX@@，样本下限 @@ECEMIN@@ 场；gap&gt;0 为过自信(over)、&lt;0 为不足(under)。</div></div>
<h2>② cal 跨日趋势（gap 逐日序列）</h2>
<div class="card">@@SER@@
<div class="note">日档只写一次、不可变；不足 @@MINDAYS@@ 天如实标「积累中」并判为样本不足，不外推。</div></div>
<div class="note" style="margin-top:16px">
本页只是诊断口径：breach 只进 breaches/action（would_pause:…），
生产 prob、阈值、频道开关均不动 —— 是否下线由人确认后改 config/channels.yaml。
</div>
</body></html>"""
    rep = {
        "@@CSS@@": CSS,
        "@@DATE@@": html.escape(str(doc.get("date") or "—")),
        "@@WIN@@": html.escape(str(doc.get("window") or "—")),
        "@@SCLS@@": "bad" if doc.get("status") == "breach" else "ok",
        "@@STATUS@@": html.escape(str(doc.get("status") or "—")),
        "@@AUTO@@": "true" if doc.get("auto_apply") else "false",
        "@@ACTION@@": html.escape(str(doc.get("action") or "—")),
        "@@HW@@": html.escape(str(doc.get("history_windows"))),
        "@@RULE@@": html.escape(str(doc.get("rule") or "")[:400]),
        "@@ROWS@@": "".join(rows),
        "@@ECEMAX@@": html.escape(str(th.get("ece_max", 0.06))),
        "@@ECEMIN@@": html.escape(str(th.get("ece_min_n", 200))),
        "@@SER@@": "".join(ser) or "<div class='sub'>暂无 cal 日档</div>",
        "@@MINDAYS@@": str(int(ct.get("min_days") or 3)),
        "@@V@@": html.escape(_v_of(doc)),
    }
    for k, v in rep.items():
        tpl = tpl.replace(k, v)
    return tpl


def build(out: Path) -> dict:
    """写 <out>/eval.html；offline.json 缺失时静默跳过（诊断页不影响主看板发布）。"""
    if not OFF.exists():
        return {"eval_html": False, "reason": "缺 evaluate/offline/offline.json"}
    doc = json.loads(OFF.read_text(encoding="utf-8"))
    p = out / "eval.html"
    p.write_text(build_html(doc), encoding="utf-8")
    # 机读载荷 + 版本戳：dist/pages/data/eval.json（唯一出口，Pages 整站发布）
    pay = build_payload(doc)
    jp = out / "data" / "eval.json"
    jp.parent.mkdir(parents=True, exist_ok=True)
    jp.write_text(json.dumps(pay, ensure_ascii=False, sort_keys=True, indent=1), encoding="utf-8")
    return {"eval_html": True, "bytes": p.stat().st_size, "date": doc.get("date"),
            "action": doc.get("action"), "auto_apply": doc.get("auto_apply"),
            "v": pay["v"], "eval_json_bytes": jp.stat().st_size}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default=str(OUT_DEF))
    a = ap.parse_args(argv)
    info = build(Path(a.out))
    print(json.dumps(info, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
