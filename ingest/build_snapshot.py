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
    # 口径=比赛日：zqdc 按「竞彩销售日」给 date（周五002 = 12-19 01:00 记在 12-18），
    # 直接用会让同一场同时落在 12-18 与 12-19 两个快照（实测 12-18 有 29 场是 12-19 凌晨场，
    # legacy 快照 39 场里也有 7 场是这种跨界重复）。改按 match_time 定 date，跨界不再重复计。
    for f in facts:
        mt = (f.get("match_time") or "")[:10]
        if mt and mt != f.get("date"):
            f["sale_date"] = f.get("date")
            f["date"] = mt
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
                        # 口径=比赛日：bfdata 按竞彩销售日给 date（周五002 = 12-19 01:00 记在 12-18 页），
                        # 不加这道闸会把同一天凌晨场重复塞进前一天（实测 22 场与 12-19 撞车）。
                        and (r.get("match_time") or "")[:10] == d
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
    # 竞彩全量编号源（titan 竞彩销售页）：补 bfdata 只给「当日窗口 8 场」的缺口。
    # 按 sid==fid 精确对齐（不模糊匹配）；只补缺失字段 + 只补 bfdata 完全没有的竞彩场次。
    try:
        from ingest.sources import jcpage
        jcp = jcpage.fetch(with_odds=True, workers=4)
        jrows = [r for r in jcpage.as_rows(jcp) if (r.get("date") or "") >= st["floor_date"]]
        jz_by = {}
        jz_od_by = {}
        for r in jcp:
            try:
                if r.get("handicap"):
                    jz_by[str(r["fid"])] = float(r["handicap"])
            except (TypeError, ValueError):
                pass
            # 竞彩官方 0 盘胜平负赔率（titan 竞彩页，按 fid 精确对齐）
            o = [r.get("odds_win"), r.get("odds_draw"), r.get("odds_loss")]
            if all(isinstance(x, (int, float)) and x > 1.0 for x in o):
                jz_od_by[str(r["fid"])] = [float(x) for x in o]
        by_fid = {str(f.get("fid")): f for f in facts if (f.get("date") or "") >= st["floor_date"]}
        jn_fill = jod_fill = 0
        for r in jrows:
            f = by_fid.get(str(r["fid"]))
            if not f:
                continue
            ids = f.setdefault("ids", {})
            if r.get("jingcai_no") and not ids.get("jingcai_no"):
                ids["jingcai_no"] = r["jingcai_no"]
                jn_fill += 1
            h = jz_by.get(str(r["fid"]))
            mk = f.setdefault("markets", {})
            cur = dict(mk.get("jz") or {})
            if h is not None and cur.get("handicap") is None:
                cur.update({"handicap": normalize.canon_handicap(h), "handicap_raw": h})
            od = jz_od_by.get(str(r["fid"]))
            if od and not cur.get("odds"):
                cur["odds"] = od
                cur["odds_src"] = "titan_jcpage"
                jod_fill += 1
            if cur:
                mk["jz"] = cur
        lacks = [r for r in jrows if str(r["fid"]) not in by_fid
                 and r.get("jingcai_no") and r.get("odds_win")]
        nf = (normalize.normalize_results({"source": "jcpage", "matches": lacks},
                                          bd_by_key={}, jz_by_sid=jz_by) if lacks else [])
        for x in nf:
            x["src"] = "jcpage"
        facts.extend(nf)
        rec.extend(nf)
        st["jcpage"] = {"rows": len(jrows), "jn_fill": jn_fill, "jod_fill": jod_fill, "added": len(nf),
                        "jz": sum(1 for f in facts if "jz" in (f.get("markets") or {}))}
    except Exception as e:
        st["jcpage_err"] = f"{type(e).__name__}: {e}"
    st["rec_after_pool"] = len(rec)
    # 沉淀：把上一版在售日快照里已抓到的 markets 带过来。真联网数据不可重取（开赛后 500 让球盘/
    # HKJC 会撤下），而 legacy 重建每次都是从旧仓 JSON 重算 → 不带过来则「日更累积」等于每轮清零。
    try:
        import json as _json
        from ingest.snapshots import writer as _w
        carried = 0
        restored = 0
        dates = sorted({f.get("date") for f in rec if f.get("date")})
        have = {str(f.get("fid")) for f in facts if (f.get("date") or "") >= st["floor_date"]}
        for d in dates:
            p = _w.SNAP_DIR / f"matches_{d.replace('-', '')}.json"
            if not p.exists():
                continue
            pj = (_json.loads(p.read_text(encoding="utf-8")).get("facts") or [])
            prior = {str(r.get("fid")): (r.get("markets") or {}) for r in pj}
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
            # 回补：已完场的早场会被 bfdata 实时流丢掉（开赛后不再挂单），上一版快照里却有 →
            # 不带回来则 net 路径的「当日场次数 / 竞彩编号 / hk」随开赛时间单调衰减，legacy 不会。
            for r in pj:
                fid = str(r.get("fid"))
                if fid in have or r.get("date") != d:
                    continue
                # 口径=比赛日：旧仓把「竞彩销售日的凌晨场」记在前一天的 date 上（周五002=12-19 01:00 记 12-18），
                # 直接回补会让同一场同时落在两天（已实测 22 场重复）→ 只回补 match_time 与文件日一致的真当日场。
                if (r.get("match_time") or "")[:10] != d:
                    continue
                facts.append(r)
                rec.append(r)
                have.add(fid)
                restored += 1
        st["carried"] = carried
        st["restored"] = restored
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
        st["jz_off"] = odds500.attach_jz_official(
            rec, sorted({str(f.get("date")) for f in rec if f.get("date")}))
    except Exception as e:
        st["jz_err"] = f"{type(e).__name__}: {e}"
    return st


