#!/usr/bin/env python3
"""自动下线规则执行体（ARCHITECTURE.md 四条，唯一执行体）。

只读旁路：读 dist/predictions.json + ingest/football.db::facts 比分 + facts 兜底比分
+ evaluate/clv_close/clv_close.json::by_channel + evaluate/backtest/reports/thresholds_*.json，
按 config/rules.yaml::offline 的阈值判定，写：
  evaluate/offline/offline.json          本窗口四条判定结果
  evaluate/offline/history/<date>.json   窗口指标日档（同日覆盖；连续窗口判定靠它累积）

四条（每条都必须样本达下限才判定，否则 verdict=insufficient_data，绝不编数）：
  ① clv_neg_windows  连续 clv_consecutive 个窗口 mean_clv<0（单窗口 n≥clv_min_n 才计）
  ② ece              校准 ECE > ece_max（p=频道所选 pick 的概率 vs 实际命中，10 桶）
  ③ star_monotone    相邻 ★ 命中率倒挂 + 两侧样本各 ≥mono_min_n + 两比例 z ≤ -mono_min_z
                     （样本门槛与显著性缺一不可：30 天窗口每档 se≈3~4pp，只比大小必被噪声误报）
  ④ thr_dispersion   thresholds_*.json 的 cuts 跨窗口极差 > thr_dispersion_max（需 ≥thr_min_runs 档）

auto_apply=false 时只报警不停频道（action 形如 would_pause:hg）；本模块永远不自己改
rules.yaml/emit 开关——真停频道要人把 auto_apply 打开，那才是执行体动手的时刻。
"""
import argparse
import json
import sqlite3
import sys
from collections import defaultdict
from datetime import date, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from compute.settings import load_config, history_since          # noqa: E402
from evaluate.ledger.ledger import settle, parse_score            # noqa: E402

PRED = ROOT / "dist" / "predictions.json"
DB = ROOT / "ingest" / "football.db"
CLV = ROOT / "evaluate" / "clv_close" / "clv_close.json"
REPORTS = ROOT / "evaluate" / "backtest" / "reports"
BT_DAILY = ROOT / "evaluate" / "backtest" / "daily"
OUT = ROOT / "evaluate" / "offline" / "offline.json"
HIST = ROOT / "evaluate" / "offline" / "history"
CHS = ("hk", "tg", "hg", "bd", "jz")
DAILY = ROOT / "evaluate" / "ledger" / "daily"
PROBH = ROOT / "evaluate" / "offline" / "prob_hist"   # 概率快照归档（predictions.json 是滚动窗，会覆盖）
PROBH_MONTH = PROBH / "monthly"      # 旧日档按月合并（派生汇总，防日档无限增长）
PROB_KEEP_DAYS = 45                  # 保留近 N 天日档，更早并进月度档
CAL_TREND_DAYS = 3   # cal 跨日趋势最少日档数：不足如实 ready=False，不外推


def _cfg() -> dict:
    """阈值唯一来源：config/rules.yaml::offline（经 compute.settings 的 Config 视图）。"""
    try:
        return dict(load_config().get("offline") or {})
    except Exception:
        return {}


def _ece(pairs) -> float:
    """10 桶期望校准误差；pairs=[(p, hit 0/1)]，空样本返回 None。"""
    if not pairs:
        return None
    bins = defaultdict(lambda: [0, 0.0, 0.0])
    for p, y in pairs:
        b = bins[min(9, int(p * 10))]
        b[0] += 1
        b[1] += p
        b[2] += y
    n = len(pairs)
    return round(sum(abs(b[2] - b[1]) for b in bins.values()) / n, 4)


