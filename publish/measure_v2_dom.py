#!/usr/bin/env python3
"""measure_v2_dom.py —— 看板 v2 DOM 全量体检（只读，不写仓库；产物落 ~/tb/）。

查三件事（用户 2026-12-21 定的显示项验收）：
  ① 无横向溢出：documentElement.scrollWidth 不得大于 innerWidth；卡片内容不得被裁
     （容差 8px，只放过旋转圆章的外接矩形透明角）；
  ② 队名截断：.side b 出现 scrollWidth > clientWidth+1 记一次 ellipsis（省略号兜底），
     多行（line-clamp 撑开）另计；
  ③ 移动端断点：<720px 卡片网格必须单列（getComputedStyle(grid).gridTemplateColumns 段数=1）。

用法：
  python3 publish/measure_v2_dom.py                 # 手机 390 全量（6 tab × 全部日期）+ 820/1440 当日
  python3 publish/measure_v2_dom.py --sizes 390 --dates 7
  python3 publish/measure_v2_dom.py --out ~/tb/m.json --keep   # keep=保留 chromium profile

退出码：0 全部通过；1 有任一项不过（溢出 / 移动端非单列）；2 环境问题（起不来服务/chromium）。
"""
import argparse
import functools
import http.server
import json
import os
import socket
import subprocess
import sys
import threading
import time
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT_DEF = os.path.join(os.path.dirname(HERE), "dist", "pages")
TABS = ["ov", "bd", "hg", "jz", "hk", "tg", "par"]


def free_port():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    p = s.getsockname()[1]
    s.close()
    return p


class Quiet(http.server.SimpleHTTPRequestHandler):
    def log_message(self, *a):
        pass


def serve(root, port):
    h = functools.partial(Quiet, directory=root)
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", port), h)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv


def wait_ws(port, tries=80):
    for _ in range(tries):
        try:
            d = json.load(urllib.request.urlopen("http://127.0.0.1:%d/json" % port, timeout=1))
            for t in d:
                if t.get("type") == "page" and t.get("webSocketDebuggerUrl"):
                    return t["webSocketDebuggerUrl"]
        except Exception:
            pass
        time.sleep(0.4)
    raise SystemExit("measure_v2_dom: 取不到 chromium 调试端口")


