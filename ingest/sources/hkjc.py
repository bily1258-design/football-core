"""ingest/sources/hkjc.py — HKJC(香港马会) 1x2 真联网源。

端点：GET https://1x2d.titan007.com/{sid}.js?r=007<ts>
      响应里 var game=Array("cid|...|name|open_w|open_d|open_l|...|curr_w|curr_d|curr_l|...", ...)
      每个字符串是一家公司的完整报价（升/平/跌盘都在这行），cid 432 = 香港马会，177 = 平博。
      同一响应带 MatchTime（UTC），换算成中国时间 +08:00。

与 titan007.py 的分工：那边只取 `Array(...)` 首个聚合行（市场均值）；这里按 cid 取具体公司，
hk 频道要用的是 HKJC 自己那一家，不是均值。

统一返回 payload:
  {"source":"titan007:hkjc","fid":"3041236","fetched_at":..,
   "hk":{"open":[w,d,l],"odds":[w,d,l],"name":"香港马会"},
   "pin":{...} 或 None, "match_time":"YYYY-MM-DD HH:MM"}
"""
from __future__ import annotations

import re
import time
import urllib.request
from concurrent.futures import ThreadPoolExecutor, as_completed

UA = ("Mozilla/5.0 (Linux; Android 13) AppleWebKit/537.36 (KHTML, like Gecko) "
      "Chrome/120.0.6099.230 Mobile Safari/537.36")
ENDPOINT = "https://1x2d.titan007.com/{sid}.js?r=007{ts}"
CID_HKJC = "432"
CID_PINNACLE = "177"


def _f(x):
    try:
        return float(x)
    except (TypeError, ValueError):
        return None


def _get(url, timeout=15, retries=2):
    last = None
    for i in range(retries + 1):
        try:
            req = urllib.request.Request(url, headers={
                "User-Agent": UA,
                "Referer": "https://1x2.titan007.com/",
            })
            with urllib.request.urlopen(req, timeout=timeout) as r:
                raw = r.read()
            return raw.decode("utf-8-sig", "ignore")
        except Exception as e:            # 网络抖动重试，最终仍失败就抛给调用方记 anomalies
            last = e
            if i < retries:
                time.sleep(1.2 * (i + 1))
    raise last


def parse_companies(text):
    """1x2d 响应 → {cid: {name, open:[w,d,l], odds:[w,d,l]}}"""
    m = re.search(r"var game=Array\(([\s\S]*?)\);", text)
    if not m:
        return {}
    out = {}
    for entry in re.findall(r'"([^"]*)"', m.group(1)):
        f = entry.split("|")
        if len(f) < 13:
            continue
        o = _f(f[3]), _f(f[4]), _f(f[5])
        c = _f(f[10]), _f(f[11]), _f(f[12])
        if None in c:
            continue
        out[f[0]] = {"name": f[2], "open": list(o), "odds": list(c)}
    return out


def market_avg(text):
    """全公司当前赔率均值（= 市场共识收盘价），CLV 快照用它当「市场隐含」基准。
    无聚合行时按公司等权平均，去重同名公司自然被 cid 键收拢。"""
    comp = parse_companies(text)
    vals = [c["odds"] for c in comp.values() if all(x and x > 1.0 for x in c["odds"])]
    if len(vals) < 3:
        return None
    n = len(vals)
    return [round(sum(v[i] for v in vals) / n, 3) for i in range(3)]


def _match_time(text):
    """MatchTime="2026,12-1,16,16,00,00" → '2026-12-16 24:00+8'：原始是 UTC，
    第二段形如 '07-1'（'-1' 是固定后缀）取 '-' 前为月，转中国时间。"""
    m = re.search(r'MatchTime="([^"]*)"', text)
    if not m:
        return ""
    p = m.group(1).split(",")
    if len(p) < 6:
        return ""
    try:
        from datetime import datetime, timedelta, timezone
        utc = datetime.strptime(
            f"{int(p[0]):04d}-{int(p[1].split('-')[0]):02d}-{int(p[2]):02d} "
            f"{int(p[3]):02d}:{int(p[4]):02d}", "%Y-%m-%d %H:%M").replace(tzinfo=timezone.utc)
        return utc.astimezone(timezone(timedelta(hours=8))).strftime("%Y-%m-%d %H:%M")
    except (ValueError, IndexError):
        return ""


