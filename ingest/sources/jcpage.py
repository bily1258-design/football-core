"""ingest/sources/jcpage.py — titan007 竞彩足球销售页（多销售日全量编号源）。

为什么需要它：bfdata 实时流（zqdc）只给「当日窗口」的竞彩编号，bd/jn 每天只有 8 场；
竞彩全量（实测 12-18 是 16 场）在 cp.titan007.com/buy/JingCai.aspx?typeID=101&oddstype=2，
该页按销售日列出周四~周日共 40~60 场，含编号（周五002）、titan sid、开赛时间、
让球数（polygoal）与队名。sid 与 facts.fid 同一 id 空间，能直接对齐，无需模糊匹配。

产物行与 zqdc 行同构（odds_win/draw/loss、jingcai_no、handicap），可直接喂
normalize.normalize_results —— 口径只有一处。
"""
from __future__ import annotations

import re
import urllib.request

PAGE = "https://cp.titan007.com/buy/JingCai.aspx?typeID=101&oddstype=2"
UA = ("Mozilla/5.0 (Linux; Android 13; SM-G991B) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/120.0.6099.230 Mobile Safari/537.36")


def _get(url, referer="https://cp.titan007.com/buy/JingCai.aspx", timeout=20):
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Referer": referer})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        raw = r.read()
    for enc in ("utf-8", "gb18030"):
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            continue
    return raw.decode("utf-8", "ignore")


def parse_page(html) -> list:
    """销售页 → [{fid, jingcai_no, day, seq, date, time, home, away, league, handicap, cansale}]"""
    out = []
    for m in re.finditer(r'<tr id="row_(\d+)"(.*?)</tr>', html, re.DOTALL):
        attrs, body = m.group(1), m.group(2)
        blk = m.group(0)
        day = re.search(r'name="(周[一二三四五六日])"', blk)
        day = day.group(1) if day else ""
        seq = re.search(r">(\d{3})</td>", body)
        home = re.search(r'id="HomeTeam_(\d+)"[^>]*>([^<]*)<', body)
        away = re.search(r'id="GuestTeam_(\d+)"[^>]*>([^<]*)<', body)
        fid = home.group(1) if home else (away.group(1) if away else "")
        if not fid:
            continue
        kick = re.search(r'title="开赛时间：([^"]*)"', body) or \
            re.search(r'开赛时间[^0-9]*(\d{4}-\d{2}-\d{2} \d{2}:\d{2})', body)
        kick = kick.group(1).strip() if kick else ""
        game = re.search(r'gamename="([^"]*)"', blk)
        poly = re.search(r'polygoal="([^"]*)"', blk)
        can = re.search(r'cansale="([^"]*)"', blk)
        spf = {}
        for key, title in (("odds_win", "主胜"), ("odds_draw", "平局"), ("odds_loss", "客胜")):
            hit = re.search(r'title="%s"[^>]*>\s*<span[^>]*>\s*([0-9.]+)\s*</span>' % title, body)
            spf[key] = float(hit.group(1)) if hit else None
        out.append({
            "fid": fid,
            "matchid": attrs,
            "day": day,
            "seq": seq.group(1) if seq else "",
            "jingcai_no": (day + seq.group(1)) if (day and seq) else "",
            "kickoff": kick,
            "date": kick[:10] if len(kick) >= 10 else "",
            "time": kick[11:16] if len(kick) >= 16 else "",
            "home": home.group(2).strip() if home else "",
            "away": away.group(2).strip() if away else "",
            "league": game.group(1) if game else "",
            "handicap": poly.group(1) if poly else "",
            "cansale": (can.group(1) == "true") if can else False,
            "odds_win": spf.get("odds_win"),
            "odds_draw": spf.get("odds_draw"),
            "odds_loss": spf.get("odds_loss"),
        })
    out.sort(key=lambda r: (r["date"], r["day"], r["seq"]))
    return out


def fetch(with_odds=False, workers=4) -> list:
    """全量竞彩销售场次。with_odds=True 时补欧赔：先吃页内 SPF（每行 spfItem 里的
    主胜/平局/客胜，零请求），只对页内没给盘口的场次再问 titan007。"""
    rows = parse_page(_get(PAGE))
    if with_odds:
        from . import titan007
        from concurrent.futures import ThreadPoolExecutor

        need = [r for r in rows if not (r.get("odds_win") and r.get("odds_draw") and r.get("odds_loss"))]
        def one(r):
            try:
                got = titan007.fetch_odds_1x2(r["fid"]).get("odds_1x2")
            except Exception:
                got = None
            if got:
                r["odds_win"], r["odds_draw"], r["odds_loss"] = got[0], got[1], got[2]
            return r

        with ThreadPoolExecutor(max_workers=max(1, min(4, workers))) as ex:
            list(ex.map(one, need))
    return rows


def as_rows(rows) -> list:
    """竞彩行 → results.json 同构行（只保留 normalize 认的字段）。"""
    out = []
    for r in rows:
        if not r.get("date"):
            continue
        # match_time 必须是「日期+时间」全量：只写 HH:MM 会让下游按 match_time[:10] 定比赛日
        # 的判断全部落空（date != match_time[:10] → 跨日双计、CLV/窗口筛不到这批场次）。
        mt = (r["date"] + " " + r["time"]) if r.get("time") else r["date"]
        out.append({
            "fid": r["fid"], "date": r["date"], "match_time": mt,
            "home_team": r.get("home") or "", "away_team": r.get("away") or "",
            "league": r.get("league") or "",
            "jingcai_no": r.get("jingcai_no") or "",
            "handicap": r.get("handicap") or "",
            "odds_win": r.get("odds_win"), "odds_draw": r.get("odds_draw"),
            "odds_loss": r.get("odds_loss"),
        })
    return out


SOURCES = {"jcpage": "ok: ingest.sources.jcpage (竞彩销售页全量编号/sid/让球)"}
