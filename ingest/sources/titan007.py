"""ingest/sources/titan007.py — titan007 欧赔快照源（已可用）。

欧赔：GET http://1x2d.titan007.com/{sid}.js  →  "var game=Array("主胜,平,客胜",...);"
盘口/亚盘与凯利在别的端点，逐个补；缺的源请走 legacy_bridge 或留 NotImplementedError。

统一返回 payload:
  {"source":"titan007","sid":"3013698","fetched_at":..,"raw":...,"odds_1x2":[w,d,l]}
"""
from __future__ import annotations

import re
import time
import urllib.request

UA = "Mozilla/5.0 (Linux; Android 13) AppleWebKit/537.36 Chrome/120 Mobile Safari/537.36"
ENDPOINT = "http://1x2d.titan007.com/{sid}.js"


def _get(url, timeout=20):
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Referer": "http://1x2.titan007.com/"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        raw = r.read()
    for enc in ("gb18030", "utf-8"):
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            continue
    return raw.decode("utf-8", "ignore")


def fetch_odds_1x2(sid) -> dict:
    txt = _get(ENDPOINT.format(sid=sid))
    m = re.search(r'game=Array\("([^"]+)"', txt)
    vals = []
    if m:
        for part in m.group(1).split("|"):
            seg = part.split(",")
            if len(seg) >= 3:
                try:
                    vals.append([float(seg[0]), float(seg[1]), float(seg[2])])
                except ValueError:
                    continue
    return {"source": "titan007", "sid": str(sid), "fetched_at": time.strftime("%Y-%m-%d %H:%M:%S"),
            "raw": txt[:4000], "odds_1x2": vals[-1] if vals else None, "n_rows": len(vals)}


SOURCES = {
    "titan007_odds": "ok: fetch_odds_1x2",
    "hkjc": "ok: ingest.sources.hkjc (titan007 1x2d cid=432，含开盘+当前)",
    "odds500": "ok: ingest.sources.odds500 (500 亚盘，按 date+竞彩编号对齐)",
    "beidan": "ok: ingest.sources.beidan500 (500 bjdc 让球胜平负+胜负过关，按期号+场次编号对齐)",
    "zqdc": "ok: ingest.sources.zqdc (titan007 bfdata_ut.js 赛程/北单期号/竞彩编号/比分 + 1x2d 平博欧赔)",
    "form": "ok: ingest.align.form (近5场 gd/pts 由本仓已完赛事实内算，不外取；严格早于该场日)",
    "injury_lineup": "ok: ingest.sources.livedetail (live.titan007 detail 页首发阵容段)",
    "xg": "ok: ingest.sources.livedetail (同页 techCountAll 表，xg 代理=近3/近10 进失球均值)",
    # ── deprecated（不删，写清复活条件）──────────────────────────────────────
    "nowscore": ("deprecated: 原任务书里列作『伤停/阵容/比分』的候选源，旧系统从未实现解析。"
                 "复活条件: 出现只有 nowscore 才有的字段（如伤停名单/停赛表），且 titan007 "
                 "detail 页(livedetail)与 bfdata_ut.js(zqdc) 都没有时，才新写 ingest/sources/nowscore.py。"),
    "legacy_bridge": ("deprecated(存量历史): 只读旧仓 results.json/bjdc_pool/jingcai_onsale，"
                      "仅用于把 154 天历史事实迁进新仓。日更一律走 zqdc+odds500+beidan500+livedetail。"
                      "复活条件: 需要重放 2026-12-17 之前的存量日期做回测/对账时。"),
}
