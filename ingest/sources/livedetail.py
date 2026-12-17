#!/usr/bin/env python3
"""ingest/sources/livedetail.py — 伤停/阵容 + 技统(xG 代理) 真联网源。

数据源: https://live.titan007.com/detail/{fid}cn.htm （与欧赔 1x2d 同站，一页两段）
  · techCountAll 表 → 近3场/近10场 进球·失球·被射门·角球·黄牌·犯规·控球率
    xG 代理沿用旧仓口径: xg_h = (home进球 + away失球)/2, xg_a = (away进球 + home失球)/2
  · 「首发阵容」段 → 主客队名/阵型/主教练/首发(前两段球员块=首发, 后两段=替补)
首发阵容只在开赛前 1 小时左右出现 → 未完赛且未公布时 has_lineup=false，可后补。

产出落在**派生层**（非事实层）：ingest/derived/livedetail/<date>.json，append-only，
已有 fid 不覆写（要刷新加 --force）。事实层 snapshots/*.json 一字不动。

用法:
  python3 -m ingest.sources.livedetail --fid 3059519
  python3 -m ingest.sources.livedetail --date 2026-12-16 --limit 50
  python3 -m ingest.sources.livedetail --since 2026-12-10 --until 2026-12-17 --workers 4
"""
import argparse
import json
import os
import re
import sys
import time
import urllib.request
from concurrent.futures import ThreadPoolExecutor

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
DB_PATH = os.path.join(ROOT, "ingest", "football.db")
OUT_DIR = os.path.join(ROOT, "ingest", "derived", "livedetail")
ENDPOINT = "https://live.titan007.com/detail/{fid}cn.htm"
HEADERS = {
    "User-Agent": "Mozilla/5.0 (Linux; Android 13) AppleWebKit/537.36 Chrome/120 Mobile Safari/537.36",
    "Accept-Language": "zh-CN,zh;q=0.9",
}
PL = re.compile(r"""team/player/(\d+)/(\d+)\.html['"][^>]*>([^<]+)</a>""")
NUM = re.compile(r'class="num">\s*(\d+)')
POS = re.compile(r'class="(home|guest)"')
STAT_KEYS = ("进球", "失球", "被射门", "角球", "黄牌", "犯规", "控球率")


def _get(url, timeout=25):
    req = urllib.request.Request(url, headers=HEADERS)
    return urllib.request.urlopen(req, timeout=timeout).read().decode("utf-8", "replace")


def parse_tech(html):
    """techCountAll → {项目: {h3,h10,a3,a10}}；表不在返回 None。"""
    m = re.search(r'<table\s+id="techCountAll"[^>]*>(.*?)</table>', html or "", re.S)
    if not m:
        return None
    out = {}
    for tr in re.findall(r"<tr[^>]*>(.*?)</tr>", m.group(1), re.S):
        cells = [
            re.sub(r"<[^>]+>", "", c).strip().replace("\r", "").replace("\n", "")
            for c in re.findall(r"<t[dh][^>]*>(.*?)</t[dh]>", tr, re.S)
        ]
        if len(cells) == 5 and cells[2] in STAT_KEYS:
            out[cells[2]] = {"h3": cells[0], "h10": cells[1], "a3": cells[3], "a10": cells[4]}
    return out or None


def _num(v):
    v = (v or "").strip().replace("%", "")
    if not v or v == "-":
        return None
    try:
        return float(v)
    except ValueError:
        return None


def xg_from_tech(tech):
    """旧仓口径的 xG 代理 + 被射门/控球率，缺数即 None。"""
    if not tech:
        return None
    g, s, c = tech.get("进球", {}), tech.get("失球", {}), tech.get("被射门", {})
    p = tech.get("控球率", {})

    def avg(a, b):
        a, b = _num(a), _num(b)
        return round((a + b) / 2, 3) if a is not None and b is not None else None

    return {
        "xg_h3": avg(g.get("h3"), s.get("a3")),
        "xg_a3": avg(g.get("a3"), s.get("h3")),
        "xg_h10": avg(g.get("h10"), s.get("a10")),
        "xg_a10": avg(g.get("a10"), s.get("h10")),
        "shots_conceded_h3": _num(c.get("h3")),
        "shots_conceded_a3": _num(c.get("a3")),
        "possession_h3": _num(p.get("h3")),
        "possession_a3": _num(p.get("a3")),
    }


def _team_info(seg, cls):
    """从 homeN/guestN 头块取 (队名, 阵型, 主教练, 球队id)。"""
    m = re.search(r'class="%s">(.*?)</div>' % cls, seg, re.S)
    if not m:
        return None
    b = m.group(1)
    t = re.search(r'team/Summary/(\d+)\.html"[^>]*>([^<]+)</a>', b)
    f = re.search(r"</a>\s*([0-9](?:-[0-9]){1,3})", b)
    c = re.search(r"title='([^']+)'>\(主教练", b)
    return {
        "team": t.group(2) if t else None,
        "formation": f.group(1) if f else None,
        "coach": c.group(1) if c else None,
        "team_id": int(t.group(1)) if t else None,
    }