def fetch_sid(sid) -> dict:
    txt = _get(ENDPOINT.format(sid=sid, ts=int(time.time() * 1000)))
    comp = parse_companies(txt)
    hk = comp.get(CID_HKJC)
    pin = comp.get(CID_PINNACLE)
    return {
        "source": "titan007:hkjc", "fid": str(sid),
        "fetched_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "hk": hk or None, "pin": pin or None,
        "market": market_avg(txt),
        "match_time": _match_time(txt),
        "n_companies": len(comp),
    }


def fetch_many(sids, workers=6, delay=0.0):
    """并发抓一批 sid；单场失败只记 err，不炸整批。"""
    rows, errs = [], {}
    with ThreadPoolExecutor(max_workers=workers) as ex:
        futs = {ex.submit(fetch_sid, s): str(s) for s in sids}
        for fu in as_completed(futs):
            sid = futs[fu]
            try:
                rows.append(fu.result())
            except Exception as e:
                errs[sid] = f"{type(e).__name__}: {e}"
            if delay:
                time.sleep(delay)
    return rows, errs


def attach_hkjc(facts, rows):
    """把 HKJC 报价挂到 facts：fid == titan sid，故直接按 fid 对齐。

    只补缺不覆写已有 markets['hk']；返回统计（含 conflict 只计数）。
    """
    by_fid = {str(r.get("fid")): r for r in rows if r.get("hk")}
    filled = conflict = matched = 0
    for f in facts:
        r = by_fid.get(str(f.get("fid")))
        if not r:
            continue
        matched += 1
        mk = f.setdefault("markets", {})
        new = {"odds": r["hk"]["odds"], "open": r["hk"]["open"], "src": "titan007_hkjc"}
        old = mk.get("hk")
        if old and old.get("odds") and old["odds"] != new["odds"]:
            conflict += 1
            continue
        if not old:
            mk["hk"] = new
            filled += 1
    return {"rows": len(rows), "facts": len(facts), "matched": matched,
            "filled": filled, "conflict": conflict,
            "missed": len(facts) - matched}


SOURCES = {
    "hkjc": "ok: ingest.sources.hkjc.fetch_many/attach_hkjc (titan007 1x2d cid=432)",
    "pinnacle": "ok: 同上 cid=177（同一次请求顺带返回）",
}

if __name__ == "__main__":
    import argparse
    import glob
    import json

    ap = argparse.ArgumentParser()
    ap.add_argument("--date", default="", help="只抓某日快照 YYYY-MM-DD")
    ap.add_argument("--limit", type=int, default=0)
    ap.add_argument("--out", default="")
    a = ap.parse_args()

    files = sorted(glob.glob("ingest/snapshots/matches_*.json"))
    if a.date:
        files = [p for p in files if a.date.replace("-", "") in p]
    facts = []
    for p in files:
        d = json.load(open(p, encoding="utf-8"))
        facts.extend(d.get("facts") or d if isinstance(d, dict) else d)
    if a.limit:
        facts = facts[: a.limit]
    rows, errs = fetch_many([f.get("fid") for f in facts if f.get("fid")], workers=6)
    st = attach_hkjc(facts, rows)
    print(f"HKJC 源: facts={st['facts']} 抓到={st['rows']} 有HKJC={len([r for r in rows if r.get('hk')])} "
          f"对齐={st['matched']} 补缺={st['filled']} 冲突={st['conflict']} 未匹配={st['missed']} 失败={len(errs)}")
    if a.out:
        json.dump({"rows": rows, "errors": errs, "stats": st}, open(a.out, "w", encoding="utf-8"),
                  ensure_ascii=False)
        print("已落盘:", a.out)
