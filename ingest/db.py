"""ingest/db.py — ingest/football.db：唯一建模读源（sqlite，只增不改）。

表：
  run_meta      —— 每次 build 一行（run_id / since / until / 水位戳哈希）
  facts         —— 对齐后的比赛事实（fid 主键，markets/form/flags 用 json）
  predictions   —— compute 输出（fid + channel 主键）
  snapshots_ref —— 快照文件 → sha256 引用（与 snapshots/INDEX.json 对齐）
"""
from __future__ import annotations

import hashlib
import json
import sqlite3
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DB = ROOT / "ingest" / "football.db"

DDL = """
CREATE TABLE IF NOT EXISTS run_meta(
  run_id TEXT PRIMARY KEY, created_at TEXT, since TEXT, until TEXT,
  watermark_json TEXT, facts_n INTEGER, dedup_dropped INTEGER, note TEXT);
CREATE TABLE IF NOT EXISTS facts(
  fid TEXT PRIMARY KEY, date TEXT, match_time TEXT, league TEXT, home TEXT, away TEXT,
  score TEXT, markets_json TEXT, form_json TEXT, flags_json TEXT, ids_json TEXT,
  asian_source TEXT, src TEXT, snapshot_date TEXT);
CREATE INDEX IF NOT EXISTS idx_facts_date ON facts(date);
CREATE TABLE IF NOT EXISTS predictions(
  fid TEXT, channel TEXT, date TEXT, pick TEXT, prob REAL, cover_prob REAL, star INTEGER,
  gap_watch INTEGER, notes_json TEXT, engine_json TEXT, run_id TEXT,
  PRIMARY KEY(fid, channel, run_id));
CREATE TABLE IF NOT EXISTS snapshots_ref(
  date TEXT PRIMARY KEY, file TEXT, sha256 TEXT, n INTEGER, written_at TEXT);
-- 北单历史期让球数（evaluate/backtest 标定用；ingest/backfill_bd.py 写入，不进 facts）
CREATE TABLE IF NOT EXISTS bd_history(
  fid TEXT PRIMARY KEY, period TEXT, num TEXT, date TEXT, league TEXT,
  home TEXT, away TEXT,
  bd_hcp_raw TEXT, bd_hcp REAL, hg_hcp_raw TEXT, hg_hcp REAL,
  sp_open_json TEXT, sp_cur_json TEXT, fetched_at TEXT);
CREATE INDEX IF NOT EXISTS idx_bdh_date ON bd_history(date);
"""

# bd_history 列清单（唯一真源：backfill_bd.py 建表/校验都从这里取，不要再手抄一份）
BD_HISTORY_COLS = [
    "fid", "period", "num", "date", "league", "home", "away",
    "bd_hcp_raw", "bd_hcp", "hg_hcp_raw", "hg_hcp",
    "sp_open_json", "sp_cur_json", "fetched_at",
]


def conn(path=None):
    p = Path(path or DB)
    p.parent.mkdir(parents=True, exist_ok=True)
    c = sqlite3.connect(p)
    c.executescript(DDL)
    return c


def _run_id(meta) -> str:
    blob = json.dumps(meta, ensure_ascii=False, sort_keys=True) + time.strftime("%Y-%m-%d %H:%M:%S")
    return hashlib.sha1(blob.encode()).hexdigest()[:12]