def net_keep_dates(rows, today):
    """net 源只留 date >= today 的行。

    历史日 net 走 500 完场页（500 fid 空间），存量快照是 titan fid 空间；把历史日
    混进来 = 同一场两个 fid 同时入库（跨日双计、命中率虚高）。历史日比分改由
    ingest/backfill_scores.py 走 titan 完场页只 UPDATE score（同 fid 空间）。
    """
    return [f for f in rows if (f.get("date") or "") >= today]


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
        # net 没有旧仓 results.json 那种 last_build 水位戳：用本次重建日 + 抓取时刻自造
        # （缺它 → manifest.ingest.watermark=None → 出单 provenance 五项不齐，门槛 8 红）
        from datetime import datetime as _dt
        wm = {"source": "net", "built_at": _dt.now().strftime("%Y-%m-%d %H:%M:%S"),
              "dates": rebuilt, "total_matches": n_all, "scope": "rebuilt_dates"}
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

    # net 路径的历史日走 500 完场页（**500 fid 空间**），而存量快照是 titan fid 空间：
    # 把历史日放进 kept / 覆写历史快照 = 同一场两个 fid 同时入库（跨日双计、命中率虚高）。
    # 所以 net 只写「今天及以后」；历史日的比分走 ingest/backfill_scores.py（titan 完场页，同 fid 空间，只 UPDATE）。
    if source == "net":
        from datetime import date as _today_d
        _t = _today_d.today().isoformat()
        kept = net_keep_dates(kept, _t)
        facts = net_keep_dates(facts, _t)

    by_date = OrderedDict()
    for f in kept:
        by_date.setdefault(f.get("date"), []).append(f)
    # 在售日（>= floor_date）允许覆写：enrich 走真联网、内容非确定；历史日一律不可变
    floor = (en_st or {}).get("floor_date") or "9999-99-99"
    if source == "net":
        from datetime import date as _today_d2
        floor = max(floor, _today_d2.today().isoformat())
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
