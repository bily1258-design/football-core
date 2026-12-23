"""evaluate/backtest/star_hist.py — 用 bd_history 回填的「让球数」给 bd / hg 做星级标定。

背景：bd / hg 两个频道的可评样本一直是「5 天 185 行」——500 已经撤掉历史期的北单 SP
（水位回填不了），但让球数仍在页面上（ingest/backfill_bd.py 回填到 bd_history）。
bd / hg 的方向与星级只由让球数 + λ 决定，水位只进 EV → 用让球数就能把样本拉到 5 个月。

口径：
  * 概率/星级只走生产 compute.predict.channels.predict_fact（不自己重算概率）；
  * 星级取 _star_of_raw（**去掉 star_cap**，否则 bd/hg 被封顶 ★1，看不到底层分档）；
  * 命中判定复用 calibrate_thresholds._hit；
  * 只用 facts 里已存在的 markets；缺 bd.open / bd.cur 时按 bd_history 的让球数补上，
    且优先用生产已有的（有 SP 的那部分），回填只补空。
"""
from __future__ import annotations

import argparse
import copy
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from evaluate.backtest.calibrate_thresholds import _hit, _score     # noqa: E402
from ingest import db as dbmod                                     # noqa: E402


def hist_map():
    """fid → (bd_hcp, hg_hcp)（只取有让球数的行）"""
    c = dbmod.conn()
    out = {}
    try:
        for fid, bd, hg in c.execute("SELECT fid, bd_hcp, hg_hcp FROM bd_history"):
            out[str(fid)] = (bd, hg)
    except Exception as e:                      # 表缺/查询失败必须喊出来，否则 n=0 静默假结论
        print("!! bd_history 读失败（先跑 ingest/backfill_bd.py）: %s" % e)
        raise
    if not out:
        print("!! bd_history 为空（先跑 ingest/backfill_bd.py）")
    return out


def rows_of(channel, since, until):
    from compute.predict import channels as ch_mod
    from compute.predict import stars as star_mod
    hmap = hist_map()
    facts = dbmod.facts_from_db(since, until)
    rows, sk = [], {"no_score": 0, "no_bd": 0, "skip": 0, "backfilled": 0, "had_price": 0}
    for f0 in facts:
        sc = _score(f0.get("score") or "")
        if not sc:
            sk["no_score"] += 1
            continue
        f = copy.copy(f0)
        mk = copy.deepcopy(f0.get("markets") or {})
        f["markets"] = mk
        if not isinstance(mk, dict):                        # markets 结构异常：整行跳过，别拿没有盘口的行打分
            sk["no_markets"] = sk.get("no_markets", 0) + 1
            continue
        bd = mk.setdefault("bd", {})
        have = hmap.get(str(f.get("fid")))
        if have:
            bd_hcp, hg_hcp = have
            if channel == "bd":
                if (bd.get("open") or {}).get("handicap") is None and bd_hcp is not None:
                    bd["open"] = {"handicap": bd_hcp, "handicap_raw": bd_hcp,
                                  "src": "backfill_bd"}
                    sk["backfilled"] += 1
                elif (bd.get("open") or {}).get("handicap") is not None:
                    sk["had_price"] += 1
            elif channel == "hg":
                if (bd.get("cur") or {}).get("handicap") is not None:
                    sk["had_price"] += 1                      # 本来就有水位，才算 had_price
                elif hg_hcp is not None:
                    bd["cur"] = {"handicap": hg_hcp, "handicap_raw": hg_hcp,
                                 "src": "backfill_bd"}
                    sk["backfilled"] += 1
        rec = (ch_mod.predict_fact(f, channels=(channel,)).get("channels") or {}).get(channel) or {}
        if rec.get("status") != "ok":
            sk["skip"] += 1
            continue
        p = rec.get("prob")
        hit = _hit(channel, rec, sc)
        if p is None or hit is None:
            sk["skip"] += 1
            continue
        raw = star_mod._star_of_raw(channel, float(p), None)
        rows.append((float(p), int(raw), int(hit)))
    return rows, sk


def z2(k1, n1, k2, n2):
    if not n1 or not n2:
        return None                             # 空档 = 无样本，不是「无差异」
    p1, p2 = k1 / n1, k2 / n2
    p = (k1 + k2) / (n1 + n2)
    se = (p * (1 - p) * (1 / n1 + 1 / n2)) ** 0.5
    return (p1 - p2) / se if se else 0.0


def report(channel, rows, sk):
    by = {}
    for p, s, h in rows:
        b = by.setdefault(s, [0, 0])
        b[0] += 1
        b[1] += h
    n = len(rows)
    hit = sum(h for _, _, h in rows) / n if n else 0
    print(f"== {channel} n={n} overall={hit:.3f}  {json.dumps(sk, ensure_ascii=False)}")
    stars = sorted(by)
    for s in reversed(stars):
        cnt, h = by[s]
        print(f"   ★{s} n={cnt:5d} hit={h / cnt * 100:.1f}%")
    zs = []
    for i in range(len(stars) - 1):
        lo, hi = stars[i], stars[i + 1]
        z = z2(by[hi][1], by[hi][0], by[lo][1], by[lo][0])
        zs.append({"hi": hi, "lo": lo, "z": (round(z, 2) if z is not None else None)})
    print("   z_adjacent", zs)
    ps = sorted(p for p, _, _ in rows)
    if not ps:                                  # 空样本直接返回，别在 drop>0 时 IndexError
        print("   (空样本，跳过地板扫描)")
        return {"n": 0, "overall": 0.0, "tiers": {}, "z": zs}
    for drop in (0, 5, 10, 15, 20, 30, 40):
        cut = -1 if drop == 0 else ps[int(n * drop / 100)]
        keep = [(p, h) for p, _, h in rows if p >= cut]
        if not keep:
            continue
        h = sum(x[1] for x in keep) / len(keep)
        print(f"   drop {drop:2d}% cut={cut:.4f} n={len(keep):5d} hit={h * 100:.1f}%")
    return {"n": n, "overall": hit, "tiers": {str(k): v for k, v in by.items()}, "z": zs}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--since", required=True)
    ap.add_argument("--until", required=True)
    ap.add_argument("--channels", default="bd,hg")
    ap.add_argument("--out", default="")
    a = ap.parse_args()
    out = {}
    for ch in [c.strip() for c in a.channels.split(",") if c.strip()]:
        rows, sk = rows_of(ch, a.since, a.until)
        out[ch] = report(ch, rows, sk)
        out[ch]["skipped"] = sk
    if a.out:
        Path(a.out).write_text(json.dumps(out, ensure_ascii=False, indent=1))
        print("written", a.out)


if __name__ == "__main__":
    main()