def load_facts(facts, run_meta=None, path=None):
    meta = run_meta or {}
    c = conn(path)
    rid = _run_id(meta)
    n_new = 0
    n_sc = 0
    n_mt = 0
    for f in facts:
        fid = str(f.get("fid"))
        cur = c.execute("SELECT score, match_time, date FROM facts WHERE fid=?", (fid,))
        row = cur.fetchone()
        if row:
            # 同一 fid 的盘口/基本面取首次入库那版（dedup 语义不变）；
            # 但赛果是后补的：DB 里 score 为空而快照已有比分时必须回填，
            # 否则 ledger/clv 永远把这场算成 pending（channels 命中率恒 0）。
            sc = (f.get("score") or "").strip()
            if sc and not (row[0] or "").strip():
                c.execute("UPDATE facts SET score=? WHERE fid=?", (sc, fid))
                n_sc += 1
            # match_time 同理要能补全：早期 jcpage 行只写 HH:MM（无日期），
            # 会让 match_time[:10] 定比赛日/CLV 窗口全部筛不到这场。
            mt = (f.get("match_time") or "").strip()
            if mt and len(mt) > len(row[1] or "") and mt[:10] == (f.get("date") or ""):
                c.execute("UPDATE facts SET match_time=?, date=? WHERE fid=?", (mt, f.get("date"), fid))
                n_mt += 1
            continue
        c.execute("INSERT INTO facts VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                  (str(f.get("fid")), f.get("date"), f.get("match_time"), f.get("league"),
                   f.get("home"), f.get("away"), f.get("score"),
                   json.dumps(f.get("markets") or {}, ensure_ascii=False),
                   json.dumps(f.get("form") or {}, ensure_ascii=False),
                   json.dumps(f.get("flags") or {}, ensure_ascii=False),
                   json.dumps(f.get("ids") or {}, ensure_ascii=False),
                   f.get("asian_source"), f.get("src"), f.get("date")))
        n_new += 1
    c.execute("INSERT OR REPLACE INTO run_meta VALUES (?,?,?,?,?,?,?,?)",
              (rid, time.strftime("%Y-%m-%d %H:%M:%S"), str(meta.get("since")), str(meta.get("until")),
               json.dumps(meta.get("watermark") or {}, ensure_ascii=False), len(facts), 0, "build_snapshot"))
    idx = ROOT / "ingest" / "snapshots" / "INDEX.json"
    if idx.exists():
        for d, rec in (json.loads(idx.read_text()).get("snapshots") or {}).items():
            c.execute("INSERT OR REPLACE INTO snapshots_ref VALUES (?,?,?,?,?)",
                      (d, rec.get("file"), rec.get("sha256"), rec.get("n"), rec.get("written_at")))
    c.commit()
    n_facts = c.execute("SELECT COUNT(*) FROM facts").fetchone()[0]
    c.close()
    return {"run_id": rid, "inserted": n_new, "score_backfilled": n_sc,
            "match_time_filled": n_mt, "facts_total": n_facts, "db": str(path or DB)}


def save_predictions(preds, run_id="cli", path=None):
    c = conn(path)
    n = 0
    for p in preds:
        for ch, rec in (p.get("channels") or {}).items():
            c.execute("INSERT OR REPLACE INTO predictions VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                      (str(p.get("fid")), ch, p.get("date"), rec.get("pick"), rec.get("prob"),
                       rec.get("cover_prob"), rec.get("star"), int(bool(rec.get("gap_watch"))),
                       json.dumps(rec.get("notes") or [], ensure_ascii=False),
                       json.dumps(p.get("engine") or {}, ensure_ascii=False), run_id))
            n += 1
    c.commit()
    c.close()
    return n


def facts_from_db(since=None, until=None, path=None):
    c = conn(path)
    q = "SELECT fid,date,match_time,league,home,away,score,markets_json,form_json,flags_json,ids_json,asian_source,src FROM facts"
    cond, args = [], []
    if since:
        cond.append("date>=?")
        args.append(since)
    if until:
        cond.append("date<=?")
        args.append(until)
    if cond:
        q += " WHERE " + " AND ".join(cond)
    q += " ORDER BY date, fid"
    out = []
    for r in c.execute(q, args):
        out.append({"fid": r[0], "date": r[1], "match_time": r[2], "league": r[3], "home": r[4],
                    "away": r[5], "score": r[6], "markets": json.loads(r[7]), "form": json.loads(r[8]),
                    "flags": json.loads(r[9]), "ids": json.loads(r[10]), "asian_source": r[11],
                    "src": r[12]})
    c.close()
    return out