PROBE_JS = r"""
(async () => {
  const ch = %s, d = %s;
  try { if (d !== 'all' && ST.ensureDay) await ST.ensureDay(d); } catch (e) {}
  ST.ch = ch; ST.date = d;
  render();
  await new Promise(r => setTimeout(r, 140));
  const vw = window.innerWidth;
  const grid = document.querySelector('#grid');
  const cols = grid ? getComputedStyle(grid).gridTemplateColumns.split(' ').filter(Boolean).length : 0;
  const cards = [...document.querySelectorAll('.card')];
  const bs = [...document.querySelectorAll('.side b')];
  const ell = [], multi = [];
  for (const b of bs) {
    const rc = b.getBoundingClientRect();
    const lh = parseFloat(getComputedStyle(b).lineHeight) || 16;
    const lines = Math.round(rc.height / lh);
    if (b.scrollWidth > b.clientWidth + 1) ell.push(b.textContent.trim());
    if (lines > 1) multi.push(b.textContent.trim() + ' ×' + lines);
  }
  const overflow = [];
  let cardSelf = 0;
  // 卡片内容自裁：只算「文档流里的内容」跑到卡右边界外。
  // position:absolute 的装饰件（命中/未中圆章，rotate(-13deg)、pointer-events:none）外接矩形
  // 会比圆形实到轮廓大出几px 透明角，不算内容被裁。
  const flowOver = (c) => {
    const cr = c.getBoundingClientRect();
    let bad = 0;
    for (const el of c.querySelectorAll('*')) {
      const rc = el.getBoundingClientRect();
      if (rc.width <= 0 || rc.right <= cr.right + 1) continue;
      let abs = false;
      for (let p = el; p && p !== c; p = p.parentElement) {
        if (getComputedStyle(p).position === 'absolute') { abs = true; break; }
      }
      if (!abs) bad++;
    }
    return bad;
  };
  for (const c of cards) if (flowOver(c)) cardSelf++;
  const inScroller = (el) => {
    // 横向滚动容器（tab 条 .chips / 日期轨）里的元素超宽属设计，不算溢出
    for (let p = el.parentElement; p; p = p.parentElement) {
      const ox = getComputedStyle(p).overflowX;
      if (ox === 'auto' || ox === 'scroll') return true;
    }
    return false;
  };
  for (const el of document.querySelectorAll('body *')) {
    const rc = el.getBoundingClientRect();
    if (rc.width > 0 && rc.right > vw + 1 && !inScroller(el)) {
      overflow.push((el.tagName.toLowerCase() + '.' + (el.className || '')).slice(0, 60) +
                    ' right=' + Math.round(rc.right) + ' «' + (el.textContent || '').trim().slice(0, 18) + '»');
      if (overflow.length >= 6) break;
    }
  }
  return JSON.stringify({
    n: cards.length, cols: cols, vw: vw,
    docw: document.documentElement.scrollWidth,
    bodyw: document.body.scrollWidth,
    ell: ell.length, ellSample: ell.slice(0, 5),
    multi: multi.length, multiSample: multi.slice(0, 5),
    cardSelf: cardSelf, overflow: overflow,
    names: bs.length
  });
})()
"""


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--root", default=ROOT_DEF)
    ap.add_argument("--sizes", default="390,820,1440")
    ap.add_argument("--dates", type=int, default=0, help="0=全部日期（仅手机宽度全量）")
    ap.add_argument("--tabs", default=",".join(TABS))
    ap.add_argument("--out", default=os.path.expanduser("~/tb/measure_v2_dom.json"))
    ap.add_argument("--profile", default=os.path.expanduser("~/tbprom_dom"))
    ap.add_argument("--port", type=int, default=0)
    ap.add_argument("--keep", action="store_true")
    a = ap.parse_args(argv)

    root = os.path.expanduser(a.root)
    if not os.path.isfile(os.path.join(root, "v2.html")):
        raise SystemExit("measure_v2_dom: 找不到 %s/v2.html" % root)
    lport, dport = a.port or free_port(), free_port()
    serve(root, lport)

    try:
        from websocket import create_connection
    except Exception:
        raise SystemExit("measure_v2_dom: 缺 websocket-client（pip install websocket-client）")

    proc = subprocess.Popen(
        ["chromium-browser", "--headless=new", "--no-sandbox", "--disable-gpu",
         "--remote-debugging-port=%d" % dport, "--remote-allow-origins=*",
         "--window-size=390,844", "--user-data-dir=" + os.path.expanduser(a.profile), "about:blank"],
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

    fails, rows = [], []
    try:
        ws = create_connection(wait_ws(dport), timeout=120)
        cnt = [0]

        def cmd(method, params=None, await_promise=False):
            cnt[0] += 1
            ws.send(json.dumps({"id": cnt[0], "method": method, "params": params or {}}))
            while True:
                r = json.loads(ws.recv())
                if r.get("id") == cnt[0]:
                    if "error" in r:
                        raise RuntimeError(r["error"])
                    return r.get("result", {})

        cmd("Page.enable")
        cmd("Network.enable")
        cmd("Network.setCacheDisabled", {"cacheDisabled": True})
        tabs = [t for t in a.tabs.split(",") if t]
        sizes = [int(x) for x in a.sizes.split(",") if x]

        for size in sizes:
            mobile = size < 720
            cmd("Emulation.setDeviceMetricsOverride",
                {"width": size, "height": 900, "deviceScaleFactor": 2, "mobile": mobile})
            cmd("Page.navigate", {"url": "http://127.0.0.1:%d/v2.html" % lport})
            # 等 boot 完成（ST.data 有 matches 且至少一张卡）
            ready = False
            for _ in range(60):
                time.sleep(0.5)
                r = cmd("Runtime.evaluate", {"expression":
                        "JSON.stringify({m: (typeof ST !== 'undefined') && !!Object.keys((ST.data&&ST.data.matches)||{}).length,"
                        " c: document.querySelectorAll('.card').length})", "returnByValue": True})
                v = json.loads(r["result"]["value"])
                if v["m"] and v["c"]:
                    ready = True
                    break
            if not ready:
                fails.append("size=%d boot 未完成（无卡片）" % size)
                continue
            dates = json.loads(cmd("Runtime.evaluate", {"expression":
                "JSON.stringify(((ST.data&&ST.data.days)||[]).map(x=>x.d))",
                "returnByValue": True})["result"]["value"])
            if not dates:
                fails.append("size=%d 取不到 days 清单" % size)
                continue
            if a.dates and len(dates) > a.dates:
                dates = dates[-a.dates:]
            if not (mobile or size == sizes[0]):
                dates = dates[-1:]   # 非手机宽度只验当日，省时间

            for d in dates:
                for ch in tabs:
                    expr = PROBE_JS % (json.dumps(ch), json.dumps(d))
                    r = cmd("Runtime.evaluate", {"expression": expr, "returnByValue": True,
                                                 "awaitPromise": True})
                    try:
                        v = json.loads(r["result"]["value"])
                    except Exception:
                        fails.append("%d/%s/%s 取值失败" % (size, ch, d))
                        continue
                    v.update({"size": size, "ch": ch, "d": d})
                    rows.append(v)
                    tag = "%d/%s/%s" % (size, ch, d)
                    # 跑到视口外的元素只有页面真的能横向滚动时才算故障；docw 没超就说明被
                    # overflow-x 裁住了——典型是收起的抽屉 aside.drawer（off-canvas 设计），不报。
                    if v["docw"] > v["vw"] + 1:
                        fails.append("横向溢出 %s docw=%s vw=%s %s" % (tag, v["docw"], v["vw"],
                                                                     v["overflow"][:2]))
                    if mobile and v["cols"] > 1:
                        fails.append("移动端非单列 %s cols=%d" % (tag, v["cols"]))
                    if v["cardSelf"]:
                        fails.append("卡片自溢 %s x%d" % (tag, v["cardSelf"]))
        ws.close()
    finally:
        proc.terminate()
        if not a.keep:
            subprocess.run(["rm", "-rf", os.path.expanduser(a.profile)], stderr=subprocess.DEVNULL)

    # 汇总（ellipsis/多行只统计不判失败：省略号是兜底，属正常显示）
    agg = {}
    for r in rows:
        k = r["size"]
        g = agg.setdefault(k, {"cases": 0, "cards": 0, "names": 0, "ell": 0, "multi": 0,
                               "maxdocw": 0, "vw": r["vw"], "cols": set()})
        g["cases"] += 1
        g["cards"] += r["n"]
        g["names"] += r["names"]
        g["ell"] += r["ell"]
        g["multi"] += r["multi"]
        g["maxdocw"] = max(g["maxdocw"], r["docw"])
        g["cols"].add(r["cols"])
    summ = {k: {**v, "cols": sorted(v["cols"])} for k, v in agg.items()}
    out = {"root": root, "tabs": a.tabs, "cases": len(rows), "summary": summ,
           "failures": fails, "rows": rows}
    p = os.path.expanduser(a.out)
    os.makedirs(os.path.dirname(p), exist_ok=True)
    with open(p, "w") as f:
        json.dump(out, f, ensure_ascii=False)
    print(json.dumps({"cases": len(rows), "summary": summ, "fail_count": len(fails),
                      "fail_sample": fails[:5], "out": p}, ensure_ascii=False))
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(main())
