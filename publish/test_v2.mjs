// publish/test_v2.mjs — v2 同构导出的守卫：
// ① 顶层/频道字段齐且口径不伪造（新仓没有的写 null，缺盘口的频道整体不出）；
// ② 展示层口径：winDayOf 10:00 边界、让球中文盘口；
// ③ publish 不重算概率/星级（源码契约：gen_v2 不得出现 poisson/star_of/lambda）；
// ④ 竞彩让球盘挂载：data-rangqiu 原生「主让为负」→ 入 markets.jz 取负翻转。
// 纯离线：合成样本，不打网络、不读 DB。
import { execFileSync } from "node:child_process";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";

const ROOT = join(dirname(fileURLToPath(import.meta.url)), "..");

const PY = `
import json, sys
sys.path.insert(0, ${JSON.stringify(ROOT)})
sys.path.insert(0, ${JSON.stringify(ROOT + "/publish")})
import gen_v2
from compute.predict import fmt
from ingest.sources import odds500

out = {}

def row(fid, date, t, sd, chans, gap=False):
    return {"fid": fid, "date": date,
            "engine": {"status": "ok", "lh": 1.5, "la": 1.0, "lsum": 2.5,
                       "dist": [0.08, 0.20, 0.25, 0.21, 0.14, 0.07, 0.03, 0.02]},
            "channels": chans,
            "display": {"t": t, "sd": sd, "lg": "測試聯賽", "h": "主隊", "a": "客隊",
                        "sc": "1 - 0", "bn": "227", "jn": "周一001",
                        "od": [2.0, 3.4, 3.9], "ah": {"t": "两球半", "w": 0.85}}}

hk = {"channel": "hk", "status": "ok", "pick": "home", "pick_cn": "主胜",
      "prob": 0.55, "cover_prob": 0.55, "star": 3, "gap_watch": False,
      "probs": [0.55, 0.25, 0.20], "notes": []}
tg = {"channel": "tg", "status": "ok", "pick": "total_goals_top3", "pick_cn": "2/3/4",
      "prob": 0.52, "cover_prob": 0.52, "star": 2, "gap_watch": False,
      "top3": [{"total_goals": 2, "prob": 0.25}, {"total_goals": 3, "prob": 0.21},
               {"total_goals": 1, "prob": 0.18}], "notes": []}
hg = {"channel": "hg", "status": "ok", "pick": "away", "pick_cn": "客队受让2.5",
      "probs": [0.45, 0.55], "prob": 0.55, "cover_prob": 0.55, "star": 1,
      "handicap": 2.5, "gap_watch": False, "notes": []}
bd = {"channel": "bd", "status": "ok", "pick": "l", "pick_cn": "让负", "prob": 0.66,
      "cover_prob": 0.66, "star": 0, "handicap": 2.0, "gap_watch": False,
      "probs": [0.14, 0.20, 0.66], "notes": [], "odds": [5.5, 4.0, 1.9]}
jz = {"channel": "jz", "status": "ok", "pick": "w", "pick_cn": "让胜", "prob": 0.58,
      "cover_prob": 0.58, "star": 4, "handicap": 1.0, "gap_watch": False,
      "probs": [0.58, 0.22, 0.20], "notes": [],
      "p3": [0.47, 0.27, 0.26],
      "plain": {"pick": "home", "pick_cn": "主胜", "prob": 0.47}}

doc = {"generated_at": "2026-12-17 00:00:00", "run_id": "T1",
       "window": {"since": "2026-12-14", "until": "2026-12-18"},
       "versions": {"rule_version": "3.40.0"},
       "predictions": [
           row("200", "2026-12-16", "20:00", "2026-12-16", {"hk": hk, "tg": tg, "hg": hg, "bd": bd}),
           row("100", "2026-12-17", "04:00", "2026-12-16", {"hk": hk, "hg": dict(hg, gap_watch=True), "jz": jz}, gap=True),
       ]}
v = gen_v2.build(doc)
ms = v["matches"]

out["count"] = len(ms) == 2
out["sort_order"] = [m["id"] for m in ms] == ["200", "100"]
out["top_fields"] = all(k in ms[0] for k in
                        ("id", "d", "t", "sd", "lg", "h", "a", "sc", "bn", "jn", "od",
                         "ah", "lam", "dist", "pred", "pp", "warn", "watch", "hit", "src"))
out["dist_pass"] = ms[0]["dist"] == [0.08, 0.20, 0.25, 0.21, 0.14, 0.07, 0.03, 0.02]
# 主推：星最高的频道（hk star3 > bd star0）→ 中文方向 + 概率，不是频道名
out["pred_is_cn"] = ms[0]["pred"] == "主胜" and abs(ms[0]["pp"] - 0.55) < 1e-9
out["hk_cn"] = ms[0]["hk"]["d"] == "主" and ms[0]["hk"]["ht"] == "HKJC 主客和"
out["bd_p3"] = len(ms[0]["bd"]["p"]) == 3 and ms[0]["bd"]["p_"] == 0.66
out["hg_p2"] = len(ms[0]["hg"]["p"]) == 2 and ms[0]["hg"]["ht"] == "两球半"
out["tg_top3"] = ms[0]["tg"]["g"] == [[2, 0.25], [3, 0.21], [1, 0.18]] and ms[0]["tg"]["d"] == "2球"
# 缺盘口的频道整体不输出（不是 0 分假记录）
out["jz_absent"] = ("jz" not in ms[0])
# 有盘口才出 jz，且字段齐
j = ms[1].get("jz") or {}
out["jz_emitted"] = ("jz" in ms[1]) and len(j.get("p3") or []) == 3 and j.get("d3") == ["让胜", "让平", "让负"]
out["jz_hcp_block"] = (j.get("hcp") or {}).get("h") == 1 and (j.get("hcp") or {}).get("ht") == "让一球"
out["jz_o_block"] = (j.get("o") or {}).get("d") == "主胜" and (j.get("o") or {}).get("hit") is True
# 竞足两个盘口必须是两块不同数据：o=无让球胜平负对照，主盘/hcp=让球胜平负
out["jz_two_boards_differ"] = (j.get("o") or {}).get("d") != j.get("d") and (j.get("o") or {}).get("p") == 0.47
out["hg_water"] = ms[0]["hg"].get("water") is None and ms[1]["hg"].get("water") is None
# 新仓没有的口径一律 null，不伪造
out["no_fake"] = ms[0]["imp"] is None and ms[0]["cns"] is None and ms[0]["hg"].get("water") is None
# 命中判定：按比分结算（口径 = evaluate/ledger.settle）；观望(star<1)/走盘/无比分 → null，不伪造
out["hit_settled"] = (ms[0]["hk"]["hit"] is True and ms[0]["hit"] is True
                      and ms[0]["tg"]["hit"] is False and ms[0]["bd"]["hit"] is None)
out["warn_gap"] = ms[1]["warn"] == "⚠️" and ms[1]["watch"] == 1 and ms[0]["warn"] == "🟢"
out["check_clean"] = gen_v2.check(v) == []
# 展示层口径：winDayOf 10:00 ~ 次日 10:00
out["win_day"] = (fmt.win_day("2026-12-17", "04:00") == "2026-12-16"
                  and fmt.win_day("2026-12-17", "10:00") == "2026-12-17"
                  and fmt.win_day("2026-12-17", "09:59") == "2026-12-16")
out["hcp_body"] = (fmt.handicap_body(2.5) == "两球半" and fmt.handicap_body(0) == "平手"
                   and fmt.handicap_body(-0.5) == "半球" and fmt.handicap_body(1) == "一球"
                   and fmt.handicap_body(1.75) == "球半/两球")
out["hcp_cn_sign"] = fmt.handicap_cn(1.5).startswith("让") and fmt.handicap_cn(-0.5).startswith("受让")
# publish 不重算概率/星级
src = open(${JSON.stringify(ROOT + "/publish/gen_v2.py")}, encoding="utf-8").read()
out["no_recompute"] = all(t not in src for t in ("poisson", "star_of", "lambda_solver", "venv"))
# 竞彩让球挂载：rangqiu 原生「主让为负」→ markets.jz.handicap 取负翻转
facts = [{"fid": "1", "date": "2026-12-17", "ids": {"jingcai_no": "周四001"}, "markets": {}}]
rows = [{"fid": "1", "date": "2026-12-17", "code": "周四001", "hcp": "-1", "asian": {}}]
st = odds500.attach_ah(facts, rows)
out["jz_attach"] = facts[0]["markets"].get("jz", {}).get("handicap") == 1.0 and st.get("jz_filled") == 1
out["jz_raw_kept"] = facts[0]["markets"]["jz"].get("handicap_raw") == "-1"
bad = [{"fid": "2", "date": "2026-12-17", "ids": {}, "markets": {}}]
odds500.attach_ah(bad, [{"fid": "2", "date": "2026-12-17", "code": "", "hcp": "", "asian": {}}])
out["jz_no_hcp_skip"] = "jz" not in bad[0]["markets"]

print(json.dumps(out))
`;

