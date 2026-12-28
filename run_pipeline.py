#!/usr/bin/env python3
"""run_pipeline.py — 三阶段管道调度器（ingest → compute → publish，evaluate 旁路只读）。

用法:
  python3 run_pipeline.py --since 2026-11-01 --until 2026-12-17
  python3 run_pipeline.py --since 2026-11-01 --until 2026-12-17 --resume   # 从水位续跑
  python3 run_pipeline.py --since 2026-11-01 --until 2026-12-17 --verify   # 幂等重放校验

纪律（ARCHITECTURE.md §3）：
  · manifest.json 只有本脚本能写；各阶段只能 append 自己的块（compute/manifest.py）。
  · 阶段级 flock，中断后 --resume 跳过 stage_ok 的阶段，产物指纹对不上就重跑。
  · 异常一律进 manifest.anomalies[]，不静默吞掉。
"""
from __future__ import annotations

import argparse
import fcntl
import json
import sys
import time
from pathlib import Path

from compute import manifest as MF
from compute.settings import ROOT

LOCK = ROOT / "state" / "pipeline.lock"
PARLAY_LEG_CAP = 14   # 组串组合上限（C(14,k) 可控；真实出单只取头部）


def _log(msg, **kw):
    print(json.dumps({"t": time.strftime("%H:%M:%S"), "msg": msg, **kw}, ensure_ascii=False))


def stage_livedetail(m, since, until, workers=4):
    """派生层 livedetail（伤停/阵容 + xG 代理）：可重放、append-only，事实层一字节不动。
    真联网 ⇒ 非确定性，逐日统计落 manifest.extra['livedetail'] 供审计；
    已抓过的 fid 由 livedetail.run 按 append-only 跳过，重跑不重复请求。"""
    from ingest.sources import livedetail as LD

    tot = {"dates": 0, "todo": 0, "fetched": 0, "skipped": 0,
           "has_lineup": 0, "has_xg": 0, "errors": 0}
    for p in _snapshot_files(since, until):
        d = p.stem.split("_", 1)[1]
        iso = f"{d[:4]}-{d[4:6]}-{d[6:]}"
        pairs = LD.fids_from_db(date=iso)
        if not pairs:
            continue
        tot["dates"] += 1
        try:
            st = LD.run([x[0] for x in pairs], iso, workers=workers, verbose=False)
        except Exception as e:                      # 派生层失败不阻塞主链
            MF.anomaly(m, "ingest", "livedetail_failed", {"date": iso,
                       "error": f"{type(e).__name__}: {e}"})
            continue
        for k in ("todo", "fetched", "skipped", "has_lineup", "has_xg", "errors"):
            tot[k] += st.get(k, 0)
    _log("livedetail done", **tot)
    return tot


def stage_ingest(m, since, until, source="legacy", enrich=False, livedetail=False):
    from ingest import build_snapshot

    r = build_snapshot.build(since, until, source=source, enrich=enrich)
    prods = [ROOT / "ingest" / "football.db", ROOT / "ingest" / "snapshots" / "INDEX.json",
             ROOT / "dist" / "ingest_report.json"]
    if r["snapshots"]["refused"]:
        MF.anomaly(m, "ingest", "snapshot_refused_immutable",
                   {"dates": r["refused_dates"][:5], "n": r["snapshots"]["refused"]})
    extra = {"counts": {k: r[k] for k in ("in_window", "after_dedup", "dropped_dups", "dates")},
             "market_coverage": r.get("market_coverage", {})}
    if livedetail:
        extra["livedetail"] = stage_livedetail(m, since, until)
    MF.stage_done(m, "ingest", products=prods, watermark=r.get("watermark"), extra=extra)
    _log("ingest done", **extra["counts"])
    return r


def pred_window_since(since):
    """展示窗口起点 = min(本次 since, 近 N 天起点)；N 唯一口径在 rules.yaml display.history_days。"""
    from compute.settings import history_since

    hs = history_since(since)
    return min(since, hs) if since else hs


def _snapshot_files(since, until):
    out = []
    for p in sorted((ROOT / "ingest" / "snapshots").glob("matches_*.json")):
        d = p.stem.split("_", 1)[1]
        iso = f"{d[:4]}-{d[4:6]}-{d[6:]}"
        if (since and iso < since) or (until and iso > until):
            continue
        out.append(p)
    return out