def _window(pred_doc, since, scores):
    """本窗口每频道：ECE 样本、★命中率、以及命中的概率对。"""
    ece_pts = defaultdict(list)
    star = defaultdict(lambda: defaultdict(lambda: {"n": 0, "hit": 0, "miss": 0}))
    for r in pred_doc.get("predictions", []):
        sc = parse_score(scores.get(str(r.get("fid")), ""))
        if sc is None:
            continue
        for ch, rec in (r.get("channels") or {}).items():
            if int(rec.get("star") or 0) < 1:
                continue
            res = settle(ch, rec, sc[0], sc[1])
            if res not in ("hit", "miss"):
                continue
            bucket = star[ch][int(rec["star"])]
            bucket["n"] += 1
            bucket[res] += 1
            p = rec.get("prob")
            if isinstance(p, (int, float)):
                ece_pts[ch].append((float(p), 1.0 if res == "hit" else 0.0))
    cal = {}
    for ch, pts in ece_pts.items():
        if not pts:
            continue
        mp = sum(p for p, _ in pts) / len(pts)
        hr = sum(h for _, h in pts) / len(pts)
        gap = mp - hr
        cal[ch] = {"n": len(pts), "mean_p": round(mp, 4), "hit": round(hr, 4),
                   "gap": round(gap, 4),
                   # gap>0 = 模型概率高于实际命中（过自信）；ECE 只看幅度，方向必须单列
                   "bias": "over" if gap > 0 else ("under" if gap < 0 else "flat")}
    rates = {}
    for ch, buckets in star.items():
        rates[ch] = {}
        for s, b in sorted(buckets.items()):
            rates[ch][str(s)] = {"n": b["n"], "hit": b["hit"],
                                 "rate": round(b["hit"] / b["n"], 4) if b["n"] else None}
    return ({ch: _ece(v) for ch, v in ece_pts.items()}, rates,
            {ch: len(v) for ch, v in ece_pts.items()}, cal)


def _cuts():
    """最新一档 cuts：优先 backtest 日档（daily/<date>.json，按日期取最新）；
    没有日档才回落 thresholds_*.json（那份每次运行覆盖同一文件，跨窗恒 1 档）。
    规则④ 要的「跨窗极差」来自 offline/history 里逐日快照的 cuts。"""
    out = {}
    for f in sorted(BT_DAILY.glob("*.json")):
        try:
            d = json.loads(f.read_text(encoding="utf-8"))
        except Exception:
            continue
        for ch, v in (d.get("channels") or {}).items():
            if isinstance(v.get("cuts"), list) and v["cuts"]:
                out[ch] = [float(c) for c in v["cuts"]]
    if out:
        return out
    for f in sorted(REPORTS.glob("thresholds_*.json")):
        try:
            d = json.loads(f.read_text(encoding="utf-8"))
        except Exception:
            continue
        ch = d.get("channel") or f.stem.replace("thresholds_", "")
        if isinstance(d.get("cuts"), list) and d["cuts"]:
            out[ch] = [float(c) for c in d["cuts"]]
    return out


def _hist_load() -> list:
    rows = []
    if not HIST.exists():
        return rows
    for f in sorted(HIST.glob("*.json")):
        try:
            d = json.loads(f.read_text(encoding="utf-8"))
        except Exception:
            continue
        d["_date"] = f.stem
        rows.append(d)
    return rows


def _cal_trend(hist) -> dict:
    """跨日 cal.gap 趋势：ECE 只给幅度、cal 给方向，趋势只能靠 history/ 日档累积。

    日档只写一次，故序列随天数增长；不足 CAL_TREND_DAYS 时 ready=False 如实标出。
    """
    series = defaultdict(list)
    for h in hist:
        for ch, v in (h.get("cal") or {}).items():
            if isinstance(v, dict) and v.get("gap") is not None:
                series[ch].append([h.get("_date"), v["gap"], v.get("bias"), v.get("n")])
    chans = {}
    for ch in CHS:
        pts = sorted(series.get(ch) or [])
        if not pts:
            continue
        gaps = [float(x[1]) for x in pts]
        chans[ch] = {"n_days": len(pts), "ready": len(pts) >= CAL_TREND_DAYS,
                     "first": pts[0][0], "last": pts[-1][0],
                     "gap_first": round(gaps[0], 4), "gap_last": round(gaps[-1], 4),
                     "delta": round(gaps[-1] - gaps[0], 4),
                     "mean_gap": round(sum(gaps) / len(gaps), 4),
                     "series": [[x[0], x[1]] for x in pts]}
    return {"min_days": CAL_TREND_DAYS, "days": len(hist), "channels": chans}