export default {
  name: "v2_schema_export",
  run() {
    let o = {};
    let err = "";
    try {
      const raw = execFileSync("python3", ["-c", PY], { cwd: ROOT, encoding: "utf8", timeout: 180000 });
      o = JSON.parse(raw.trim().split("\n").pop());
    } catch (e) {
      err = String(e.message || e).slice(0, 200);
    }
    const failures = [];
    const keys = [
      ["count", "场次数与输入一致"],
      ["sort_order", "matches 按 (d,t,id) 排序"],
      ["top_fields", "顶层 v2 同构字段齐"],
      ["dist_pass", "dist 8 档透传不改写"],
      ["pred_is_cn", "主推是中文方向+概率（不是频道名）"],
      ["hk_cn", "hk 方向中文 + HKJC 主客和"],
      ["bd_p3", "bd 三向概率 + p_ 主推概率"],
      ["hg_p2", "hg 两向概率 + 中文盘口"],
      ["tg_top3", "tg Top3 结构 [[球数,概率]]"],
      ["jz_absent", "缺 markets.jz 时 jz 频道整体不输出"],
      ["jz_emitted", "有 markets.jz 时 jz 字段齐（p3/d3）"],
      ["jz_hcp_block", "jz.hcp 块含让球数+让一球文案"],
      ["jz_o_block", "jz.o 块是无让球三向（主胜/平局/客胜）+ 按比分结算 hit"],
      ["hit_settled", "命中判定按比分结算；观望/走盘/无比分留 null"],
      ["jz_two_boards_differ", "竞足两盘口数据不同：o=胜平负对照 / 主盘=让球胜平负"],
      ["hg_water", "胜负过关水位由 SP-1 推出，无水位时不造假"],
      ["no_fake", "新仓没有的口径写 null，不伪造"],
      ["warn_gap", "gap_watch → ⚠️ 且 watch=1"],
      ["check_clean", "结构自检零错误"],
      ["win_day", "winDayOf 10:00 边界（04:00 归前一日）"],
      ["hcp_body", "让球中文盘口表（两球半/平手/一球/球半两球）"],
      ["hcp_cn_sign", "让/受让前缀随符号"],
      ["no_recompute", "publish 不重算概率/星级"],
      ["jz_attach", "竞彩让球盘挂载：rangqiu 取负翻转入 markets.jz"],
      ["jz_raw_kept", "原始 rangqiu 值保留在 handicap_raw"],
      ["jz_no_hcp_skip", "无让球值的场次不写 markets.jz"],
    ];
    for (const [k, label] of keys) if (o[k] !== true) failures.push(label + " (got " + JSON.stringify(o[k]) + ")");
    const total = keys.length + 1;
    if (err) failures.push("python 执行失败: " + err);
    return { passed: total - failures.length, total, failures };
  },
};