def _dedup_facts(facts):
    """同一 fid 在多个日档快照里各有一份（后续日档会修正开球时间/补上比分）→ 只留一条。

    取值优先级：已有比分 > 日期更晚（更新的快照）> 靠后出现。首见位置保留 → 输出顺序稳定。
    不修会把同一场比赛在两天逐日表里各展示一次（跨日重复）。
    """
    best = {}
    order = []
    for i, f in enumerate(facts):
        k = f.get("fid") or f.get("id")
        if not k:                      # 无 fid 的行不去重、也不丢（不静默丢行）
            best[("", i)] = (None, f)
            order.append(("", i))
            continue
        rk = (1 if (f.get("score") or "").strip() else 0, f.get("date") or "", i)
        cur = best.get(k)
        if cur is None:
            order.append(k)
            best[k] = (rk, f)
        elif rk > cur[0]:
            best[k] = (rk, f)
    return [best[k][1] for k in order]


def stage_compute(m, since, until, channels, pred_since=None):
    """pred_since：看板展示窗口起点（近 30 天，口径在 rules.yaml display.history_days）。

    快照按 pred_since..until 全量读入算预测（历史日只读不可变快照、逐场用自身赔率，
    无跨日信息 → 无前视偏差）；组串腿仍然只取 since 之后的场次，历史日不进球票。
    """
    from compute.predict import parlay, pipeline
    from compute.settings import disabled_channels

    ps = pred_since or since
    facts = []
    for p in _snapshot_files(ps, until):
        d = json.loads(p.read_text())
        facts.extend(d.get("facts") or d.get("rows") or [])
    facts = _dedup_facts(facts)
    # 方案 B（2026-12-23）：快照缺北单盘口的历史场次，用 ingest/bd_history 表补「让球数」。
    # 只补空（有 SP 的快照盘口不动），补上的带 src="bd_history"、没有水位 → 只评方向与星级。
    # 不补的话 30 天窗口 1759 场里仅 144 场带北单盘，其余 bd/hg/jz 全 skipped。
    # 新克隆 / 未回填 bd_history 时 hcp_map() 会 raise：不能让整条管道死在这里。
    # 失败 → 记进 stage summary（bd_hist.error），退回「只用快照自带盘口」的 3.45.0 行为。
    from ingest import bd_hist
    try:
        bd_hist_st = bd_hist.fill_facts(facts)
    except Exception as e:
        bd_hist_st = {"error": f"{type(e).__name__}: {e}", "n_facts": len(facts)}
        print(f"[warn] bd_history 补盘口跳过：{bd_hist_st['error']}", file=sys.stderr)
    t0 = time.time()
    preds = pipeline.run(facts, channels=tuple(channels))
    legs, dropped = parlay.build_legs(preds, min_date=since)
    body = {
        "run_id": m["run_id"],
        "generated_at": m["created_at"],   # 同 run 内稳定 → 续跑与全链重跑逐字节一致
        "window": {"since": ps, "until": until, "leg_since": since},
        # 只落不改的版本号：engine_version 由 publish 侧算（内容即版本），
        # 若把它写进 compute 产物，续跑时 manifest 已多出该键 → 产物不可复现。
        "versions": {k: m["versions"].get(k) for k in
                     ("rule_version", "lambda_version", "channels_version")},
        "n_facts": len(facts),
        "summary": pipeline.summarize(preds),
        "legs_ok": len(legs),
        "legs_dropped": dropped,
        # bd_history 补盘口的水位戳（可追溯：多少场补上了、多少场本来就有、多少场查无此行）
        "bd_hist": bd_hist_st,
        # 频道开关（channels.yaml::enabled ∧ 未被自动下线停掉）→ 关掉的频道不在 predictions 里
        "disabled_channels": disabled_channels(tuple(channels)),
        "predictions": preds,
    }
    out = ROOT / "dist" / "predictions.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(body, ensure_ascii=False, indent=0))
    # 组串只用头部腿：parlays() 是 C(n,k) 组合，全量 legs 会爆炸（实测 468 场卡死）
    top_legs = sorted(legs, key=lambda r: -float(r.get("prob", 0)))[:PARLAY_LEG_CAP]
    pl = ROOT / "dist" / "parlay.json"
    pl.write_text(json.dumps({"run_id": m["run_id"], "n_legs": len(legs),
                              "legs_used_for_combos": len(top_legs),
                              "dropped": dropped,
                              "top": parlay.parlays(top_legs)[:50],
                              "by_channel": parlay.by_channel(legs)},
                             ensure_ascii=False, indent=0))
    MF.stage_done(m, "compute", products=[out, pl], extra={"n_facts": len(facts),
                                                            "legs_ok": len(legs),
                                                            "elapsed_s": round(time.time() - t0, 2)})
    _log("compute done", n_facts=len(facts), legs_ok=len(legs), dropped=dropped)
    return body