def parse_lineup(html):
    """首发阵容 → {home:{...}, away:{...}, players:[(side,pid,name,shirt,is_starter)], starters:{home:n,away:n}}。

    页面没有「首发阵容」段（未公布/未完赛）返回 None。
    """
    i = (html or "").find("首发阵容")
    if i < 0:
        return None
    seg = html[i:]
    home, away = _team_info(seg, "homeN"), _team_info(seg, "guestN")
    if not (home and away and home.get("team") and away.get("team")):
        return None
    pos = [(m.start(), m.group(1)) for m in POS.finditer(seg)]
    blocks = []
    for t, (start, side) in enumerate(pos):
        nxt = pos[t + 1][0] if t + 1 < len(pos) else len(seg)
        blk = seg[start:nxt]
        if PL.search(blk):
            blocks.append((side, blk))
    if not blocks:
        return None
    blocks = blocks[:4]  # 首发(主) 首发(客) 替补(主) 替补(客)
    players = []
    for k, (side, blk) in enumerate(blocks):
        nums = [(m.start(), int(m.group(1))) for m in NUM.finditer(blk)]
        used = set()
        for pm in PL.finditer(blk):
            shirt = None
            for np, nv in reversed(nums):
                if np < pm.start() and np not in used and (pm.start() - np) < 260:
                    shirt, _ = nv, used.add(np)
                    break
            players.append([side, int(pm.group(2)), pm.group(3).strip(), shirt, 1 if k < 2 else 0])
    if not players:
        return None
    return {
        "home": home,
        "away": away,
        "players": players,
        "starters": {
            "home": sum(1 for p in players if p[0] == "home" and p[4] == 1),
            "away": sum(1 for p in players if p[0] == "guest" and p[4] == 1),
        },
    }


def fetch_fid(fid, date=None, timeout=25):
    """抓单场 → 记录（含 has_lineup/has_xg）；网络失败抛异常由 run() 计入 errors。"""
    html = _get(ENDPOINT.format(fid=fid), timeout=timeout)
    tech = parse_tech(html)
    lu = parse_lineup(html)
    rec = {
        "fid": int(fid),
        "date": date,
        "fetched_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "src": "livedetail",
        "has_lineup": bool(lu),
        "has_xg": bool(tech),
        "xg": xg_from_tech(tech),
        "tech": tech,
        "lineup": (
            {
                "home": lu["home"],
                "away": lu["away"],
                "starters": lu["starters"],
                "n_players": len(lu["players"]),
                "players": lu["players"],
            }
            if lu
            else None
        ),
    }
    return rec


def _out_path(date):
    return os.path.join(OUT_DIR, "%s.json" % date)


def load_derived(date):
    p = _out_path(date)
    if not os.path.exists(p):
        return {}
    with open(p, encoding="utf-8") as f:
        return json.load(f)


def save_derived(date, data):
    os.makedirs(OUT_DIR, exist_ok=True)
    p = _out_path(date)
    tmp = p + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, sort_keys=True, indent=None)
    os.replace(tmp, p)
    return p


def run(fids, date, workers=4, force=False, timeout=25, verbose=True):
    """append-only 合并写入；返回统计 {fetched, skipped, has_lineup, has_xg, errors}。"""
    cur = load_derived(date)
    todo = [f for f in fids if force or str(f) not in cur]
    stat = {"date": date, "todo": len(todo), "fetched": 0, "skipped": len(fids) - len(todo),
            "has_lineup": 0, "has_xg": 0, "errors": 0}
    if not todo:
        return stat

    def one(fid):
        try:
            return fetch_fid(fid, date=date, timeout=timeout)
        except Exception as e:  # 网络/解析异常不拖垮整批
            return {"fid": int(fid), "date": date, "error": "%s: %s" % (type(e).__name__, e)}

    with ThreadPoolExecutor(max_workers=workers) as ex:
        for rec in ex.map(one, todo):
            stat["fetched"] += 1
            if rec.get("error"):
                stat["errors"] += 1
                cur[str(rec["fid"])] = rec
                continue
            stat["has_lineup"] += 1 if rec["has_lineup"] else 0
            stat["has_xg"] += 1 if rec["has_xg"] else 0
            cur[str(rec["fid"])] = rec
    save_derived(date, cur)
    if verbose:
        stat["n_file"] = len(cur)
    return stat


def fids_from_db(date=None, since=None, until=None, limit=None):
    import sqlite3

    con = sqlite3.connect(DB_PATH)
    if date:
        rows = con.execute("SELECT fid, date FROM facts WHERE date=? ORDER BY match_time DESC", (date,)).fetchall()
    else:
        rows = con.execute(
            "SELECT fid, date FROM facts WHERE date>=? AND date<=? ORDER BY date DESC, fid DESC",
            (since or "0000-00-00", until or "9999-99-99"),
        ).fetchall()
    con.close()
    if limit:
        rows = rows[: int(limit)]
    return rows


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--fid", type=int, default=None)
    ap.add_argument("--date", default=None)
    ap.add_argument("--since", default=None)
    ap.add_argument("--until", default=None)
    ap.add_argument("--limit", type=int, default=None)
    ap.add_argument("--workers", type=int, default=4)
    ap.add_argument("--force", action="store_true", help="覆写已有 fid（默认 append-only）")
    ap.add_argument("--out", default=None, help="单场调试输出路径")
    a = ap.parse_args(argv)

    if a.fid:
        rec = fetch_fid(a.fid, date=a.date)
        if a.out:
            with open(a.out, "w", encoding="utf-8") as f:
                json.dump(rec, f, ensure_ascii=False, indent=1)
            print(json.dumps({k: v for k, v in rec.items() if k != "lineup"}, ensure_ascii=False))
            print("lineup starters:", (rec.get("lineup") or {}).get("starters"))
        else:
            print(json.dumps(rec, ensure_ascii=False))
        return 0

    date = a.date or time.strftime("%Y-%m-%d")
    pairs = fids_from_db(date=a.date, since=a.since, until=a.until, limit=a.limit)
    if not pairs:
        print(json.dumps({"status": "no_facts", "date": date}, ensure_ascii=False))
        return 0
    stat = run([p[0] for p in pairs], date, workers=a.workers, force=a.force)
    print(json.dumps({"status": "ok", **stat}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
