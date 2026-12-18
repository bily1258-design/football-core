"""ingest/build_snapshot.py — 一键：多源 → 归一 → 去重 → 逐日不可变快照 + football.db

用法:
  python3 -m ingest.build_snapshot --since 2026-11-01 --until 2026-12-17
  python3 -m ingest.build_snapshot --since 2026-11-01 --force     # 覆盖已存在快照
"""
from __future__ import annotations

import argparse
import datetime
import json
import sys
from collections import OrderedDict
from pathlib import Path

from ingest.align import dedup, normalize
from ingest.sources import legacy_bridge as LB
from ingest.snapshots import writer

ROOT = Path(__file__).resolve().parent.parent


def _net_facts(date, workers=6):
    """真联网日更路径：zqdc(赛程/编号/比分+平博欧赔) → odds500 亚盘 → beidan500 北单盘口。
    只覆盖「当前在售窗口」(bfdata 是滚动当日页)，历史存量仍由 legacy 一次性提供。"""
    from ingest.sources import beidan500, odds500, zqdc
    rows = zqdc.fetch_day(date, workers=workers)
    facts = normalize.normalize_results(zqdc.as_doc(rows), bd_by_key={}, jz_by_sid={})
    st = {"date": date, "rows": len(rows), "facts": len(facts)}
    try:
        st["ah"] = odds500.attach_ah(facts, odds500.fetch_window(date))
    except Exception as e:                        # 网络抖动只记 anomalies，不断流
        st["ah_err"] = f"{type(e).__name__}: {e}"
    try:
        bd_rows, bd_st = beidan500.gather(facts)
        st["bd"] = dict(beidan500.attach_bd(facts, bd_rows), **bd_st)
    except Exception as e:
        st["bd_err"] = f"{type(e).__name__}: {e}"
    return facts, st


def _hist_docs(date, rows):
    """历史日 500 行 → facts doc（纯映射，离线可测）；缺的字段一律 None，不造假。"""
    out = []
    for r in rows:
        o = r.get("odds") or []
        out.append({
            "fid": r["fid"], "date": date, "match_time": r.get("match_time") or date,
            "league": r["league"], "home_team": r["home"], "away_team": r["away"],
            "score": r.get("score"),
            "odds_win": o[0] if len(o) == 3 else None,
            "odds_draw": o[1] if len(o) == 3 else None,
            "odds_loss": o[2] if len(o) == 3 else None,
        })
    return out


def _net_facts_hist(date, workers=4):
    """历史日真联网路径：500 完场页(场次/比分/让球文本) + 500 ouzhi(平均初盘/即时欧赔)。

    为什么不是 titan 完场页(overpage)：它只有亚让盘、**没有欧赔**（titan 1x2d 对完赛场次
    返 n_rows=0），而历史回测的 EV 少不了欧赔；500 ouzhi 对已完赛场次仍给 44 家均值。
    两源 fid 空间不同、队名写法差异大（归一化后 301 场只配上 57 场）→ 不做跨源对齐，
    历史日统一用 500 fid 空间；overpage 降级为兜底（wc500 抓空/报错时启用）。
    给不到的照实留空（不造假）：亚盘水位、竞彩编号、北单期号、HKJC。
    """
    from ingest.sources import odds500, wc500

    rows = wc500.fetch_done(date)
    src = "500_wanchang"
    if not rows:                                   # 兜底：titan 完场页（无欧赔）
        from ingest.sources import overpage
        prev = (datetime.date.fromisoformat(date) - datetime.timedelta(days=1)).isoformat()
        rows, src = [], "titan_over_page"
        for pg in (prev, date):
            try:
                got = overpage.fetch_over(pg)
            except Exception:
                got = []
            rows += [{"fid": r["fid"], "league": r["league"], "time": "",
                      "home": r["home"], "away": r["away"], "score": r["score"],
                      "hdp": "", "odds_open": None, "odds": None,
                      "match_time": r["match_time"]}
                     for r in got if (r.get("match_time") or "").startswith(date)]
    else:
        rows, ost = wc500.attach_odds(rows, workers=workers)
        for r in rows:
            r["match_time"] = (date + " " + r["time"]) if r.get("time") else date

    docs = _hist_docs(date, rows)
    facts = normalize.normalize_results({"matches": docs}, bd_by_key={}, jz_by_sid={})
    by_fid = {r["fid"]: r for r in rows}
    n_ah = n_o = 0
    for f in facts:
        r = by_fid.get(str(f.get("fid"))) or {}
        mk = f.setdefault("markets", {})
        ah = r.get("ah")
        if ah:                                     # 500 亚盘页平均值（16 家）：主水/盘口/客水
            mk["ah"] = {"handicap": ah["handicap"], "handicap_raw": ah["handicap_raw"],
                        "home_water": ah["home_water"], "away_water": ah["away_water"],
                        "src": src}
            n_ah += 1
        v = odds500.handicap_line(r.get("hdp")) if r.get("hdp") else None
        if v is not None and "ah" not in mk:
            # 500 文本符号 = 主让为正；facts 口径也是主让为正，raw 保留「主让为负」原始号
            mk["ah"] = {"handicap": v, "handicap_raw": -v, "src": src}
            n_ah += 1
        op = r.get("odds_open") or []
        if len(op) == 3 and (mk.get("1x2") or {}).get("odds"):
            mk["1x2"]["open"] = list(op)
        od = (mk.get("1x2") or {}).get("odds") or []
        if len(od) == 3 and all(x is not None for x in od):
            n_o += 1
        f["src"] = src
    st = {"date": date, "src": src, "rows": len(rows), "facts": len(facts),
          "odds_1x2": n_o, "ah": n_ah, "score": sum(1 for r in rows if r.get("score"))}
    return facts, st


