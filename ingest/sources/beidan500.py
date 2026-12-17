"""ingest/sources/beidan500.py — 北单(北京单场)真联网源，500.com trade 页。

端点（实测可用）：
  让球胜平负 https://trade.500.com/bjdc/[?expect={期号}]     → 让球(rangqiuNum) + 3way SP(胜/平/负)
  胜负过关   https://trade.500.com/bjdcsf/[?expect={期号}]   → 让球(rq)        + 2way SP(主/客)
  expect 留空 = 当前期；已关盘的期 SP 会被撤掉（只留让球数），故历史期只能补开盘。

口径（与旧仓 fetch_500_bjdc.py 一致，逐条搬）：
  * SP 是北单官方固定赔率；水位 = SP - 1（WATER_MIN/WATER_MAX 外视为未开售）
  * 让球数符号：500 的 rangqiuNum 正数=主队受让，入库统一 canonical「主让为正」→ 取负
  * 开盘行取「让球胜平负」，即时行取「胜负过关」（旧仓 A 方案），与存量 ahbd_open_*/ahbd_cur_* 对齐
  * 对齐主键是【期号 + 场次编号】：一期横跨多个比赛日、编号跨期重复，故绝不按日期推期号；
    期号由上次命中行带出并写回 markets.bd.period（facts 不可变，台账自持 provenance）。
"""
from __future__ import annotations

import argparse
import collections
import difflib
import gzip
import json
import re
import socket
import urllib.error
import urllib.request

BJDC = "https://trade.500.com/bjdc/"
BJDC_SF = "https://trade.500.com/bjdcsf/"
UA = ("Mozilla/5.0 (Linux; Android 13) AppleWebKit/537.36 (KHTML, like Gecko) "
      "Chrome/120.0 Mobile Safari/537.36")
PERIOD_DEPTH = 2
WATER_MIN, WATER_MAX = 0.20, 14.0
JOIN_MIN, JOIN_DAYS = 1.3, 1
NUM_NAME_MIN, NUM_DAYS = 0.6, 2
SRC_TAG = "odds500_bjdc"

QUARTER = {0: "平手", 0.25: "平手/半球", 0.5: "半球", 0.75: "半球/一球",
           1.0: "一球", 1.25: "一球/球半", 1.5: "球半", 1.75: "球半/两球",
           2.0: "两球", 2.25: "两球/两球半", 2.5: "两球半", 3.0: "三球"}

NAME_ALIAS = {
    "阿爾傑什": "阿格斯", "法爾肯貝裏": "法爾肯堡", "厄斯特松德": "奧斯特桑斯",
    "卡普芬貝格": "卡芬堡", "阿姆施泰滕": "阿姆斯特頓", "佈雷流浪者": "佈雷",
    "條約聯": "特瑞特聯", "葡萄牙體育": "里斯本", "布瑞恩斯": "法蘭波壘斯",
    "沙特亞運男足": "沙特阿拉伯", "科威特亞運男足": "科威特",
    "卡塔爾亞運男足": "卡塔爾", "烏茲別克亞運男足": "烏茲別克斯坦",
    "布魯日NXT": "布魯日", "布魯日B": "布魯日", "根特預備": "根特", "根特B": "根特",
    "安德萊赫特預備": "安德萊赫特", "安德萊赫特B": "安德萊赫特",
}

try:
    from opencc import OpenCC
    _S2T = OpenCC("s2t")
    _T2S = OpenCC("t2s")
except Exception:                                     # opencc 缺失时原文比较
    _S2T = _T2S = None


# ── 网络 ────────────────────────────────────────────────────────────────
def get(url, retries=3, backoff=3.0):
    """GET → 文本（gzip 自动解，utf-8/gbk 双解码）。宽松超时，DNS 挂只抛错不断链。"""
    last = None
    for i in range(retries):
        req = urllib.request.Request(url, headers={"User-Agent": UA,
                                                   "Referer": "https://trade.500.com/"})
        try:
            with urllib.request.urlopen(req, timeout=45) as r:
                raw = r.read()
            if raw[:2] == b"\x1f\x8b":
                raw = gzip.decompress(raw)
            try:
                return raw.decode("utf-8")
            except UnicodeDecodeError:
                return raw.decode("gbk", errors="replace")
        except (urllib.error.URLError, socket.gaierror, OSError, TimeoutError) as e:
            last = e
            if i < retries - 1:
                import time
                time.sleep(backoff * (i + 1))
    raise RuntimeError(f"get failed: {url}: {last}")


