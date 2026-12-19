"""ingest/sources/odds500.py — 500.com 亚盘/竞彩列表 真联网源。

数据面（无 WAF 静态端点）：
  1) 亚盘/欧赔 XML：
     今日 https://www.500.com/static/public/jczq/xml/odds/odds.xml
     历史 https://www.500.com/static/public/jczq/xml/hisdata/YYYY/MMDD/odds.xml
     <match id="165875" processdate="2026-09-18" processname="5001">   # 5001 -> 周五001
       <europe avg=".." wl=".." am=".." lb=".." bet365=".." hg=".."/>
       <asian  am="0.980,一球,0.800" lb="" bet365="0.950,一球,0.850" hg="1.010,一球,0.810"/>
  2) 竞彩列表 https://trade.500.com/jczq/ → tr.bet-tb-tr 行上的 data-* 属性
     data-infomatchid(=XML match id) / data-fixtureid(=titan fid) / 周日001 编号 /
     data-homesxname / data-awaysxname / data-matchdate / data-matchtime / data-simpleleague
     data-rangqiu(让球，主让为负的原生符号)

口径：本仓 canonical 盘口 = 主让为正。500 的 asian 文本（"一球"）本身就是
「主队让 1 球」，因此直接取正号；rangqiu 属性是「主让为负」，入库前取负翻转。

统一返回：[{"source":"odds500","info_id","code","fid","date","time","league","home","away",
            "hcp","asian":{"hg":{"home_water","handicap","handicap_text","away_water"},"am":{...}},
            "europe":{...},"fetched_at"}]
"""
from __future__ import annotations

import gzip
import re
import time
import urllib.request

UA = ("Mozilla/5.0 (Linux; Android 13; Mi 11 Lite) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/124.0 Mobile Safari/537.36")
XML_TODAY = "https://www.500.com/static/public/jczq/xml/odds/odds.xml"
XML_HIS = "https://www.500.com/static/public/jczq/xml/hisdata/{y}/{m}{d}/odds.xml"
JCZQ_PAGE = "https://trade.500.com/jczq/"
CN_DOW = {"1": "周一", "2": "周二", "3": "周三", "4": "周四", "5": "周五", "6": "周六", "7": "周日"}

# 盘口文本 → 让球数（主让为正）。500 原文用全称（"平手/半球"）与简写（"平/半"）混用，两套都收。
_LINES = {
    "平手": 0.0, "平手/半球": 0.25, "平/半": 0.25, "半球": 0.5, "半球/一球": 0.75, "半/一": 0.75,
    "一球": 1.0, "一球/球半": 1.25, "一/球半": 1.25, "球半": 1.5,
    "球半/两球": 1.75, "球半/两": 1.75, "两球": 2.0,
    "两球/两球半": 2.25, "两/两半": 2.25, "两球半": 2.5, "两球半/三球": 2.75, "三球": 3.0,
    "三球/三球半": 3.25, "三球半": 3.5,
}


def handicap_line(text):
    """'一球' -> 1.0（主让为正）；'受半球' -> -0.5；'受平手/半球' -> -0.25；未知返回 None。"""
    if not text:
        return None
    t = str(text).strip().replace(" ", "").replace("／", "/")
    sign = 1.0
    if t.startswith("受"):
        sign, t = -1.0, t[1:]
    v = _LINES.get(t)
    return None if v is None else sign * v