def _enrich_live(facts):
    """给「在售窗口」的存量 facts 增补真联网市场：markets.hk(HKJC 主客和) + markets.jz(500 竞彩让球)。

    只增不覆写（attach 函数自带 只补缺 + conflict 计数）；只碰 date >= 今天-2 的场次，
    历史 facts 一个字节都不动。非确定性：只用于「一次性补齐」，不参与 legacy 可重放口径。
    """
    from datetime import date as _d, timedelta as _td
    from ingest.sources import hkjc, odds500

    st = {"floor_date": (_d.today() - _td(days=2)).isoformat()}
    rec = [f for f in facts if (f.get("date") or "") >= st["floor_date"]]
    st["rec"] = len(rec)
    if not rec:
        return st
    # 竞彩池扩容：bfdata 在售窗口里带竞彩编号、但存量 facts 没有的场次，补进事实层（jz 频道唯一取数口）
    try:
        from ingest.sources import zqdc
        added = {}
        for d in sorted({f.get("date") for f in rec if (f.get("date") or "") >= st["floor_date"]}):
            net_rows = zqdc.fetch_day(d, workers=6)
            have = {str(f.get("fid")) for f in rec if f.get("date") == d}
            new_rows = [r for r in net_rows
                        if str(r.get("fid")) not in have and r.get("date") == d
                        and (r.get("jingcai_no") or "")]
            if not new_rows:
                added[d] = 0
                continue
            nf = normalize.normalize_results(zqdc.as_doc(new_rows), bd_by_key={}, jz_by_sid={})
            facts.extend(nf)
            rec.extend(nf)
            added[d] = len(nf)
        st["pool_added"] = added
    except Exception as e:
        st["pool_err"] = f"{type(e).__name__}: {e}"
    st["rec_after_pool"] = len(rec)
    # 沉淀：把上一版在售日快照里已抓到的 markets 带过来。真联网数据不可重取（开赛后 500 让球盘/
    # HKJC 会撤下），而 legacy 重建每次都是从旧仓 JSON 重算 → 不带过来则「日更累积」等于每轮清零。
    try:
        import json as _json
        from ingest.snapshots import writer as _w
        carried = 0
        for d in sorted({f.get("date") for f in rec if f.get("date")}):
            p = _w.SNAP_DIR / f"matches_{d.replace('-', '')}.json"
            if not p.exists():
                continue
            prior = {str(r.get("fid")): (r.get("markets") or {})
                     for r in (_json.loads(p.read_text(encoding="utf-8")).get("facts") or [])}
            for f in rec:
                if f.get("date") != d:
                    continue
                pm = prior.get(str(f.get("fid"))) or {}
                if not pm:
                    continue
                mk = f.setdefault("markets", {})
                for k, v in pm.items():
                    if k not in mk and isinstance(v, dict):
                        mk[k] = v
                        carried += 1
        st["carried"] = carried
    except Exception as e:
        st["carry_err"] = f"{type(e).__name__}: {e}"
    try:
        got, errs = hkjc.fetch_many([f.get("fid") for f in rec], workers=6)
        st["hk"] = dict(hkjc.attach_hkjc(rec, got or []), fetch_err=len(errs or []),
                        fetched=len(got or []))
    except Exception as e:
        st["hk_err"] = f"{type(e).__name__}: {e}"
    try:
        for d in sorted({f.get("date") for f in rec if f.get("date")}):
            sub = [f for f in rec if f.get("date") == d]
            st.setdefault("jz", {})[d] = odds500.attach_ah(sub, odds500.fetch_window(d))
    except Exception as e:
        st["jz_err"] = f"{type(e).__name__}: {e}"
    return st


