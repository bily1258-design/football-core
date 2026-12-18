"""ingest/sources/overpage.py — titan007 完场页（按日期）→ 历史场次列表。

URL：https://bf.titan007.com/football/Over_YYYYMMDD.htm（gb2312）

为什么要它：bfdata（当日实时页）只覆盖今天±1，历史日场次列表原本只能靠旧仓
results.json（legacy_bridge）。完场页 per-date 可取回 fid(sId)/联赛/时间/主客/
全场比分/半场比分/亚让盘/大小球，是历史日的事实层一手来源。

字段口径：
  * fid = 行上的 sId（== titan fid == bfdata sid）
  * match_time = 'YYYY-MM-DD HH:MM'（页面只给 'D日HH:MM'，日期用请求日补）
  * score = 全场比分原文 'H-A'；半场放 half_score
  * ah 让球：取 hdp 的 val（源符号 = 主让为负），交给 normalize.canon_handicap 翻正
"""
from __future__ import annotations

import datetime
import re
import urllib.request

UA = "Mozilla/5.0 (Linux; Android 13) AppleWebKit/537.36"
OVER = "https://bf.titan007.com/football/Over_{ymd}.htm"

_TIMEOUT = 25


def _get(url: str, timeout: int = _TIMEOUT, retries: int = 2):
    last = None
    for _ in range(retries + 1):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": UA})
            with urllib.request.urlopen(req, timeout=timeout) as r:
                return r.read()
        except Exception as e:  # noqa: BLE001
            last = e
    raise RuntimeError(f"overpage get failed {url}: {last}")


def _clean(x: str) -> str:
    x = re.sub(r"<[^>]+>", " ", x)
    x = x.replace("&nbsp;", " ")
    x = re.sub(r"\[[^\]]*\]", "", x)
    x = re.sub(r"\([^)]*\)", "", x)
    return re.sub(r"\s+", " ", x).strip()


def parse_over_page(html: str, date: str) -> list[dict]:
    """date: 'YYYY-MM-DD'。返回历史场次列表（不改符号、不翻译联赛）。"""
    rows = []
    for tr in re.findall(r"<tr[^>]*>.*?</tr>", html, re.DOTALL | re.IGNORECASE):
        m_fid = re.search(r"sId=['\"]?(\d{4,9})", tr, re.IGNORECASE)
        if not m_fid:
            continue
        tds = re.findall(r"(<td[^>]*>)(.*?)</td>", tr, re.DOTALL | re.IGNORECASE)
        if len(tds) < 7:
            continue
        tags = [t[0] for t in tds]
        c = [_clean(t[1]) for t in tds]
        hhmm = re.search(r"(\d{1,2})\s*日\s*(\d{1,2}):(\d{2})", c[1] or "")
        mt = ""
        if hhmm:                       # 完场页按「比赛日」分组：12-13 页含 12-14 凌晨场次，必须用日号定真实日期
            day = int(hhmm.group(1))
            y, mo = int(date[:4]), int(date[5:7])
            cand = []
            for dmo in (-1, 0, 1):
                mm, yy = mo + dmo, y
                if mm == 0:
                    mm, yy = 12, y - 1
                elif mm == 13:
                    mm, yy = 1, y + 1
                cand.append((abs(datetime.date(yy, mm, day).toordinal()
                                 - datetime.date(y, mo, int(date[8:10])).toordinal()),
                             f"{yy:04d}-{mm:02d}-{day:02d}"))
            real = min(cand)[1] if cand else date
            mt = f"{real} {int(hhmm.group(2)):02d}:{hhmm.group(3)}"
        hdp = re.search(r"val=['\"]?([-\d.]+)", tags[7]) if len(tags) > 7 else None
        ou = re.search(r"val=['\"]?([-\d.]+)", tags[8]) if len(tags) >8 else None
        score = c[4] if re.match(r"^\d+\s*-\s*\d+$", c[4] or "") else ""
        rows.append({
            "fid": m_fid.group(1),
            "date": date,
            "match_time": mt,
            "league": c[0],
            "status": c[2],
            "home": c[3],
            "away": c[5],
            "score": score,
            "half_score": c[6] if re.match(r"^\d+\s*-\s*\d+$", c[6] or "") else "",
            "handicap_raw": hdp.group(1) if hdp else None,
            "ou_line": ou.group(1) if ou else None,
            "src": "titan_over_page",
        })
    return rows


def fetch_over(date: str, timeout: int = _TIMEOUT) -> list[dict]:
    """抓某日完场页。date: 'YYYY-MM-DD'。"""
    ymd = date.replace("-", "")
    raw = _get(OVER.format(ymd=ymd), timeout=timeout)
    return parse_over_page(raw.decode("gb2312", errors="replace"), date)


def main(argv=None) -> int:
    import sys
    from collections import Counter

    date = (argv or sys.argv[1:] or ["2026-12-14"])[0]
    rows = fetch_over(date)
    print(f"{date} rows {len(rows)}")
    print(Counter(r["status"] for r in rows))
    print(Counter((r["handicap_raw"] or "")[:2] for r in rows).most_common(6))
    for r in rows[:4]:
        print(r)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
