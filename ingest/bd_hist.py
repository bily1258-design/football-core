"""ingest/bd_hist.py — 北单历史让球数（bd_history 表）的唯一读取口。

背景（2026-12-23，方案 B）：生产链的 compute 只读不可变快照 ingest/snapshots/matches_*.json，
而 500 已经把历史期的北单盘撤掉了 → 30 天窗口 1759 场里只有 144 场带北单让球盘，
其余场次的 bd / jz / hg 直接 `skipped: no bd handicap`（历史日因此没有 bd / hg 卡）。

`bd_history`（ingest/backfill_bd.py 回填，2026-07-11~12-23 共 7135 行）存着同期北单让球数：
  bd_hcp  = 北单「让球胜平负」整数盘（canonical：主让为正），给 channels.ch_bd 用（bd.open.handicap）
  hg_hcp  = 北单「胜负过关」半球盘（canonical：主让为正），给 channels.ch_hg 用（bd.cur.handicap）

口径（与 evaluate/backtest/star_hist.py 的标定口径一致，那里已验证 5 个月样本）：
  * 只补空：快照里已经有 bd.open.handicap / bd.cur.handicap 的场次一个字节都不动（有 SP 的优先）；
  * 被补上的盘口带 `src: "bd_history"` 标记，且**不带水位**（历史 SP 已被 500 撤掉，补不了）；
    → 这类行可以评方向与星级，**不能进 EV/赔率口径**（replay_guard 只认 src 为空的盘口）；
  * 表缺 / 为空 / 读失败必须喊出来（raise），不能静默当成「没有历史让球数」。
"""
from __future__ import annotations

from ingest import db as dbmod

_CACHE = None
_DATE_CACHE = None


def _date_map():
    """fid → 北单销售日（`bd_history.date`）。只给 fill_facts 的可用性守卫用。"""
    global _DATE_CACHE
    if _DATE_CACHE is not None:
        return _DATE_CACHE
    c = dbmod.conn()
    rows = list(c.execute("SELECT fid, date FROM bd_history"))
    _DATE_CACHE = {str(fid): d for fid, d in rows if d}
    return _DATE_CACHE


def hcp_map(refresh=False):
    """fid → (bd_hcp, hg_hcp)；只收有让球数的行。读失败直接 raise。"""
    global _CACHE
    if _CACHE is not None and not refresh:
        return _CACHE
    c = dbmod.conn()
    try:
        rows = list(c.execute("SELECT fid, bd_hcp, hg_hcp FROM bd_history"))
    except Exception as e:
        raise RuntimeError("bd_history 读失败（先跑 ingest/backfill_bd.py）: %s" % e)
    if not rows:
        raise RuntimeError("bd_history 为空（先跑 ingest/backfill_bd.py）")
    out = {}
    for fid, bd, hg in rows:
        if bd is None and hg is None:
            continue
        out[str(fid)] = (bd, hg)
    _CACHE = out
    return out


def fill_facts(facts, refresh=False):
    """就地给缺北单盘口的 fact 补 handicap（只补空）。返回统计 dict。

    返回 {"filled_bd": n, "filled_hg": n, "had_bd": n, "had_hg": n, "no_row": n, "n_facts": n}
    """
    hmap = hcp_map(refresh=refresh)
    dmap = _date_map()
    st = {"filled_bd": 0, "filled_hg": 0, "had_bd": 0, "had_hg": 0, "no_row": 0,
          "refused_lookahead": 0, "n_facts": len(facts)}
    for f in facts:
        fid = f.get("fid") or f.get("id")
        mk = f.get("markets")
        if not isinstance(mk, dict):
            continue
        have = hmap.get(str(fid)) if fid else None
        if not have:
            st["no_row"] += 1
        # 可用性守卫（judge round-2 F11）：北单销售日**晚于**比赛日 → 这个盘口当时还没开售，
        # 拿它当「赛前已知」就是前视泄漏。宁可少补一格，也不能把未来信息塞进历史日档。
        _bd_date = dmap.get(str(fid)) if fid else None
        _fdate = f.get("date") or ""
        if _bd_date and _fdate and str(_bd_date) > str(_fdate):
            st["refused_lookahead"] += 1
            continue
        bd = mk.get("bd")
        if not isinstance(bd, dict):
            bd = mk["bd"] = {}
        bd_hcp, hg_hcp = have if have else (None, None)
        if (bd.get("open") or {}).get("handicap") is not None:
            st["had_bd"] += 1
        elif bd_hcp is not None:
            op = bd.get("open") if isinstance(bd.get("open"), dict) else {}
            op = dict(op)
            op.update({"handicap": float(bd_hcp), "handicap_raw": bd_hcp,
                       "src": "bd_history"})
            bd["open"] = op
            st["filled_bd"] += 1
        if (bd.get("cur") or {}).get("handicap") is not None:
            st["had_hg"] += 1
        elif hg_hcp is not None:
            cur = bd.get("cur") if isinstance(bd.get("cur"), dict) else {}
            cur = dict(cur)
            cur.update({"handicap": float(hg_hcp), "handicap_raw": hg_hcp,
                        "src": "bd_history"})
            bd["cur"] = cur
            st["filled_hg"] += 1
    return st
