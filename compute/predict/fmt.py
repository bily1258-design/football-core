"""compute/predict/fmt.py — 展示层口径（只做格式化，不做任何概率/星级计算）。

含：
  * handicap_body(h)：canonical 让球（主让为正）→ 中文盘口名（不带让/受让前缀）
  * handicap_cn(h)：带前缀（让X / 受让X / 平手）
  * win_day(date, match_time)：硬护栏 winDayOf = 10:00 ~ 次日 10:00 归属日
  * sales_day(date, match_time)：销售日 12:00 分界（跨日场归前一日）
  * jz_no(jn, date, match_time)：竞彩编号 = 销售日星期 + 3 位编号
  * hhmm(match_time)：比赛时间 HH:MM
"""
from __future__ import annotations

from datetime import datetime, timedelta

_NAMES = {
    0: "平手", 0.25: "平手/半球", 0.5: "半球", 0.75: "半球/一球",
    1: "一球", 1.25: "一球/球半", 1.5: "球半", 1.75: "球半/两球",
    2: "两球", 2.25: "两球/两球半", 2.5: "两球半", 2.75: "两球半/三球",
    3: "三球", 3.25: "三球/三球半", 3.5: "三球半", 3.75: "三球半/四球",
    4: "四球", 4.25: "四球/四球半", 4.5: "四球半", 4.75: "四球半/五球",
    5: "五球", 5.5: "五球半", 6: "六球", 6.5: "六球半", 7: "七球",
}


def handicap_body(h: float) -> str:
    """canonical 让球（主让为正）→ 中文盘口名，去掉方向前缀。"""
    a = round(abs(float(h)) * 4) / 4.0
    return _NAMES.get(a, "%g球" % a)


def handicap_cn(h: float) -> str:
    """canonical（主让为正）→ 中文盘口。0 → 平手；正 → 让X；负 → 受让X。"""
    v = float(h)
    if abs(v) < 1e-9:
        return "平手"
    body = handicap_body(v)
    return ("让" + body) if v > 0 else ("受让" + body)


def hhmm(match_time: str) -> str:
    """'2026-12-18 04:00' → '04:00'；裸 'HH:MM' 原样返回。"""
    s = (match_time or "").strip()
    if not s:
        return ""
    if len(s) <= 5 and ":" in s:
        return s
    try:
        return datetime.strptime(s[:16], "%Y-%m-%d %H:%M").strftime("%H:%M")
    except ValueError:
        return s[11:16] if len(s) >= 16 else s


def win_day(date: str, match_time: str) -> str:
    """winDayOf：10:00 之前开赛归属前一日（窗口 10:00 ~ 次日 10:00）。"""
    if not date:
        return ""
    t = hhmm(match_time)
    if not t or ":" not in t:
        return date
    try:
        hour = int(t.split(":")[0])
    except ValueError:
        return date
    if hour >= 10:
        return date
    try:
        return (datetime.strptime(date, "%Y-%m-%d") - timedelta(days=1)).strftime("%Y-%m-%d")
    except ValueError:
        return date


SALES_CUTOFF_H = 12
_CN_WD = ("周一", "周二", "周三", "周四", "周五", "周六", "周日")


def sales_day(date: str, match_time: str) -> str:
    """销售日：12:00 分界 —— 12:00 之前开赛（跨日场）归前一日。"""
    if not date:
        return ""
    t = hhmm(match_time) or ""
    try:
        hour = int(t.split(":")[0]) if ":" in t else SALES_CUTOFF_H
    except ValueError:
        hour = SALES_CUTOFF_H
    try:
        d = datetime.strptime(date, "%Y-%m-%d")
    except ValueError:
        return date
    if hour < SALES_CUTOFF_H:
        d -= timedelta(days=1)
    return d.strftime("%Y-%m-%d")


def jz_no(jn: str, date: str, match_time: str) -> str:
    """竞彩编号「周一001」：星期一律按 sales_day() 重算，源编号只取数字部分。

    源的 jn 自带星期前缀但那是抓取时的口径，12:00 分界下会错（跨日场归前一日）。
    """
    num = "".join(ch for ch in (jn or "") if ch.isdigit())
    if not num:
        return ""
    sd = sales_day(date, match_time)
    try:
        wd = _CN_WD[datetime.strptime(sd, "%Y-%m-%d").weekday()]
    except ValueError:
        return jn or ""
    return wd + (num if len(num) >= 3 else num.zfill(3))