def build(since=None, until=None, force=False, write_db=True, source="legacy", enrich=False):
    net_stats = []
    if source == "net":
        from datetime import date as _d, timedelta
        d0 = since or _d.today().isoformat()
        d1 = until or d0
        cur, end = _d.fromisoformat(d0), _d.fromisoformat(d1)
        facts, wm, rebuilt = [], None, []
        while cur <= end:
            if cur.isoformat() < _d.today().isoformat():
                # bfdata(实时页)只覆盖今天±1（昨日只剩 ~2 场残留）：历史日一律走完场页（~230-300 场/日），
                # 别退化成空，也别回旧仓 results.json
                fs, st = _net_facts_hist(cur.isoformat())
            else:
                fs, st = _net_facts(cur.isoformat())
            rebuilt.append(cur.isoformat())
            facts.extend(fs)
            net_stats.append(st)
            cur += timedelta(days=1)
        from ingest.align import form as formmod
        tl = formmod.load_history(exclude_dates=rebuilt)   # 不用被重建日做历史，防自污染
        st_form = formmod.attach_form(facts, tl)
        net_stats.append({"form": st_form})
        n_all = len(facts)
    else:
        res = LB.read_results()
        bd = normalize.bd_handicaps(LB.read_bjdc_pool())
        jz = normalize.jz_handicaps(LB.read_jingcai_onsale())
        wm = LB.watermark()
        facts = normalize.normalize_results(res, bd_by_key=bd, jz_by_sid=jz)
        n_all = len(facts)
    if since:
        facts = [f for f in facts if (f.get("date") or "") >= since]
    if until:
        facts = [f for f in facts if (f.get("date") or "") <= until]
    kept, dropped = dedup.dedup_same_match(facts)
    # --enrich 对两条路径都生效：net 路径的 _net_facts 只给 zqdc(欧赔/编号/比分)+500亚盘+北单，
    # 缺 markets.hk(HKJC)、竞彩池扩容、以及「上一版快照已抓到的 markets 沉淀(carried)」。
    # 少了这几个，换成 --source net 的日更会一夜之间丢掉 hk/jz 覆盖（开赛后 500/HKJC 撤盘，补不回来）。
    en_st = _enrich_live(kept) if enrich else None

    by_date = OrderedDict()
    for f in kept:
        by_date.setdefault(f.get("date"), []).append(f)
    # 在售日（>= floor_date）允许覆写：enrich 走真联网、内容非确定；历史日一律不可变
    floor = (en_st or {}).get("floor_date") or "9999-99-99"
    snaps = [writer.write_snapshot(d, rows, watermark=wm,
                                   force=force or (en_st is not None and d >= floor))
             for d, rows in by_date.items()]

    report = {"total_in_source": n_all, "in_window": len(facts), "after_dedup": len(kept),
              "source": source, "net": net_stats or None, "enrich": en_st,
              "dropped_dups": len(dropped), "dates": len(by_date),
              "watermark": wm,
              "snapshots": {"written": sum(1 for s in snaps if s["status"] == "written"),
                            "unchanged": sum(1 for s in snaps if s["status"] == "unchanged"),
                            "refused": sum(1 for s in snaps if s["status"] == "refused_immutable")},
              "refused_dates": [s["date"] for s in snaps if s["status"] == "refused_immutable"],
              "market_coverage": {}}
    for f in kept:
        for k in (f.get("markets") or {}):
            report["market_coverage"][k] = report["market_coverage"].get(k, 0) + 1
    if write_db:
        from ingest import db as dbmod
        report["db"] = dbmod.load_facts(kept, run_meta={"watermark": wm, "since": since, "until": until})
    (ROOT / "dist").mkdir(exist_ok=True)
    (ROOT / "dist" / "ingest_report.json").write_text(json.dumps(report, ensure_ascii=False, indent=1))
    return report


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--since")
    ap.add_argument("--until")
    ap.add_argument("--force", action="store_true")
    ap.add_argument("--no-db", action="store_true")
    ap.add_argument("--source", choices=("legacy", "net"), default="legacy",
                    help="legacy=旧仓 JSON 存量(历史)；net=真联网当日窗口(日更)")
    ap.add_argument("--enrich", action="store_true",
                    help="给在售窗口(>=今天-2)的 facts 增补 markets.hk(HKJC)/竞彩池扩容/carried 沉淀（legacy 与 net 两路径都生效）")
    a = ap.parse_args(argv)
    r = build(a.since, a.until, a.force, write_db=not a.no_db, source=a.source, enrich=a.enrich)
    print(json.dumps({k: v for k, v in r.items() if k != "snapshots"}, ensure_ascii=False))
    print(json.dumps(r["snapshots"], ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
