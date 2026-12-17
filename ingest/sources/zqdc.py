#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""ingest/sources/zqdc.py — 赛程/编号/比分 真联网源（替代 legacy_bridge.read_results）

一手来源（都是 titan007）:
  1. livestatic.titan007.com/vbsxml/bfdata_ut.js  → 当日全部场次
       f[0]=sid  f[2]=联赛  f[5]=主队  f[8]=客队
       f[11]=显示时间(MM-DD HH:MM)  f[12]=开赛(YYYY,M,D,H,Mi)
       f[13]=状态(-1 完场/0 未开/1 上半/2 中场/3 下半)  f[14]=主队进球  f[15]=客队进球
       f[57]=竞彩编号(周三002)  f[59]=北单期次(42~73)
  2. 1x2d.titan007.com/{sid}.js → 平博(cid=177) 初盘+当前 → odds_win/draw/loss
       （复用 ingest.sources.hkjc.fetch_many，一次请求同时给出 HKJC/全公司均值）

AH 由 odds500.attach_ah 补、北单盘口由 beidan500.attach_bd 补 —— 三者合起来
就是 results.json 的净替代，legacy_bridge 只剩「历史存量事实」用途。

口径铁律:
  · 只选 北单(f[59] 非空) + 竞彩(f[57] 非空) 场次，与旧仓 results.json 同一选集。
  · status==3(下半场) 必须用 开球时间+150min 二次确认才敢写终场比分，
    否则进行中的比分会被写死（历史 bug）。
  · 队名一律 canon=s2t(t2s(x))；联赛 s2t + 英文代号归一。
  · 只读外网，只写派生/命令行输出，绝不写旧仓 docs/data/*.json。
"""
from __future__ import annotations

import argparse
import calendar
import json
import re
import sys
import time
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from pathlib import Path

try:
    import opencc

    _s2t = opencc.OpenCC("s2t")
    _t2s = opencc.OpenCC("t2s")
except Exception:                                    # 无 opencc 时退化为恒等
    _s2t = _t2s = None

UA = ("Mozilla/5.0 (Linux; Android 13) AppleWebKit/537.36 (KHTML, like Gecko) "
      "Chrome/120.0.6099.230 Mobile Safari/537.36")
BFDATA = "https://livestatic.titan007.com/vbsxml/bfdata_ut.js?r=007{ts}"
SRC = "titan007:zqdc"

# 英文联赛代号→中文（与旧仓 LEAGUE_NORMALIZE 同口径，只收核对过的）
LEAGUE_CN = {
    "UEFA NL": "歐國聯", "UEFA U21Q": "歐青U21預", "CAF NC": "非洲盃預",
    "K1": "K1聯賽", "K2": "K2聯賽", "EPL": "英超", "SPL": "蘇超",
}


def _s2t_conv(x):
    return _s2t.convert(x) if _s2t else x


def canon_team_name(name):
    """队名规范形态 = s2t(t2s(x))，幂等；所有写入口必须走这里。"""
    if not isinstance(name, str) or not name:
        return name
    return _s2t_conv(_t2s.convert(name) if _t2s else name)


def norm_league(name):
    if not name:
        return ""
    n = re.sub(r"<[^>]+>", "", name).strip()
    n = _s2t_conv(n)
    return LEAGUE_CN.get(n, n)


def _strip_tags(x):
    return re.sub(r"<[^>]+>", "", x or "").strip()


# ───────────── 时间 ─────────────

def parse_time(fields):
    """f[12]='2026,12,17,3,30,0' → '2026-12-17 03:30'；缺 f[12] 时退 f[11]。

    注意 bfdata 的 f[11] 只给 'HH:MM'（没有日期），无法反推哪一天 → 只有 'MM-DD HH:MM'
    这种带日期的形态才敢拼（年份取当年），否则返回 '' 让下游按窗口日兜底。"""
    try:
        if len(fields) > 12 and fields[12]:
            p = fields[12].split(",")
            if len(p) >= 5:
                y, mo, d, h, mi = (int(p[i]) for i in range(5))
                return f"{y:04d}-{mo:02d}-{d:02d} {h:02d}:{mi:02d}"
    except (ValueError, IndexError):
        pass
    if len(fields) > 11 and fields[11]:
        s = _strip_tags(fields[11]).strip()
        m = re.match(r"^(\d{2})-(\d{2})\s+(\d{2}):(\d{2})", s)
        if m:
            return f"{datetime.now().year}-{m.group(1)}-{m.group(2)} {m.group(3)}:{m.group(4)}"
    return ""


def fix_month(match_time, date_str):
    """源把月份 0 基/漏进位时按参考日校正（旧仓 _fix_month 同逻辑）。"""
    try:
        if not match_time or len(match_time) < 10 or not date_str:
            return match_time
        sp = match_time[:10].split("-")
        rp = date_str.split("-")
        if len(sp) != 3 or len(rp) != 3:
            return match_time
        sy, sm, sd = int(sp[0]), int(sp[1]), int(sp[2])
        ry, rm, _ = int(rp[0]), int(rp[1]), int(rp[2])
        if sy == ry and sm == rm - 1 and sd <= 31:
            if sd <= calendar.monthrange(sy, sm + 1)[1]:
                return f"{sy}-{sm + 1:02d}-{sd:02d}" + match_time[10:]
        try:
            src = datetime.strptime(match_time[:10], "%Y-%m-%d")
            ref = datetime.strptime(date_str, "%Y-%m-%d")
            if (ref - src).days > 20:
                nxt = (src.replace(year=src.year + 1, month=1) if src.month == 12
                       else src.replace(month=src.month + 1))
                return nxt.strftime("%Y-%m-%d") + match_time[10:]
        except ValueError:
            pass
        return match_time
    except (ValueError, IndexError):
        return match_time


def match_finished(match_time_str, grace_min=150, now=None):
    """开球 +150min <= 现在 才算完场（status==3 二次确认用）。"""
    if not match_time_str:
        return False
    now = now or datetime.now()
    s = str(match_time_str).strip().replace("/", "-").replace("T", " ")
    s = re.sub(r"^周[一二三四五六日]\s*", "", s)
    partial = bool(re.match(r"^\d{2}-\d{2}\s+\d{2}:\d{2}", s))
    if partial:
        s = f"{now.year}-{s}"
    if len(s) >= 16 and s[16:17] != ":":
        s = s[:16] + ":00" + s[16:]
    try:
        t = datetime.strptime(s[:19], "%Y-%m-%d %H:%M:%S")
    except ValueError:
        return False
    if partial and t > now + timedelta(days=1):
        t = t.replace(year=t.year - 1)
    return now >= t + timedelta(minutes=grace_min)


# ───────────── 抓取 ─────────────

def _get(url, timeout=15, retries=2, referer="https://live.titan007.com/"):
    last = None
    for i in range(retries + 1):
        try:
            req = urllib.request.Request(url, headers={
                "User-Agent": UA, "Referer": referer,
                "Accept-Language": "zh-CN,zh;q=0.9",
            })
            with urllib.request.urlopen(req, timeout=timeout) as r:
                return r.read()
        except Exception as e:                    # 20s DNS 抖动 → 记 anomalies 由调用方决定
            last = e
            if i < retries:
                time.sleep(1.2 * (i + 1))
    raise last if last else RuntimeError("fetch failed")


def fetch_bfdata():
    """bfdata_ut.js → [{sid, league, home_team, away_team, fields}]"""
    raw = _get(BFDATA.format(ts=int(time.time() * 1000)))
    if len(raw) < 100:
        raise RuntimeError(f"bfdata_ut.js 空响应({len(raw)}B)")
    out = []
    for m in re.finditer(rb"A\[(\d+)\]=\"([^\"]*?)\"\.split\('\^'\);", raw):
        try:
            f = m.group(2).decode("utf-8", "ignore").split("^")
        except Exception:
            continue
        if len(f) < 3:
            continue
        out.append({
            "sid": f[0],
            "league": norm_league(f[2]),
            "home_team": canon_team_name(_strip_tags(f[5])) if len(f) > 5 else "",
            "away_team": canon_team_name(_strip_tags(f[8])) if len(f) > 8 else "",
            "fields": f,
        })
    return out


def _is_beidan(m):
    f = m["fields"]
    return len(f) > 59 and bool(f[59].strip())


def _is_jingcai(m):
    f = m["fields"]
    return len(f) > 57 and bool(f[57].strip())


def _score_of(f, date_str):
    """只有完场(-1) 或 下半场且开球已过 150min 才写比分。"""
    if len(f) <= 15:
        return ""
    try:
        status, hs, as_ = int(f[13]), int(f[14]), int(f[15])
    except (ValueError, IndexError):
        return ""
    kt = fix_month(parse_time(f), date_str)
    if status == -1 or (status == 3 and match_finished(kt)):
        return f"{hs}-{as_}"
    return ""


def _window_hit(f, window):
    """源 f[12] 月份是 0 基（10月写成9）→ 两种编码都接受；window={date, date+1} compact。"""
    if len(f) <= 12 or not f[12]:
        return False
    p = f[12].split(",")
    if len(p) < 3:
        return False
    try:
        y, mo, d = int(p[0]), int(p[1]), int(p[2])
    except ValueError:
        return False
    return bool({f"{y}{mo:02d}{d:02d}", f"{y}{mo + 1:02d}{d:02d}"} & window)


def select_rows(all_matches, date_str):
    """北单(12:00~次日11:59 窗口) → rows；竞彩编号只做标注，不单独收场。
    与旧仓 fetch_all_matches 同一选集：filter_beidan + 24h 窗口，窗口空则退全部北单。
    date 字段 = 窗口日 date_str（不是开球日），与 results.json 一致。"""
    bd = [m for m in all_matches if _is_beidan(m)]
    jz_no = {}
    for m in all_matches:
        if _is_jingcai(m):
            jz_no[m["sid"]] = str(m["fields"][57]).strip()
    nxt = (datetime.strptime(date_str, "%Y-%m-%d") + timedelta(days=1)).strftime("%Y-%m-%d")
    window = {date_str.replace("-", ""), nxt.replace("-", "")}
    hit = [m for m in bd if _window_hit(m["fields"], window)]
    # 「窗口空则退全部北单」只在窗口日 == 页面当日(±1) 时允许：bfdata 是滚动当日页，
    # 对历史日放行回退会把当日在售场次错标成历史日期（写坏不可变快照）。
    today = datetime.now().strftime("%Y-%m-%d")
    near = abs((datetime.strptime(date_str, "%Y-%m-%d") - datetime.strptime(today, "%Y-%m-%d")).days) <= 1
    rows_in = hit or (bd if near else [])
    # 竞彩池扩容：bfdata 里带竞彩编号但不在北单池的场次，同 24h 窗口一并收（否则 jz 频道永远 0 覆盖）。
    # 窗口空（历史日）时不收，避免把当日在售场次错标成历史日期。
    have = {m["sid"] for m in rows_in}
    jc_in = [m for m in all_matches
             if _is_jingcai(m) and m["sid"] not in have and _window_hit(m["fields"], window)]
    rows = []
    for m in rows_in + jc_in:
        f = m["fields"]
        kt = fix_month(parse_time(f), date_str)
        rows.append({
            "fid": m["sid"],
            "date": date_str,
            "match_time": kt,
            "league": m["league"],
            "home_team": m["home_team"],
            "away_team": m["away_team"],
            "score": _score_of(f, date_str),
            "beidan_no": str(f[59]).strip() if len(f) > 59 else "",
            "jingcai_no": jz_no.get(m["sid"], ""),
            "source": "beidan" if _is_beidan(m) else "jingcai",
            "low_priority": False,
        })
    return rows


def attach_odds(rows, workers=6, delay=0.0):
    """平博(cid=177) 当前+初盘 → odds_win/draw/loss + open_*_pin；失败不炸批。"""
    from ingest.sources import hkjc
    if not rows:
        return {"rows": 0, "matched": 0, "errors": {}}
    got, errs = hkjc.fetch_many([r["fid"] for r in rows], workers=workers, delay=delay)
    by_fid = {str(x["fid"]): x for x in got}
    matched = 0
    for r in rows:
        x = by_fid.get(str(r["fid"]))
        hk = (x or {}).get("hk") or None
        if hk and all(v and v > 1.0 for v in (hk.get("odds") or [])):
            hop = [float(v) for v in (hk.get("open") or []) if v and v > 1.0]
            r["hk"] = {"odds": [float(v) for v in hk["odds"]],
                       "open": hop if len(hop) == 3 else None}
        pin = (x or {}).get("pin") or None
        if not pin:
            continue
        cur, op = pin.get("odds") or [], pin.get("open") or []
        if all(v and v > 1.0 for v in cur):
            r["odds_win"], r["odds_draw"], r["odds_loss"] = (float(v) for v in cur)
            r["odds_source"] = "pinnacle"
            matched += 1
        if all(v and v > 1.0 for v in op):
            r["open_win_pin"], r["open_draw_pin"], r["open_loss_pin"] = (float(v) for v in op)
    return {"rows": len(rows), "matched": matched, "errors": errs}


def fetch_day(date_str, with_odds=True, workers=6, delay=0.0):
    """某一天（按开赛时间归日）的 rows：赛程+编号+比分+平博欧赔。"""
    allm = fetch_bfdata()
    rows = select_rows(allm, date_str)
    if with_odds:
        attach_odds(rows, workers=workers, delay=delay)
    return [r for r in rows if r["date"] == date_str] or rows


def as_doc(rows):
    """results.json 同构文档，可直接喂 normalize.normalize_results。"""
    return {"source": SRC, "generated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
            "matches": rows}


def main(argv=None):
    ap = argparse.ArgumentParser(description="titan007 赛程/编号/比分 真联网源")
    ap.add_argument("--date", required=True, help="YYYY-MM-DD（按开赛时间归日）")
    ap.add_argument("--workers", type=int, default=6)
    ap.add_argument("--no-odds", action="store_true")
    ap.add_argument("--out")
    a = ap.parse_args(argv)
    rows = fetch_day(a.date, with_odds=not a.no_odds, workers=a.workers)
    doc = as_doc(rows)
    stats = {
        "date": a.date, "rows": len(rows),
        "with_odds": sum(1 for r in rows if r.get("odds_win")),
        "with_score": sum(1 for r in rows if r.get("score")),
        "beidan_no": sum(1 for r in rows if r.get("beidan_no")),
        "jingcai_no": sum(1 for r in rows if r.get("jingcai_no")),
    }
    p = Path(a.out or f"~/tb/zqdc_{a.date}.json").expanduser()
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(doc, ensure_ascii=False, indent=1))
    print(json.dumps({"stats": stats, "out": str(p)}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