def _js_val(blob, key):
    m = re.search(rf"{key}:\s*'([^']*)'", blob)
    return m.group(1) if m else ""


def _sp_of(tr, outcome):
    """取「胜/平/负」列指数（北单官方赔率）；停售/完赛 500 会撤掉 → 返回 ''。
    注意：页面 pjoz class 是欧赔平均(带水位)，不是北单指数，严禁用。"""
    m = re.search(r'value="%s"[\s\S]{0,300}?<span class="sp_value[^"]*">([\d.]+)<' % outcome, tr)
    return m.group(1) if m else ""


def _period_of(html):
    m = re.search(r'period\s*:\s*"(\d+)"', html)
    return m.group(1) if m else ""


def parse_rq_row(tr, per=""):
    """让球胜平负 <tr> → row（纯函数，可离线测）"""
    fm = re.search(r'fid="(\d+)"', tr)
    vm = re.search(r'value="\{([^}]*)\}"', tr)
    if not (fm and vm):
        return None
    v = vm.group(1)
    sps = [_sp_of(tr, x) for x in ("胜", "平", "负")]
    cm = re.search(r'class="chnum">(\d+)<', tr)
    return {"fid": fm.group(1),
            "league": _js_val(v, "leagueName"), "home": _js_val(v, "homeTeam"),
            "away": _js_val(v, "guestTeam"), "date": _js_val(v, "scheduleDate"),
            "time": _js_val(v, "endTime").split(" ")[-1],
            "hcp": _js_val(v, "rangqiuNum"), "sp": sps if all(sps) else [],
            "num": cm.group(1) if cm else _js_val(v, "index"), "period": per}


def fetch_rangqiu(expect=""):
    """让球胜平负 → {fid: row}; num = 期号内场次编号"""
    t = get(BJDC + (f"?expect={expect}" if expect else ""))
    per = _period_of(t)
    out = {}
    for tr in re.findall(r'<tr class="vs_lines[^"]*".*?</tr>', t, re.S):
        r = parse_rq_row(tr, per)
        if r:
            out[r["fid"]] = r
    return out


def parse_sf_row(tr):
    """胜负过关 <tr> → row（纯函数，可离线测）；非足球（篮球 ±两位数分差）返回 None"""
    a = dict(re.findall(r'(\w+)="([^"]*)"', tr.split(">")[0]))
    if not a.get("fid"):
        return None
    if a.get("matchtype") != "足球":
        return None
    sps = re.findall(r'data-type="sf" value="\d+" data-sp="([\d.]+)"', tr)
    return {"fid": a["fid"], "home": a.get("homesxname", ""), "away": a.get("awaysxname", ""),
            "league": a.get("lg", "").replace("足球-", ""),
            "time": a.get("pendtime", "").split(" ")[-1], "num": a.get("ordernum", ""),
            "period": a.get("pdate", ""), "date": a.get("gdate", ""),
            "rq": a.get("rq", ""), "sp": sps}


def fetch_sf(expect=""):
    """胜负过关 → {fid: row}"""
    t = get(BJDC_SF + (f"?expect={expect}" if expect else ""))
    out = {}
    for tr in re.findall(r'<tr[^>]*fid="\d+".*?</tr>', t, re.S):
        r = parse_sf_row(tr)
        if r:
            out[r["fid"]] = r
    return out


def fetch_pool(depth=PERIOD_DEPTH):
    """多期池：当期 + 前一期（前一期拉不到就停）→ [(期号, rq, sf), ...]"""
    rq0, sf0 = fetch_rangqiu(), fetch_sf()
    cur = next((str(r.get("period")) for r in list(rq0.values()) + list(sf0.values())
                if r.get("period")), "")
    out = [(cur, rq0, sf0)]
    p = cur
    for _ in range(max(0, depth - 1)):
        if not p.isdigit():
            break
        p = str(int(p) - 1)
        try:
            rq, sf = fetch_rangqiu(p), fetch_sf(p)
        except Exception:
            break
        if not rq and not sf:
            break
        out.append((p, rq, sf))
    return out


def merge_pool(pool):
    rq, sf = {}, {}
    for _, a, b in pool:
        rq.update(a)
        sf.update(b)
    return rq, sf