def stage_publish(m, verify=False):
    """publish 出口：唯一产物出口 = publish/gen_real.py（config 快照 + 引擎单文件 + 推演卡片）。"""
    import subprocess

    gr = ROOT / "publish" / "gen_real.py"
    if not gr.exists():
        MF.anomaly(m, "publish", "gen_real_missing", "publish/gen_real.py 不存在 → 本阶段只落 manifest 记录")
        MF.stage_done(m, "publish", products=[], extra={"idempotent": None})
        _log("publish skipped", why="gen_real_missing")
        return {}

    def _run(args):
        return subprocess.run([sys.executable, str(gr)] + args, capture_output=True,
                              text=True, cwd=str(ROOT))

    r = _run([])
    if r.returncode != 0:
        raise RuntimeError(f"gen_real.py 失败: {r.stdout[-400:]} {r.stderr[-400:]}")
    ev_p = ROOT / "dist" / "engine_version.json"
    if ev_p.exists():
        ev = json.loads(ev_p.read_text()).get("engine_version")
        if ev:
            m["versions"]["engine_version"] = ev   # 引擎内容即版本，不再写 none
            MF.save(m)
    stamp_p = ROOT / "dist" / "publish_stamp.json"
    stamp = json.loads(stamp_p.read_text()) if stamp_p.exists() else {}
    prods = [ROOT / p for p in (stamp.get("products") or {}).keys()]

    idem = None
    if verify:
        rc = _run(["--check"])
        idem = rc.returncode == 0
        if not idem:
            MF.anomaly(m, "publish", "replay_not_byte_identical",
                       {"stdout": rc.stdout[-300:], "stderr": rc.stderr[-200:]})
    MF.stage_done(m, "publish", products=prods,
                  extra={"idempotent": idem, "n_products": len(prods)})
    _log("publish done", n_products=len(prods), idempotent=idem)
    return stamp


