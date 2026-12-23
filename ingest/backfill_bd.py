"""ingest/backfill_bd.py — 北单历史期「让球数」回填（只写新表 bd_history，不动 facts / 快照 / ledger）。

为什么需要：
  * facts 不可变（build_snapshot 拒改历史快照），且 12-19 之前的历史日 markets.bd 里没有盘口；
  * 500 对已关盘期会撤掉 SP（让球胜平负 3way SP / 胜负过关 2way SP 全撤），**水位回填不了**；
  * 但**让球数留在页面上**（实测 26044~26127 全有），而 bd / hg 两频道的方向与星级只由
    让球数 + λ 决定（odds 只用于 EV，不参与 prob/star）→ 让球数足以把 bd/hg 的可评样本
    从「5 天 185 行」扩到「5 个月数千行」，用来做星级/地板标定。
  * 回填出来的盘口只供 evaluate/backtest 用，不进生产 predictions、不进战绩。

口径：
  * 解析/匹配全部复用生产同一套函数（beidan500.fetch_*/build_bd/join_rows），不另写一套；
  * canonical 让球数：主让为正（beidan500.canon）。
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from ingest import db as dbmod                              # noqa: E402
from ingest.sources import beidan500 as b5                  # noqa: E402

WANT_COLS = dbmod.BD_HISTORY_COLS          # 列清单唯一真源在 ingest/db.py，别在这里重抄


def rows_of(period):
    """一期 → rows（复用生产解析，让球数两侧都留）"""
    rq = b5.fetch_rangqiu(period)
    sf = b5.fetch_sf(period)
    rows = []
    for fid in set(rq) | set(sf):
        a, b = rq.get(fid), sf.get(fid)
        payload = b5.build_bd(a, b)                        # 生产口径（含 SP 有则填）
        ref = a or b or {}
        r = dict(b)
        if not r:                                          # 没有 sf 行时退回 rq 行字段
            r = dict(a)
            r["rq"] = (a or {}).get("hcp")
        r["_bd"] = payload
        r["_bd_hcp_raw"] = (a or {}).get("hcp")             # 让球胜平负（bd 频道）让球数
        r["_hg_hcp_raw"] = (b or {}).get("rq")              # 胜负过关（hg 频道）让球数
        r["num"] = (a or {}).get("num") or (b or {}).get("num")
        r["period"] = str((a or {}).get("period") or (b or {}).get("period") or period)
        r["home"] = ref.get("home") or r.get("home")
        r["away"] = ref.get("away") or r.get("away")
        r["date"] = ref.get("date") or r.get("date")
        r["league"] = ref.get("league") or r.get("league")
        rows.append(r)
    return rows


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--from-period", type=int, required=True)
    ap.add_argument("--to-period", type=int, required=True)
    ap.add_argument("--step", type=int, default=1, help="期号步长（探路用）")
    ap.add_argument("--dry", action="store_true")
    a = ap.parse_args()

    c = dbmod.conn()
    # 表结构变更：旧表改名留档（标定数据不能直接 DROP 掉），按列名而不是列数判断
    want = list(WANT_COLS)
    cols = [x[1] for x in c.execute("PRAGMA table_info(bd_history)")]
    if cols and cols != want:
        bak = "bd_history_old_%s" % time.strftime("%Y%m%d_%H%M%S")
        c.execute("ALTER TABLE bd_history RENAME TO %s" % bak)
        c.commit()
        print("OLD SCHEMA KEPT AS %s (%d cols)" % (bak, len(cols)))
    c.executescript(dbmod.DDL)
    tot = {"periods": 0, "rows": 0, "joined": 0, "bd_hcp": 0, "hg_hcp": 0, "wrote": 0}
    for p in range(a.from_period, a.to_period + 1, a.step):
        try:
            rows = rows_of(str(p))
        except Exception as e:                              # 单期失败不拖全批
            print(f"[period {p}] fetch failed: {e}")
            continue
        if not rows:
            continue
        dates = sorted({(r.get("date") or "")[:10] for r in rows if r.get("date")})
        since, until = dates[0], dates[-1]
        facts = dbmod.facts_from_db(since, until)
        joined = b5.join_rows(rows, facts)
        n_bd = n_hg = 0
        for fact_fid, r in joined.items():
            pl = r.get("_bd") or {}
            bd_raw = str(r.get("_bd_hcp_raw") or "")
            hg_raw = str(r.get("_hg_hcp_raw") or "")
            bd_hcp = b5.canon(bd_raw) if bd_raw not in ("", "None") else None
            hg_hcp = b5.canon(hg_raw) if hg_raw not in ("", "None") else None
            n_bd += bd_hcp is not None
            n_hg += hg_hcp is not None
            if a.dry:
                continue
            c.execute("INSERT OR REPLACE INTO bd_history VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                      (str(fact_fid), str(p), str(r.get("num") or ""),
                       (r.get("date") or "")[:10], r.get("league"), r.get("home"), r.get("away"),
                       bd_raw, bd_hcp, hg_raw, hg_hcp,
                       json.dumps(pl.get("open"), ensure_ascii=False) if pl.get("open") else None,
                       json.dumps(pl.get("cur"), ensure_ascii=False) if pl.get("cur") else None,
                       time.strftime("%F %T")))
            tot["wrote"] += 1
        c.commit()
        tot["periods"] += 1
        tot["rows"] += len(rows)
        tot["joined"] += len(joined)
        tot["bd_hcp"] += n_bd
        tot["hg_hcp"] += n_hg
        print(f"[period {p}] rows={len(rows)} joined={len(joined)} bd_hcp={n_bd} hg_hcp={n_hg} "
              f"{since}~{until}")
    print("TOTAL", json.dumps(tot, ensure_ascii=False))


if __name__ == "__main__":
    main()