# ── 纯函数 ──────────────────────────────────────────────────────────────
def hcp_text(v):
    """让球数 → 展示文本（正数=主队受让，负数=主队让球），与存量口径一致"""
    try:
        v = float(v)
    except (TypeError, ValueError):
        return ""
    if abs(v) < 1e-9:
        return "平手"
    name = QUARTER.get(abs(v), f"{abs(v):g}球")
    return ("受让" + name) if v > 0 else name


def water(sp):
    """固定赔率 → 水位(SP-1)；越界/非法 → None（区间外=未开售占位，实测有 1.03/31.00）"""
    try:
        w = float(sp) - 1.0
    except (TypeError, ValueError):
        return None
    return w if WATER_MIN <= w <= WATER_MAX else None


def canon(h):
    """canonical 盘口：主让为正。500 的 rangqiuNum 正数=主队受让，故取负。"""
    try:
        v = -float(h)
    except (TypeError, ValueError):
        return None
    return 0.0 if abs(v) < 1e-9 else v


def build_bd(rq_row, sf_row):
    """(让球胜平负行, 胜负过关行) → markets['bd'] 载荷（开盘=让球胜平负 / 即时=胜负过关）"""
    m = {"open": None, "cur": None, "src": SRC_TAG}
    if rq_row and len(rq_row.get("sp") or []) >= 3:
        h, a = water(rq_row["sp"][0]), water(rq_row["sp"][2])
        if h is not None and a is not None:
            v = rq_row.get("hcp")
            m["open"] = {"home": round(h, 2), "away": round(a, 2),
                         "handicap": canon(v), "handicap_raw": v,
                         "handicap_text": hcp_text(v),
                         "draw": round(float(rq_row["sp"][1]) - 1.0, 2),
                         "push": True}
    if sf_row and len(sf_row.get("sp") or []) >= 2:
        h, a = water(sf_row["sp"][0]), water(sf_row["sp"][1])
        if h is not None and a is not None:
            v = sf_row.get("rq")
            m["cur"] = {"home": round(h, 2), "away": round(a, 2),
                        "handicap": canon(v), "handicap_raw": v,
                        "handicap_text": hcp_text(v)}
    row = rq_row or sf_row or {}
    m["period"] = str(row.get("period") or "")
    m["num"] = str(row.get("num") or "")
    # 让球数在停售/完赛后仍留页，SP 会被撤 → 盘口照补，水位缺失
    hcp = (sf_row or {}).get("rq") or (rq_row or {}).get("hcp")
    head = m["cur"] or m["open"]
    if head:
        m["handicap"], m["handicap_raw"] = head["handicap"], head["handicap_raw"]
    elif hcp not in (None, ""):
        m["handicap"], m["handicap_raw"] = canon(hcp), hcp
        m["handicap_text"] = hcp_text(hcp)
        m["price_missing"] = True
    return m


def _norm(s):
    s = _T2S.convert(s or "") if _T2S else (s or "")
    s = _S2T.convert(s) if _S2T else s
    s = re.sub(r"[\s\(\)（）·.\-]|FC|fc|队|隊|U23|女足", "", s)
    return NAME_ALIAS.get(s, s)


def sim(a, b):
    a, b = _norm(a), _norm(b)
    if not a or not b:
        return 0.0
    if a == b:
        return 1.0
    if a in b or b in a:
        return 0.9
    return difflib.SequenceMatcher(None, a, b).ratio()


def _day_diff(d1, d2):
    import datetime
    try:
        return (datetime.datetime.strptime((d2 or "")[:10], "%Y-%m-%d") -
                datetime.datetime.strptime((d1 or "")[:10], "%Y-%m-%d")).days
    except ValueError:
        return None


def _bd_num(fact):
    m = re.search(r"(\d+)", str((fact.get("ids") or {}).get("beidan_no") or ""))
    return (m.group(1).lstrip("0") or "0") if m else ""