def _get(url: str, timeout: int = 40) -> str:
    req = urllib.request.Request(url, headers={
        "User-Agent": UA, "Referer": "https://trade.500.com/bjdcsf/",
        "Accept-Language": "zh-CN,zh;q=0.9"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        raw = r.read()
    if raw[:2] == b"\x1f\x8b":
        raw = gzip.decompress(raw)
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError:
        return raw.decode("gbk", errors="replace")


def parse_asian(v: str):
    """'0.980,一球,0.800' -> {home_water, handicap, handicap_text, away_water}"""
    if not v:
        return None
    p = [x.strip() for x in v.split(",")]
    if len(p) != 3:
        return None
    try:
        hw, aw = float(p[0]), float(p[2])
    except ValueError:
        return None
    return {"home_water": hw, "handicap": handicap_line(p[1]),
            "handicap_text": p[1], "away_water": aw}


def fetch_odds_xml(date: str | None = None) -> dict:
    """{info_id: {"code","date","asian":{hg,am,lb,bet365},"europe":{...}}}"""
    if date:
        y, m, d = date.split("-")
        url = XML_HIS.format(y=y, m=m, d=d)
    else:
        url = XML_TODAY
    try:
        txt = _get(url)
    except Exception:
        # 当日赛程只挂在 odds.xml（his 端点当天会 404）；回退后按 processdate 过滤
        if not date:
            raise
        txt = _get(XML_TODAY)
        keep_date = date
    else:
        keep_date = None
    out = {}
    for blk in re.findall(r"<match\b[^>]*>.*?</match>", txt, re.S):
        mid = re.search(r'id="(\d+)"', blk)
        pname = re.search(r'processname="(\d+)"', blk)
        if not (mid and pname):
            continue
        p = pname.group(1)
        code = CN_DOW.get(p[0], "?") + p[1:].zfill(3)
        pdate = re.search(r'processdate="([\d-]+)"', blk)

        def attrs(tag):
            m = re.search(rf"<{tag} ([^>]*?)/>", blk)
            return dict(re.findall(r'(\w+)="([^"]*)"', m.group(1))) if m else {}

        out[mid.group(1)] = {"code": code, "date": pdate.group(1) if pdate else "",
                             "asian": attrs("asian"), "europe": attrs("europe")}
    if keep_date:
        out = {k: v for k, v in out.items() if v["date"] == keep_date}
    return out


def fetch_jczq_page(date: str | None = None) -> list:
    """竞彩列表行 → [{code, info_id, fid, home, away, date, time, hcp, league, score}]

    date 省略=今日在售页；传 'YYYY-MM-DD' 取该日（已完赛的行带 class="bet-tb-tr bet-tb-end"，
    因此 class 必须用前缀匹配；编号在 data-matchnum，赛果在 a.score 的 'H:A' 文本）。
    """
    txt = _get(JCZQ_PAGE + (f"?date={date}" if date else ""))
    rows = []
    for tr in re.findall(r'<tr class="bet-tb-tr[^"]*".*?</tr>', txt, re.S):
        a = dict(re.findall(r'data-([a-z]+)="([^"]*)"', tr))
        cm = re.search(r"周[一二三四五六日]\d{3}", tr)
        sc = re.search(r'class="score"[^>]*>(\d+):(\d+)<', tr)
        # 竞彩官方赔率单元格：data-type=nspf(0 盘胜平负) / spf(让球胜平负)，
        # data-value: 3=主胜 1=平 0=客胜 → 统一成 [win, draw, loss]
        _od = {"nspf": {}, "spf": {}}
        for typ, val, sp in re.findall(
                r'data-type="(nspf|spf)" data-value="(\d)" data-sp="([\d.]+)"', tr):
            try:
                _od[typ][val] = float(sp)
            except ValueError:
                continue
        od0 = ([_od["nspf"].get(k) for k in ("3", "1", "0")]
               if len(_od["nspf"]) == 3 else [])
        odr = ([_od["spf"].get(k) for k in ("3", "1", "0")]
               if len(_od["spf"]) == 3 else [])
        rows.append({"code": cm.group(0) if cm else a.get("matchnum", ""),
                     "info_id": a.get("infomatchid", ""), "fid": a.get("fixtureid", ""),
                     "home": a.get("homesxname", ""), "away": a.get("awaysxname", ""),
                     "date": a.get("matchdate", ""), "time": a.get("matchtime", ""),
                     "hcp": a.get("rangqiu", ""), "league": a.get("simpleleague", ""),
                     "odds0": od0, "odds_rq": odr,
                     "score": f"{sc.group(1)}-{sc.group(2)}" if sc else ""})
    return rows


def fetch(date: str | None = None) -> list:
    """统一 payload：亚盘（皇冠 hg 优先 / 澳门 am 回退）合并竞彩列表。"""
    xml = fetch_odds_xml(date)
    page = {r["info_id"]: r for r in fetch_jczq_page(date) if r["info_id"]}
    ts = time.strftime("%Y-%m-%d %H:%M:%S")
    out = []
    for mid, v in xml.items():
        hg = parse_asian(v["asian"].get("hg", ""))
        am = parse_asian(v["asian"].get("am", ""))
        if not (hg or am):
            continue
        r = page.get(mid, {})
        out.append({"source": "odds500", "info_id": mid, "code": v["code"],
                    "fid": str(r.get("fid", "")), "date": v["date"] or r.get("date", ""),
                    "time": r.get("time", ""), "league": r.get("league", ""),
                    "home": r.get("home", ""), "away": r.get("away", ""),
                    "hcp": r.get("hcp", ""), "asian": {"hg": hg, "am": am},
                    "europe": v["europe"], "fetched_at": ts,
                    "score": r.get("score", "")})
    return out


def _team_key(x):
    """队名规范形态（s2t(t2s(x))）；与 zqdc 写入口同一函数，保证幂等可比。"""
    try:
        from .zqdc import canon_team_name
    except Exception:
        return (x or "").strip()
    return canon_team_name(x or "")


def _name_idx(rows):
    idx = {}
    for r in rows:
        h, a = _team_key(r.get("home")), _team_key(r.get("away"))
        if h and a:
            idx.setdefault((str(r.get("date") or ""), h, a), r)
    return idx


def _lookup_row(f, by_fid, by_code, by_name):
    """三条对齐键：① fid ② (date, 竞彩编号) ③ (date±1, 规范队名主客精确)。

    ③ 是必需的回退：500 竞彩页按「销售日」分组（12-18 页里有 12-19 凌晨场），
    且 500 的编号串（周六001）与 titan/竞彩官方口径（周五002）会错位 →
    未来日 fid/编号两条键全落空（实测 12-19 亚盘 matched 0）。
    队名严格集合相等，不做模糊匹配/不做主客互换。
    """
    fid = str(f.get("fid") or "")
    r = by_fid.get(fid)
    if r:
        return r, "fid"
    code = str((f.get("ids") or {}).get("jingcai_no") or "")
    d = str(f.get("date") or "")
    if code:
        r = by_code.get((d, code))
        if r:
            return r, "code"
    r = by_name.get((d, _team_key(f.get("home")), _team_key(f.get("away"))))
    if r:
        return r, "name"
    if d:
        try:
            import datetime as _dt
            base = _dt.date.fromisoformat(d)
            for k in (-1, 1):
                r = by_name.get(((base + _dt.timedelta(days=k)).isoformat(),
                                 _team_key(f.get("home")), _team_key(f.get("away"))))
                if r:
                    return r, "name"
        except Exception:
            pass
    return None, ""


def fetch_window(date, span=1) -> list:
    """合并销售日相邻页的竞彩行。500 竞彩页按「销售日」分组（12-18 页里含 12-19 凌晨场），
    只取 target 当天那页会让未来日/凌晨场全落空 → 窗口 ±span 天合并后交给 attach_ah 的 name 键对齐。
    """
    import datetime as _dt
    try:
        base = _dt.date.fromisoformat(str(date))
    except Exception:
        return fetch(date) or []
    out, seen = [], set()
    for k in range(-span, span + 1):
        d = (base + _dt.timedelta(days=k)).isoformat()
        for r in (fetch(d) or []):
            key = f"{r.get('fid')}|{r.get('info_id') or ''}|{r.get('home')}|{r.get('time')}"
            if key in seen:
                continue
            seen.add(key)
            out.append(r)
    return out


def attach_jz_official(facts: list, dates=()) -> dict:
    """竞彩官方赔率入库：markets.jz.odds=0 盘胜平负(nspf)、markets.jz.odds_rq=让球胜平负(spf)。

    数据源=trade.500.com/jczq 页（fetch_jczq_page 已解析出 data-type nspf/spf 三档 sp）。
    该页按「销售日」分组且只挂在售场次，故对每个目标日 + 无参默认页都取一次再合并去重；
    只在 markets.jz 缺赔率时补（已有 titan_jcpage 值的场次不覆盖），对齐键同 attach_ah。
    """
    rows, seen = [], set()
    for d in [None, *sorted({str(x) for x in dates if x})]:
        try:
            rs = fetch_jczq_page(d)
        except Exception:
            continue
        for r in rs:
            k = (r.get("code"), r.get("home"), r.get("time"))
            if k in seen:
                continue
            seen.add(k)
            rows.append(r)
    by_fid = {str(r["fid"]): r for r in rows if r.get("fid")}
    by_code = {(str(r.get("date") or ""), str(r.get("code") or "")): r
               for r in rows if r.get("code")}
    by_name = _name_idx(rows)
    filled = rq_filled = conflict = miss = 0
    for f in facts:
        r, _how = _lookup_row(f, by_fid, by_code, by_name)
        if not r:
            miss += 1
            continue
        cur = dict((f.get("markets") or {}).get("jz") or {})
        o0, orq = r.get("odds0") or [], r.get("odds_rq") or []
        if o0:
            if cur.get("odds"):
                if max(abs(a - b) for a, b in zip(cur["odds"], o0)) > 1e-6:
                    conflict += 1
            else:
                cur["odds"] = [float(x) for x in o0]
                cur["odds_src"] = "500_nspf"
                filled += 1
        if orq and not cur.get("odds_rq"):
            cur["odds_rq"] = [float(x) for x in orq]
            cur["odds_rq_src"] = "500_spf"
            rq_filled += 1
        if cur:
            f.setdefault("markets", {})["jz"] = cur
    return {"rows": len(rows), "facts": len(facts), "missed": miss,
            "odds": filled, "odds_rq": rq_filled, "conflict": conflict}


def attach_ah(facts: list, rows: list) -> dict:
    """把 500 亚盘挂到 facts 的 markets.ah。

    对齐键优先级：① 500 行的 fid ② (date, 竞彩编号) ③ (date±1, 规范队名主客精确)。
    只补缺，不覆盖已有 ah；已有 ah 的场次只做一致性计数（conflict）。返回统计。
    """
    by_fid = {str(r["fid"]): r for r in rows if r.get("fid")}
    by_code = {(str(r.get("date") or ""), str(r.get("code") or "")): r
               for r in rows if r.get("code")}
    by_name = _name_idx(rows)
    hit = miss = conflict = filled = by_code_hit = by_name_hit = 0
    for f in facts:
        r, how = _lookup_row(f, by_fid, by_code, by_name)
        if how == "code":
            by_code_hit += 1
        elif how == "name":
            by_name_hit += 1
        if not r:
            miss += 1
            continue
        hit += 1
        asian = r.get("asian") or {}
        # 旧仓 titan 亚盘同源于澳门盘，优先用 am 对账/落库，hg（皇冠）仅作参考
        book = "am" if (asian.get("am") or {}).get("handicap") is not None else "hg"
        hq = asian.get(book)
        if not hq or hq.get("handicap") is None:
            continue
        mk = f.setdefault("markets", {})
        cur = mk.get("ah")
        if cur and cur.get("handicap") is not None:
            if abs(cur["handicap"] - hq["handicap"]) > 1e-9:
                conflict += 1
            continue
        mk["ah"] = {"handicap": hq["handicap"], "handicap_raw": hq["handicap"],
                    "handicap_text": hq["handicap_text"],
                    "home_water": hq["home_water"], "away_water": hq["away_water"],
                    "src": f"odds500_{book}"}
        f["asian_source"] = "cur"
        filled += 1
    # 竞彩让球盘（markets.jz）：同一批对齐行上的 data-rangqiu（原生「主让为负」→ 取负翻转）
    # 只有当日/在售场次拿得到 → jz 频道覆盖率靠日更累积，不进历史回填
    # 同一批行上还带竞彩官方赔率：odds0=0 盘胜平负(nspf)、odds_rq=让球胜平负(spf)
    jz_filled = jz_conflict = jz_odds = 0
    for f in facts:
        r, _how = _lookup_row(f, by_fid, by_code, by_name)
        if not r:
            continue
        mk = f.setdefault("markets", {})
        cur = dict(mk.get("jz") or {})
        raw = (r.get("hcp") or "").strip()
        try:
            hc = -float(raw)
        except (TypeError, ValueError):
            hc = None
        if hc is not None:
            if cur.get("handicap") is not None:
                if abs(cur["handicap"] - hc) > 1e-9:
                    jz_conflict += 1
            else:
                cur.update({"handicap": hc, "handicap_raw": raw, "src": "500_jczq_rangqiu"})
                jz_filled += 1
        o0 = r.get("odds0") or []
        orq = r.get("odds_rq") or []
        if o0 and not cur.get("odds"):
            cur["odds"] = [float(x) for x in o0]
            cur["odds_src"] = "500_nspf"
            jz_odds += 1
        if orq and not cur.get("odds_rq"):
            cur["odds_rq"] = [float(x) for x in orq]
            cur["odds_rq_src"] = "500_spf"
        if cur:
            mk["jz"] = cur
    return {"rows": len(rows), "facts": len(facts), "matched": hit, "missed": miss,
            "filled": filled, "conflict": conflict, "by_code": by_code_hit,
            "by_name": by_name_hit, "jz_odds": jz_odds,
            "jz_filled": jz_filled, "jz_conflict": jz_conflict}


if __name__ == "__main__":
    import argparse
    import json

    ap = argparse.ArgumentParser()
    ap.add_argument("--date", help="YYYY-MM-DD；省略=今日实时")
    ap.add_argument("--out", help="落盘 JSON 路径")
    a = ap.parse_args()
    rows = fetch(a.date)
    print(f"500.com 亚盘源: {len(rows)} 场")
    for r in rows[:8]:
        hg = (r["asian"].get("hg") or r["asian"].get("am") or {})
        print(f"  {r['code']} fid={r['fid']} {r['date']} {r['time']} {r['league']} "
              f"{r['home']} vs {r['away']} | {hg.get('handicap_text')} "
              f"{hg.get('handicap')} {hg.get('home_water')}/{hg.get('away_water')}")
    if a.out:
        with open(a.out, "w", encoding="utf-8") as fh:
            json.dump({"generated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
                       "source": "www.500.com static odds.xml + trade.500.com/jczq",
                       "count": len(rows), "matches": rows}, fh, ensure_ascii=False, indent=1)
        print("已落盘:", a.out)