def stage_evaluate(m, since, until):
    """evaluate 旁路：只读、永不阻塞主链，失败只进 anomalies[]。"""
    import subprocess

    # ledger 走展示窗口（30 天）：按日归档 evaluate/ledger/daily/<date>.json 需要整窗逐日落档，
    # 只给 2 天(当日/次日)只能归档 2 天，历史日永远补不进归档。
    mods = [("ledger", ["evaluate/ledger/ledger.py",
                        "--since", pred_window_since(since or "2026-07-12"),
                        "--until", until or "2026-12-17"]),
            ("clv_snapshot", ["evaluate/clv_snapshot/clv_snapshot.py",
                              "--since", since or "2026-07-12", "--until", until or "2026-12-17"]),
            ("clv_close", ["evaluate/clv_close/clv_close.py"]),
            ("shadow", ["evaluate/shadow/shadow_eval.py", "--since", since or "2026-07-12",
                        "--until", until or "2026-12-17"]),
            # LGBM 只读旁路：走 DB 窗口而非快照（快照只留近几天，覆盖不到 30 天展示窗口）
            ("lgbm", ["compute/predict/lgbm.py",
                      "--since", pred_window_since(since or "2026-07-12"),
                      "--until", until or "2026-12-17"]),
            # 自动下线规则执行体：四条判定 + history 日档累积（auto_apply=false 只报警）
            ("offline", ["evaluate/offline/offline.py",
                         "--since", pred_window_since(since or "2026-07-12"),
                         "--until", until or "2026-12-17"])]
    done = {}
    for name, cmd in mods:
        try:
            r = subprocess.run([sys.executable] + cmd, capture_output=True, text=True, cwd=str(ROOT))
            if r.returncode != 0:
                MF.anomaly(m, "evaluate", f"{name}_failed",
                           {"stderr": (r.stderr or "")[-300:], "stdout": (r.stdout or "")[-200:]})
                done[name] = "failed"
            else:
                done[name] = (r.stdout or "").strip().splitlines()[-1][:400] if r.stdout else "ok"
        except Exception as e:                      # 旁路永不阻塞
            MF.anomaly(m, "evaluate", f"{name}_exception", f"{type(e).__name__}: {e}")
            done[name] = "exception"
    MF.stage_done(m, "evaluate", products=[
        ROOT / "evaluate" / "ledger" / "ledger.json",
        ROOT / "evaluate" / "clv_close" / "clv_close.json",
        ROOT / "evaluate" / "shadow" / "report.json",
        ROOT / "evaluate" / "offline" / "offline.json",
    ], extra=done)
    _log("evaluate done", **{k: str(v)[:60] for k, v in done.items()})
    return done


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--since", default=None)
    ap.add_argument("--until", default=None)
    ap.add_argument("--channels", default="hk,tg,hg,bd,jz")
    ap.add_argument("--pred-since", dest="pred_since", default=None,
                    help="预测/展示窗口起点（缺省=近 display.history_days 天）")
    ap.add_argument("--resume", action="store_true", help="跳过 stage_ok 的阶段续跑")
    ap.add_argument("--verify", action="store_true", help="publish 阶段复算 sha 校验幂等")
    ap.add_argument("--from", dest="start", default="ingest",
                    choices=["ingest", "compute", "publish", "evaluate"])
    ap.add_argument("--enrich", action="store_true",
                    help="对 >=今天-2 的场次做真联网补齐(竞彩池扩容/markets.hk/markets.jz)，仅覆写在售日快照")
    ap.add_argument("--livedetail", action="store_true",
                    help="ingest 后顺带抓派生层 livedetail(伤停/阵容+xG代理, append-only); --source net 默认开")
    ap.add_argument("--source", default="legacy", choices=["legacy", "net"],
                    help="ingest 取数源：legacy=旧仓存量(历史窗口/可重放)；net=真联网当日窗口(日更)")
    a = ap.parse_args(argv)
    LOCK.parent.mkdir(parents=True, exist_ok=True)
    lockfp = open(LOCK, "w")
    try:
        fcntl.flock(lockfp, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        _log("another pipeline holds the lock, exit 3")
        return 3

    m = MF.load() if a.resume else None
    if m is None:
        m = MF.new_run(a.since or "", a.until or "", a.channels.split(","))
        MF.save(m)
    # 续跑必须沿用 manifest 记的窗口：--resume 不带 --since/--until 时 a.since/until 是 None，
    # 直接传下去会让 compute 用 pred_window_since(None) 算窗口（实测 11-30..None，少 150 场）
    # → 产物与全链重跑不一致（门槛 6 会 FAIL，且窗口错的那份就是「续跑版」）。
    win = m.get("window") or {}
    since, until = a.since or win.get("since") or "", a.until or win.get("until") or ""
    _log("run", run_id=m["run_id"], resume=a.resume, since=since, until=until)

    chans = a.channels.split(",")
    order = ["ingest", "compute", "publish", "evaluate"]
    for st in order[order.index(a.start):]:
        if a.resume and st != "publish" and MF.stage_ok(m, st):
            _log("skip", stage=st, why="stage_done+products_ok")
            continue
        MF.stage_start(m, st)
        try:
            if st == "ingest":
                stage_ingest(m, since, until, source=a.source, enrich=a.enrich,
                             livedetail=a.livedetail or a.source == "net")
            elif st == "compute":
                stage_compute(m, since, until, chans,
                              pred_since=a.pred_since or pred_window_since(since))
            elif st == "publish":
                stage_publish(m, verify=a.verify)
            else:
                stage_evaluate(m, since, until)
        except Exception as e:  # 阶段失败要落 manifest，不留半截状态
            m["stages"][st]["status"] = "failed"
            m["stages"][st]["error"] = f"{type(e).__name__}: {e}"
            MF.save(m)
            _log("FAILED", stage=st, error=f"{type(e).__name__}: {e}")
            return 1

    _log("all done", run_id=m["run_id"], manifest=str(MF.MANIFEST))
    return 0


if __name__ == "__main__":
    sys.exit(main())