def _archive_probs(pred, today, rebuild=False) -> int:
    """把 predictions.json 里每场每频道的 prob/星级/选向按日落档（写一次即终档）。

    动机：predictions.json 是滚动近期窗口（8~11 月已无记录），bd 这类新频道
    的历史概率一旦滚掉就永远拟合不出标定，故必须逐日留痕。
    """
    PROBH.mkdir(parents=True, exist_ok=True)
    by_day = defaultdict(list)
    for r in (pred.get("predictions") or []):
        d = str(r.get("date") or "")[:10]
        if not d or d > today:
            continue
        for ch, rec in (r.get("channels") or {}).items():
            if not isinstance(rec, dict) or rec.get("prob") is None:
                continue
            by_day[d].append({"fid": r.get("fid"), "ch": ch, "p": rec.get("prob"),
                              "s": rec.get("star"), "pick": rec.get("pick"),
                              "hcp": rec.get("handicap"), "cn": rec.get("pick_cn")})
    wrote = 0
    for d, rows in sorted(by_day.items()):
        f = PROBH / f"{d}.json"
        if f.exists() and not rebuild:   # 只写一次：已归档不回改（历史概率不可变）
            continue
        f.write_text(json.dumps({"date": d, "rows": rows}, ensure_ascii=False,
                                sort_keys=True, indent=1), encoding="utf-8")
        wrote += 1
    return wrote


def _probs_days() -> list:
    """已归档的日期清单（日档 + 月度档内的天），供计数与断言用。"""
    days = {f.stem[:10] for f in PROBH.glob("*.json")} if PROBH.exists() else set()
    if PROBH_MONTH.exists():
        for mf in sorted(PROBH_MONTH.glob("*.json")):
            try:
                days |= set((json.loads(mf.read_text(encoding="utf-8")).get("days") or {}).keys())
            except (OSError, ValueError):
                continue
    return sorted(days)


CAL_FIT_MIN_TRAIN = 100          # 与 evaluate/backtest/prob_cal_probe.py::MIN_TRAIN 同口径
CAL_FIT_MIN_TEST = 50            # 与 prob_cal_probe.py::MIN_TEST 同口径


