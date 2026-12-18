"""500 完场页 → 历史日场次列表 + 比分 + 平均欧赔（真联网，历史日唯一完整源）。

为什么不用 titan007 完场页（overpage.py）：它给 titan fid + 亚让盘，但**没有欧赔**，
而 1x2d 对已完赛场次返 0 行（titan 只保留在售赔率）。历史回测要 EV 就必须有欧赔，
500 的 ouzhi 页对已完赛场次仍给「平均初盘 / 平均即时」（44 家公司均值）。
两源 fid 空间不同（500 fid vs titan sid），队名写法差异大（归一化后 301 场只配上 57 场，
比分一致 17），所以**不做跨源对齐**：历史日统一用 500 fid 空间，overpage 降级为兜底。

复活条件（overpage）：500 完场页改版/下线，或需要 titan fid 的亚让盘历史。
"""
import gzip
import re
import time
import urllib.request
from concurrent.futures import ThreadPoolExecutor

WC_PAGE = "https://live.500.com/wanchang.php?e={date}"
OUZHI = "https://odds.500.com/fenxi/ouzhi-{fid}.shtml"
YAZHI = "https://odds.500.com/fenxi/yazhi-{fid}.shtml"
UA = {"User-Agent": "Mozilla/5.0 (Linux; Android 13) AppleWebKit/537.36",
      "Accept-Encoding": "gzip", "Referer": "https://live.500.com/"}


def _get(url, timeout=25):
    req = urllib.request.Request(url, headers=UA)
    d = urllib.request.urlopen(req, timeout=timeout).read()
    if d[:2] == b"\x1f\x8b":
        d = gzip.decompress(d)
    return d.decode("gb2312", "ignore")


def fetch_done(date):
    """该日已完赛列表 → [{fid, league, round, time, home, away, score, hdp}]。

    fid 是 500 的 fixture id（与 titan sid 不同空间）。time 只给 HH:MM（页面写 '12-14 20:00'）。
    """
    return parse_done(_get(WC_PAGE.format(date=date)), date)


def parse_done(h, date):
    """纯解析（离线可测）。"""
    out = []
    for tr in re.findall(r"<tr[^>]*>.*?</tr>", h, re.S):
        m = re.search(r"fid=(\d+)", tr)
        if not m:
            continue
        gy = re.search(r'gy="([^"]*)"', tr)
        tm = re.search(r">(\d{2})-(\d{2}) (\d{2}:\d{2})<", tr)
        rnd = re.search(r'<td align="center">([^<>]*(?:轮|组|阶段)[^<>]*)</td>', tr)
        hm = re.search(r'class="mainName">([^<]*)<', tr)
        aw = re.search(r'class="clientName">([^<]*)<', tr)
        sc = re.search(r'class="red">(\d+)\s*-\s*(\d+)<', tr)
        hd = re.search(r'class="fhuise">([^<]*)<', tr)
        hdp = hd.group(1).strip() if hd and re.search(r"球|平|受", hd.group(1)) else ""
        out.append({
            "fid": m.group(1),
            "league": (gy.group(1).split(",")[0] if gy else "").strip(),
            "round": (rnd.group(1).strip() if rnd else ""),
            "date": date,
            "time": tm.group(3) if tm else "",
            "home": (hm.group(1) if hm else "").strip(),
            "away": (aw.group(1) if aw else "").strip(),
            "score": f"{sc.group(1)} - {sc.group(2)}" if sc else "",
            "hdp": hdp,
        })
    return out


def fetch_avg(fid, attempts=3):
    """平均欧赔（44 家均值）→ {open: [w, d, l], cur: [w, d, l]}；无则 None。

    500 并发高会返 HTTP 567（限流），必须退避重试，否则整片场次静默变 null。
    """
    h = None
    for i in range(attempts):
        try:
            h = _get(OUZHI.format(fid=fid))
            break
        except Exception:
            time.sleep(1.5 * (i + 1))
    if h is None:
        return None
    return parse_avg(h)