def join_rows(rows, facts):
    """500 行 → facts 一对一择优。返回 {fid: row}。

    ① 期号+场次编号精确配对：期号两侧都有则须相同，日期差 ≤2 天，队名相似度和 ≥0.6；
    ② 编号缺失/落空 → 退回 (队名相似度和 ≥1.3, 日期 ±1 天) 模糊匹配。
    """
    by_num = collections.defaultdict(list)
    for r in rows:
        by_num[str(r.get("num") or "").lstrip("0") or "0"].append(r)
    used = set()
    joined = {}
    rest = []
    for f in facts:
        n = _bd_num(f)
        per = str(((f.get("markets") or {}).get("bd") or {}).get("period") or "")
        cands = [r for r in by_num.get(n, []) if r["fid"] not in used]
        if per:
            cands = [r for r in cands if str(r.get("period")) == per]
        best, bs = None, 0.0
        for r in cands:
            dd = _day_diff(f.get("date"), r.get("date"))
            if dd is None or abs(dd) > NUM_DAYS:
                continue
            s = sim(f.get("home"), r["home"]) + sim(f.get("away"), r["away"])
            if s >= NUM_NAME_MIN and s > bs:
                best, bs = r, s
        if best:
            joined[f["fid"]] = best
            used.add(best["fid"])
        else:
            rest.append(f)
    for f in rest:
        best, bs = None, 0.0
        for r in rows:
            if r["fid"] in used:
                continue
            dd = _day_diff(f.get("date"), r.get("date"))
            if dd is None or abs(dd) > JOIN_DAYS:
                continue
            s = sim(f.get("home"), r["home"]) + sim(f.get("away"), r["away"])
            if s >= JOIN_MIN and s > bs:
                best, bs = r, s
        if best:
            joined[f["fid"]] = best
            used.add(best["fid"])
    return joined


def attach_bd(facts, rows, joined=None):
    """把北单盘口写进 facts 的 markets['bd']；只补缺、不覆写、冲突只计数。"""
    joined = joined if joined is not None else join_rows(rows, facts)
    st = {"matched": 0, "filled": 0, "conflict": 0, "same": 0, "no_price": 0}
    for f in facts:
        r = joined.get(f["fid"])
        if not r:
            continue
        payload = r.get("_bd") or r
        st["matched"] += 1
        if not payload or payload.get("handicap") is None:
            st["no_price"] += 1
            continue
        mk = f.setdefault("markets", {})
        old = mk.get("bd") or {}
        if old.get("handicap") is not None:
            if abs(float(old["handicap"]) - float(payload["handicap"])) < 1e-9:
                st["same"] += 1
            else:
                st["conflict"] += 1                # 旧值保留，只计数
            continue
        mk["bd"] = payload
        st["filled"] += 1
    return st


# ── 编排 ────────────────────────────────────────────────────────────────
def gather(facts, depth=PERIOD_DEPTH):
    """联网抓多期 → 合并成行列表（带 _bd 载荷）→ 与 facts 对齐 → 落 markets.bd"""
    pool = fetch_pool(depth)
    rq, sf = merge_pool(pool)
    rows = []
    for fid, a in rq.items():
        b = sf.get(fid)
        payload = build_bd(a, b)
        rows.append({"fid": fid, "league": a.get("league"), "home": a.get("home"),
                     "away": a.get("away"), "date": a.get("date"), "time": a.get("time"),
                     "num": a.get("num") or (b or {}).get("num"),
                     "period": a.get("period") or (b or {}).get("period"),
                     "_bd": payload})
    joined = join_rows(rows, facts)
    st = attach_bd(facts, rows, joined)
    st["periods"] = [p for p, _, _ in pool]
    st["rows"] = len(rows)
    return rows, st


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--date", default="", help="按日筛 facts (YYYY-MM-DD)")
    ap.add_argument("--depth", type=int, default=PERIOD_DEPTH)
    ap.add_argument("--out", default="")
    a = ap.parse_args()
    import glob
    import os
    snaps = sorted(glob.glob("ingest/snapshots/matches_*.json"))
    if a.date:
        snaps = [s for s in snaps if a.date.replace("-", "") in s]
    if not snaps:
        print("无快照")
        return
    doc = json.load(open(snaps[-1]))
    facts = doc.get("facts") or doc
    facts = [f for f in facts if a.date in (f.get("date") or "")] if a.date else facts
    rows, st = gather(facts, a.depth)
    print(f"北单源: facts={len(facts)} 期={st['periods']} 行={st['rows']} "
          f"对齐={st['matched']} 补缺={st['filled']} 一致={st['same']} "
          f"冲突={st['conflict']} 无价={st['no_price']}")
    if a.out:
        json.dump({"stats": st, "rows": rows}, open(a.out, "w"), ensure_ascii=False)
        print("已落盘:", os.path.abspath(a.out))


if __name__ == "__main__":
    main()