def _prob_rows_by_day() -> dict:
    """{date: {"rows": n, "ch": {ch: n}}} —— 日档 + 月度档合并（只读，不碰 DB）。"""
    out = {}

    def _take(d, rows):
        t = out.setdefault(d, {"rows": 0, "ch": defaultdict(int)})
        for r in rows or []:
            t["rows"] += 1
            t["ch"][r.get("ch") or "?"] += 1

    if PROBH.exists():
        for f in sorted(PROBH.glob("*.json")):
            try:
                doc = json.loads(f.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            _take(f.stem[:10], doc.get("rows"))
    if PROBH_MONTH.exists():
        for mf in sorted(PROBH_MONTH.glob("*.json")):
            try:
                days = json.loads(mf.read_text(encoding="utf-8")).get("days") or {}
            except (OSError, ValueError):
                continue
            for d, rows in sorted(days.items()):
                _take(d, rows)
    return out


def _cal_readiness() -> dict:
    """各频道概率归档「够不够拟合温度」的进度（只写 offline.json，不改任何配置）。

    门槛与 prob_cal_probe 同口径：train ≥ CAL_FIT_MIN_TRAIN、test ≥ CAL_FIT_MIN_TEST，
    按归档日对半切。不够就 ready=false —— 判不了就写判不了，不外推。
    """
    rows = _prob_rows_by_day()
    days = sorted(rows)
    cut = len(days) // 2
    tr_days, te_days = days[:cut], days[cut:]
    out = {"min_train": CAL_FIT_MIN_TRAIN, "min_test": CAL_FIT_MIN_TEST,
           "split": "half_days", "days": len(days),
           "date_min": days[0] if days else None, "date_max": days[-1] if days else None,
           "train": [tr_days[0], tr_days[-1]] if tr_days else [],
           "test": [te_days[0], te_days[-1]] if te_days else [],
           "channels": {}}
    for ch in CHS:
        tr = sum(rows[d]["ch"].get(ch, 0) for d in tr_days)
        te = sum(rows[d]["ch"].get(ch, 0) for d in te_days)
        ds = [d for d in days if rows[d]["ch"].get(ch, 0)]
        out["channels"][ch] = {"days": len(ds), "rows": tr + te, "train": tr, "test": te,
                               "date_min": ds[0] if ds else None, "date_max": ds[-1] if ds else None,
                               "ready": bool(tr >= CAL_FIT_MIN_TRAIN and te >= CAL_FIT_MIN_TEST)}
    return out


def _compact_probs(today: str, keep_days: int = PROB_KEEP_DAYS) -> dict:
    """旧日档按月合并成派生档，防 prob_hist 日档无限增长（幂等，可重放）。

    日档是事实、月度档是派生：只在「日档早于 keep_days」时并入月度档再删日档；
    月度档按 (date, rows) 覆盖式合并、sort_keys 稳定，重跑结果一致。
    """
    try:
        cutoff = (date.fromisoformat(today) - timedelta(days=keep_days)).isoformat()
    except ValueError:
        return {"months": 0, "days": 0, "removed": 0}
    merged, olds = {}, []
    for f in sorted(PROBH.glob("*.json")):
        d = f.stem[:10]
        if d > cutoff:
            continue
        try:
            rows = json.loads(f.read_text(encoding="utf-8")).get("rows") or []
        except (OSError, ValueError):
            continue
        merged.setdefault(d[:7], {})[d] = rows
        olds.append(f)
    if not merged:
        return {"months": 0, "days": 0, "removed": 0}
    PROBH_MONTH.mkdir(parents=True, exist_ok=True)
    for month, dd in sorted(merged.items()):
        mf = PROBH_MONTH / ("%s.json" % month)
        cur = {}
        if mf.exists():
            try:
                cur = dict(json.loads(mf.read_text(encoding="utf-8")).get("days") or {})
            except (OSError, ValueError):
                cur = {}
        cur.update(dd)
        mf.write_text(json.dumps({"month": month, "days": cur}, ensure_ascii=False,
                                 sort_keys=True, indent=1), encoding="utf-8")
    for f in olds:
        f.unlink()
    return {"months": len(merged), "days": len(olds), "removed": len(olds)}


def _daily_star_rates():
    """③ 专用：★ 分档命中率按 evaluate/ledger/daily/*.json 全量累积（一天一档只写一次、不可变）。

    ③ 是「统计规律」判定，用 30 天展示窗口会让样本永远攒不起来（每档 n≈150~450、se≈3~4pp，
    永远判不了）；展示窗口只管前端展示期，判定窗口该随日档增长。返回 ({ch:{star:{n,hit,rate}}}, meta)。
    """
    agg, days, d0, d1 = {}, 0, None, None
    for f in sorted(DAILY.glob("*.json")):
        try:
            d = json.loads(f.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        bcs = d.get("by_channel_star") or {}
        if not bcs:
            continue
        days += 1
        d0 = d0 or f.stem
        d1 = f.stem
        for ch, buckets in bcs.items():
            for k, b in (buckets or {}).items():
                key = str(k).replace("star", "")
                if not key.isdigit():
                    continue
                hit, miss = int(b.get("hit") or 0), int(b.get("miss") or 0)
                if hit + miss == 0:
                    continue
                a = agg.setdefault(ch, {}).setdefault(int(key), {"hit": 0, "n": 0})
                a["hit"] += hit
                a["n"] += hit + miss
    for b in agg.values():
        for v in b.values():
            v["rate"] = round(v["hit"] / v["n"], 4) if v["n"] else None
    return agg, {"days": days, "since": d0, "until": d1}


def _z_two(p1, n1, p2, n2):
    """两比例 z 检验（合并方差）。z=(p2-p1)/se；p2 低于 p1 时为负。n 都为 0 → 0。"""
    if not n1 or not n2:
        return 0.0
    try:
        p1, p2 = float(p1), float(p2)
    except (TypeError, ValueError):
        return 0.0
    p = (p1 * n1 + p2 * n2) / (n1 + n2)
    se = (p * (1 - p) * (1 / n1 + 1 / n2)) ** 0.5
    if se <= 0:
        return 0.0
    return (p2 - p1) / se


def _verdict(value, threshold, n, min_n, ok, bad):
    if n is None or n < min_n or value is None:
        return {"verdict": "insufficient_data", "value": value, "n": n, "need_n": min_n}
    return {"verdict": "ok" if ok else "breach", "value": value, "n": n, "threshold": threshold}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--since", default=None)
    ap.add_argument("--until", default=None)
    ap.add_argument("--rebuild-probs", dest="rebuild_probs", action="store_true",
                    help="用当前 predictions.json 重写已存在的 prob_hist 日档（一次性校正；"
                         "默认只写新日、不回改历史）")
    a = ap.parse_args(argv)
    cfg = _cfg()
    since = a.since or history_since()
    until = a.until or "2026-12-31"

    pred = json.loads(PRED.read_text(encoding="utf-8")) if PRED.exists() else {}
    con = sqlite3.connect(str(DB))
    scores = {str(f): sc for f, sc in con.execute(
        "select fid, score from facts where date>=? and date<=?", (since, until))}
    con.close()

    ece, rates, ece_n, cal = _window(pred, since, scores)
    clv = (json.loads(CLV.read_text(encoding="utf-8")).get("by_channel") or {}) if CLV.exists() else {}
    cuts = _cuts()

    today = (pred.get("generated_at") or "")[:10] or (a.until or "")
    day = {"date": today, "since": since,
           "clv": {ch: {"n": v.get("n"), "mean_clv": v.get("mean_clv")}
                   for ch, v in clv.items() if v.get("n")},
           "ece": {ch: {"value": v, "n": ece_n.get(ch)} for ch, v in ece.items()},
           "cal": cal,
           "star": rates, "cuts": cuts}
    HIST.mkdir(parents=True, exist_ok=True)
    (HIST / f"{today}.json").write_text(json.dumps(day, ensure_ascii=False, sort_keys=True, indent=1),
                                        encoding="utf-8")
    prob_wrote = _archive_probs(pred, today, rebuild=bool(a.rebuild_probs))
    prob_comp = _compact_probs(today)
    prob_days = len(_probs_days())
    cal_ready = _cal_readiness()
    hist = _hist_load()

    verdicts, breaches = [], []

    # ① CLV 连续 N 窗口为负
    need_win = int(cfg.get("clv_consecutive", 3))
    min_n = int(cfg.get("clv_min_n", 20))
    for ch in CHS:
        series = [(h["_date"], (h.get("clv") or {}).get(ch)) for h in hist]
        series = [(d, v) for d, v in series if v and (v.get("n") or 0) >= min_n
                  and v.get("mean_clv") is not None]
        tail = series[-need_win:]
        consec = 0
        for _, v in reversed(series):
            if float(v["mean_clv"]) < 0:
                consec += 1
            else:
                break
        v = _verdict(round(float(tail[-1][1]["mean_clv"]), 4) if tail else None, 0.0,
                     len(tail), need_win, consec < need_win, True)
        if tail:
            v["consec_neg"] = consec
        verdicts.append({"channel": ch, "rule": "clv_neg_windows", **v})

    # ② ECE
    ece_max = float(cfg.get("ece_max", 0.06))
    for ch in CHS:
        v = _verdict(ece.get(ch), ece_max, ece_n.get(ch, 0), int(cfg.get("ece_min_n", 200)),
                     (ece.get(ch) or 0) <= ece_max, True)
        if ch in cal:           # 方向：ECE 只给幅度，过自信/欠自信靠 cal.gap 单列
            v["bias"] = cal[ch]["bias"]
            v["gap"] = cal[ch]["gap"]
        verdicts.append({"channel": ch, "rule": "ece", **v})

    # ③ ★单调性
    mono_min = int(cfg.get("mono_min_n", 300))
    mono_z = float(cfg.get("mono_min_z", 2.0))
    mono_chs = list(cfg.get("mono_channels") or ["hk", "tg", "hg", "bd", "jz"])
    warn_only = set(cfg.get("warn_only") or [])
    cum, cum_meta = _daily_star_rates()
    for ch in CHS:
        if ch not in mono_chs:      # 只有显式从 mono_channels 摘掉的频道才不判
            verdicts.append({"channel": ch, "rule": "star_monotone", "verdict": "excluded",
                             "value": None, "n": None, "why": "不在 mono_channels"})
            continue
        # 判定窗口 = 全部日档累积（不是 30 天展示窗口）；日档缺失才退回窗口现算
        if (cum.get(ch)):
            buckets = {int(k): b for k, b in cum[ch].items()}
            rsrc = "daily_cumulative"
        else:
            buckets = {int(k): b for k, b in (rates.get(ch) or {}).items()}
            rsrc = "display_window"
        fails, assessed, flips = [], [], []
        for s in (1, 2, 3, 4):
            lo, hi = buckets.get(s), buckets.get(s + 1)
            if not lo or not hi or lo["n"] < mono_min or hi["n"] < mono_min:
                continue
            assessed.append(s + 1)
            z = _z_two(lo["rate"], lo["n"], hi["rate"], hi["n"])
            if hi["rate"] <= lo["rate"]:
                row = {"lower": s, "lower_rate": lo["rate"], "higher": s + 1,
                       "higher_rate": hi["rate"], "z": round(z, 2)}
                # 方向倒挂 + 统计显著（z ≤ -mono_min_z）才算 breach；否则只记 flips 留痕
                (fails if z <= -mono_z else flips).append(row)
        v = _verdict(len(fails), 0, len(assessed), 1, not fails, True)
        v.update({"assessed": assessed, "fails": fails, "flips_nonsignificant": flips,
                  "min_n": mono_min, "min_z": mono_z, "rates_source": rsrc,
                  "rates_window": cum_meta if rsrc == "daily_cumulative" else None,
                  "star_rates": {str(k): b for k, b in sorted(buckets.items())}})
        # warn_only 是通用机制（谁被列进去就只报 warn 不下线）；tg 已按全窗验证「单调成立」
        # 从名单撤出 → 与其它频道同权，不再豁免。
        if ch in warn_only:
            v["severity"] = "warn"
        verdicts.append({"channel": ch, "rule": "star_monotone", **v})

    # ④ 前向阈值离散度
    disp_max = float(cfg.get("thr_dispersion_max", 0.12))
    min_runs = int(cfg.get("thr_min_runs", 3))
    for ch in CHS:
        runs = [[c for c in (h.get("cuts") or {}).get(ch, [])] for h in hist]
        runs = [r for r in runs if r]
        disp = None
        if runs:
            k = min(len(r) for r in runs)
            widths = [max(r[i] for r in runs) - min(r[i] for r in runs) for i in range(k)]
            disp = round(max(widths), 4)
        v = _verdict(disp, disp_max, len(runs), min_runs, (disp or 0) <= disp_max, True)
        verdicts.append({"channel": ch, "rule": "thr_dispersion", **v})

    # severity=warn 的（tg 单调性）只报警不改任何状态：不进 breaches、不进 action、不停频道
    breaches = [v for v in verdicts if v["verdict"] == "breach" and v.get("severity") != "warn"]
    warnings = [v for v in verdicts if v["verdict"] == "breach" and v.get("severity") == "warn"]
    auto = bool(cfg.get("auto_apply", False))
    # 冷启动标记：① 与 ④ 要跨 thr_min_runs 个窗口才有判定意义，窗口不够时整份离线体是"未热身"
    min_runs_w = int(cfg.get("thr_min_runs", 3))
    warmup = len(hist) < min_runs_w
    chans_hit = sorted({v["channel"] for v in breaches})
    body = {
        "status": "ok",
        "date": today,
        "window": [since, until],
        "auto_apply": auto,
        "thresholds": {k: cfg.get(k) for k in ("clv_consecutive", "clv_min_n", "ece_max", "ece_min_n",
                                               "mono_min_n", "mono_min_z", "thr_dispersion_max",
                                               "thr_min_runs")},
        "star_rates_window": cum_meta,
        "cal_trend": _cal_trend(hist),
        "prob_hist_days": prob_days,
        "prob_hist_wrote": prob_wrote,
        "prob_hist_compacted": prob_comp,
        "cal_readiness": cal_ready,
        "history_windows": len(hist),
        "warmup": warmup,
        "warmup_note": ("窗口不足 %d 档：① CLV 连续负、④ 阈值离散度仍无法判定，"
                        "此时的 ok/insufficient_data 不代表规则通过" % min_runs_w) if warmup else "已过热身期",
        "verdicts": verdicts,
        "breaches": [{k: b.get(k) for k in ("channel", "rule", "value", "threshold", "n")}
                     for b in breaches],
        "warnings": [{k: w.get(k) for k in ("channel", "rule", "value", "threshold", "n",
                                            "severity", "fails")}
                     for w in warnings],
        "action": ("none" if not breaches else
                   ("paused:" + ",".join(chans_hit) if auto else "would_pause:" + ",".join(chans_hit))),
        "rule": ("四条自动下线规则只报警不停频道（auto_apply 由人打开）；"
                 "样本未达下限一律 insufficient_data；窗口指标靠 history/ 日档累积；"
                 "warn_only 频道（tg）只报 warn 不进 breaches/action，照发；"
                 "auto_apply=true 时停频道由 compute.settings.channel_enabled 读 breaches 生效"),
    }
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps(body, ensure_ascii=False, sort_keys=True, indent=1), encoding="utf-8")
    print(json.dumps({"date": today, "windows": len(hist), "breaches": len(breaches),
                      "prob_days": prob_days, "wrote": prob_wrote,
                      "compacted": prob_comp["days"],
                      "action": body["action"]}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