def parse_avg(h):
    """平均欧赔页 → {open, cur}；初盘 id=av{win,draw,lost}c2，即时 id=...j2。"""
    def trio(pre):
        v = []
        for k in ("win", "draw", "lost"):
            m = re.search(r'id="av%s%s2">([\d.]+)<' % (k, pre), h)
            if not m:
                return None
            v.append(float(m.group(1)))
        return v
    op, cu = trio("c"), trio("j")
    if not op and not cu:
        return None
    return {"open": op, "cur": cu}


def fetch_avg_ah(fid, attempts=3):
    """500 亚盘页逐公司行 → 主流盘口(众数) + 该盘口下的平均主/客水位。

    页头「平均值」是各公司盘口的加权均值（0.977/0.795 这类非 0.25 网格值），
    不能直接当盘口用；所以取公司行里出现最多的盘口文本，再对同盘口的水位取均值。
    """
    from ingest.sources.odds500 import handicap_line

    h = None
    for i in range(attempts):
        try:
            h = _get(YAZHI.format(fid=fid))
            break
        except Exception:
            time.sleep(1.5 * (i + 1))
    if not h:
        return None
    return parse_avg_ah(h)


def parse_avg_ah(h):
    """亚盘页 → 主流盘口(众数) + 该盘口下的平均水位（纯解析，离线可测）。"""
    from ingest.sources.odds500 import handicap_line

    buckets = {}
    for r in re.findall(r"<tr[^>]*>(.*?)</tr>", h, re.S):
        tds = re.findall(r"<td[^>]*>(.*?)</td>", r, re.S)
        txt = [re.sub(r"<[^>]+>", "", t).strip() for t in tds]
        if len(txt) < 4:
            continue
        label = txt[3] if len(txt) > 3 else ""
        if not re.search(r"[球平]", label):          # 盘口列必含「球/平」
            continue
        label = label.split(" ")[0]
        v = handicap_line(label)
        if v is None:
            continue
        try:
            hw = float(txt[2].rstrip("↑↓* ")), float(txt[4].rstrip("↑↓* "))
        except Exception:
            continue
        b = buckets.setdefault(label, {"h": v, "hw": [], "aw": []})
        b["hw"].append(hw[0]); b["aw"].append(hw[1])
    if not buckets:
        return None
    label, b = max(buckets.items(), key=lambda kv: len(kv[1]["hw"]))
    if not b["hw"]:
        return None
    hw = sum(b["hw"]) / len(b["hw"])
    aw = sum(b["aw"]) / len(b["aw"])
    if hw <= 0 or aw <= 0:
        return None
    return {"home_water": round(hw, 3), "away_water": round(aw, 3),
            "handicap": b["h"], "handicap_raw": -b["h"],
            "n_company": len(b["hw"]), "line_text": label}


def attach_odds(rows, workers=4):
    """给行补 odds_open / odds（即时）；返回 (rows, stats)。"""
    def one(r):
        d = fetch_avg(r["fid"])
        ah = fetch_avg_ah(r["fid"]) if d else None     # 无欧赔的场次(女足/小联赛)也没亚盘
        return r["fid"], (d, ah)
    got = {}
    with ThreadPoolExecutor(max_workers=workers) as ex:
        for fid, d in ex.map(one, rows):
            got[fid] = d
    n = nah = 0
    for r in rows:
        od, ah = got.get(r["fid"]) or (None, None)
        r["odds_open"] = (od or {}).get("open")
        r["odds"] = (od or {}).get("cur") or (od or {}).get("open")
        r["ah"] = ah
        if r["odds"]:
            n += 1
        if ah:
            nah += 1
    return rows, {"rows": len(rows), "odds": n, "ah": nah}


if __name__ == "__main__":
    import sys
    d = sys.argv[1] if len(sys.argv) > 1 else None
    rs = fetch_done(d)
    rs, st = attach_odds(rs)
    print(st)
    for r in rs[:5]:
        print(r)
