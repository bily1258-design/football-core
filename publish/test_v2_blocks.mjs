// publish/test_v2_blocks.mjs — a5-B 六块导出守卫（channels/factors/star_rule/parlay/parlay_view/today）
// ① 六块齐、结构对（check_blocks 空错）；
// ② channels 命中率 = evaluate/ledger 累计（★1~★5 求和），cns_th/watch 无口径 → null 不造假；
// ③ factors 分差档用 evaluate/ledger.py::settle 同一口径现算；LGBM/深盘买上盘无样本 → null；
// ④ star_rule 数值全部来自 config/rules.yaml（改阈值即变），硬编码 = 失败；
// ⑤ parlay_view 票面来自 dist/parlay.json by_channel，缺赔率 → bonus 为 null 不编造；
// ⑥ today 当日命中走同一结算口径，top 按星级降序。
import { execFileSync } from "node:child_process";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";

const ROOT = join(dirname(fileURLToPath(import.meta.url)), "..");

const PY = String.raw`
import json, sys
sys.path.insert(0, ".")
from publish import v2_blocks as B

rules = B.load_rules()

ledger = {"window": ["2026-12-15", "2026-12-19"], "by_channel_star": {
    "hk": {"star1": {"n": 10, "hit": 2, "miss": 8, "push": 0},
           "star5": {"n": 4, "hit": 3, "miss": 1, "push": 0}},
    "tg": {"star2": {"n": 5, "hit": 3, "miss": 2, "push": 0}},
    "bd": {"star3": {"n": 0, "hit": 0, "miss": 0, "push": 0}}}}

# 已完场：hk 主胜(home) 2-0 → hit；gap = 0.75-0.15 = 0.60 → gap_gt10
pred_doc = {"run_id": "R1", "generated_at": "2026-12-19T00:00:00", "window": {"since": "2026-12-15", "until": "2026-12-19"},
            "versions": {"rule_version": "3.40.0"},
            "predictions": [
  {"fid": "A", "date": "2026-12-18", "engine": {},
   "display": {"t": "20:00", "lg": "英超", "h": "甲", "a": "乙", "sc": "2-0", "jn": "周六001"},
   "channels": {"hk": {"channel": "hk", "pick": "home", "pick_cn": "主胜", "prob": 0.75,
                       "probs": [0.75, 0.15, 0.10], "star": 5, "gap_watch": False}}},
  {"fid": "B", "date": "2026-12-18", "engine": {},
   "display": {"t": "21:00", "lg": "英超", "h": "丙", "a": "丁", "sc": "1-0", "jn": "周六002"},
   "channels": {"hk": {"channel": "hk", "pick": "away", "pick_cn": "客胜", "prob": 0.40,
                       "probs": [0.35, 0.25, 0.40], "star": 2, "gap_watch": False}}},
  {"fid": "C", "date": "2026-12-19", "engine": {},
   "display": {"t": "23:00", "lg": "英超", "h": "戊", "a": "己", "sc": "", "jn": "周日001"},
   "channels": {"hk": {"channel": "hk", "pick": "home", "pick_cn": "主胜", "prob": 0.60,
                       "probs": [0.60, 0.22, 0.18], "star": 4, "gap_watch": False}}}]}

def leg(fid, p, sp):
    return {"ch": "jz", "id": fid, "date": "2026-12-18", "t": "20:00", "lg": "日職聯",
            "h": "H" + fid, "a": "A" + fid, "no": "", "dir": "让负", "ht": "让负",
            "hcp": 1.0, "p": p, "star": 5, "sp": sp, "hit": None}

parlay_doc = {"n_legs": 8, "by_channel": {"jz": {"n_legs": 3,
              "legs": [leg("1", 0.66, 1.9), leg("2", 0.62, None), leg("3", 0.60, 2.1)],
              "sizes": {"3": {"n": 1, "combos": [{"size": 3, "cover": 24.6, "bonus": None,
                                                  "legs": [leg("1", 0.66, 1.9), leg("2", 0.62, None), leg("3", 0.60, 2.1)]}]},
                        "4": {"n": 0, "combos": []}}},
              "bd": {"n_legs": 0, "legs": [], "sizes": {}}, "hk": {"n_legs": 0, "legs": [], "sizes": {}}}}

doc = B.build(pred_doc, ledger, parlay_doc, rules)
out = {}

out["six_keys"] = all(isinstance(doc.get(k), dict) for k in
                      ("channels", "factors", "star_rule", "parlay", "parlay_view", "today"))
out["check_clean"] = B.check_blocks(doc) == []
bad = dict(doc); bad.pop("channels")
out["check_catches_missing"] = len(B.check_blocks(bad)) > 0

hk = doc["channels"]["hk"]
out["ch_n_sum"] = hk["n"] == 14 and hk["hit"] == 5
out["ch_rate"] = abs((hk["rate"] or 0) - 35.7) < 0.11
out["ch_star_rate"] = abs(hk["stars"]["5"]["rate"] - 75.0) < 0.01 or hk["stars"]["5"]["rate"] == 75.0
out["ch_no_fake_cns"] = hk["cns_th"] is None and hk["watch"]["n"] is None
out["ch_zero_star_null"] = hk["stars"]["0"]["n"] is None

# channels_from_matches：与页面同源现算（hit=null / star<1 不入样本；n = 星级求和）
cm = B.channels_from_matches([
    {"d": "2026-12-01", "hk": {"star": 3, "hit": True}, "tg": {"star": 1, "hit": False}},
    {"d": "2026-12-02", "hk": {"star": 3, "hit": None}, "tg": {"star": 0, "hit": True}},
    {"d": "2026-12-03", "hk": {"star": 5, "hit": False}},
])
h2 = cm["hk"]
out["cm_stars_ok"] = (h2["n"] == 2 and h2["hit"] == 1 and abs(h2["rate"] - 50.0) < 0.01
                      and h2["stars"]["3"]["n"] == 1 and h2["stars"]["3"]["hit"] == 1
                      and h2["stars"]["5"]["n"] == 1 and h2["stars"]["5"]["hit"] == 0
                      and h2["stars"]["1"]["n"] == 0 and h2["stars"]["1"]["rate"] is None)
out["cm_null_and_zero_skipped"] = (cm["tg"]["n"] == 1 and cm["tg"]["hit"] == 0
                                   and cm["tg"]["stars"]["0"]["n"] is None)
out["cm_window"] = h2["window"] == ["2026-12-01", "2026-12-03"]
out["cm_none_when_empty"] = B.channels_from_matches([{"d": "2026-12-01"}]) is None

# daily_from_matches：逐日战绩（候补⑧），与 channels_from_matches 共用 _agg_by → 口径单点
dym = [
    {"d": "2026-12-01", "hk": {"star": 3, "hit": True}, "tg": {"star": 1, "hit": False}},
    {"d": "2026-12-02", "hk": {"star": 3, "hit": None}, "tg": {"star": 0, "hit": True}},
    {"d": "2026-12-03", "hk": {"star": 5, "hit": False}},
]
dy = B.daily_from_matches(dym)
dyr = {r["d"]: r for r in dy["rows"]}
# 12-02 全是 hit=null / ★0 → 无已结算样本，整天不出行（不编 0 行）
out["dy_rows"] = [r["d"] for r in dy["rows"]] == ["2026-12-03", "2026-12-01"]
out["dy_vals"] = (dyr["2026-12-01"]["ch"]["hk"]["n"] == 1 and dyr["2026-12-01"]["ch"]["hk"]["hit"] == 1
                  and dyr["2026-12-03"]["ch"]["hk"]["n"] == 1 and dyr["2026-12-03"]["ch"]["hk"]["hit"] == 0
                  and dyr["2026-12-01"]["ch"]["tg"]["n"] == 1 and dyr["2026-12-01"]["ch"]["tg"]["hit"] == 0
                  and dyr["2026-12-01"]["ch"]["hg"]["n"] == 0 and dyr["2026-12-01"]["ch"]["hg"]["rate"] is None)
out["dy_m"] = dyr["2026-12-01"]["m"] == 1 and dyr["2026-12-03"]["m"] == 1
out["dy_sum_eq_cm"] = (sum(r["ch"]["hk"]["n"] for r in dy["rows"]) == h2["n"]
                       and sum(r["ch"]["tg"]["n"] for r in dy["rows"]) == cm["tg"]["n"])
out["dy_none_when_empty"] = B.daily_from_matches([{"d": "2026-12-01"}]) is None
out["dy_scope"] = isinstance(dy.get("scope"), str) and "★0" in dy["scope"]

f = doc["factors"]
# A 命中(gap 0.60→gt10)、B 未中(排序后 0.40-0.35=0.05 → 05_10 下边界)；C 未完场不计
out["fac_gap"] = (f["gap_gt10"]["n"] == 1 and f["gap_gt10"]["hit"] == 1
                  and f["gap_05_10"]["n"] == 1 and f["gap_05_10"]["hit"] == 0)
out["fac_no_fake"] = f["lgbm_on"]["rate"] is None and f["depth_fav"]["n"] is None
# 三块对照（LGBM 同向/反向、深盘买上盘）都守同一条不编数规则：n 有值 ⇔ rate 有值
out["fac_pair"] = all((b["n"] is None) == (b["rate"] is None)
                      for b in (f["lgbm_on"], f["lgbm_off"], f["depth_fav"]))

sr = doc["star_rule"]
hk_thr = [float(r[0]) for r in rules["stars"]["hk"]["table"]]
out["sr_from_config"] = sr["thr"] == hk_thr and str(hk_thr[0]) in sr["text"]
out["sr_deep_watch"] = "深盘" in sr["text_alt"] and str(rules["adjust"]["deep_handicap_watch"]) in sr["text_alt"]
out["sr_parlay_min"] = sr["parlay_min"] == int(rules["parlay"]["min_star"])
# 显示项不得漏 Python None：p_floor 里 jz/tg 无地板 → 必须写成文字，页面上不能出现 "None"
out["sr_floor_no_none"] = ("None" not in (sr.get("text_floor") or "")) and ("None" not in json.dumps(sr, ensure_ascii=False))

pa = doc["parlay"]
out["pa_min_star"] = pa["min_star"] == int(rules["parlay"]["min_star"]) and set(pa["ch"]) == {"hk", "tg", "bd", "hg", "jz"}

pv = doc["parlay_view"]["ch"]["jz"]
tkt = (pv["sizes"]["3"]["tickets"] or [{}])[0]
out["pv_legs"] = pv["legs"] == 3 and pv["sizes"]["3"]["n"] == 1
out["pv_cover"] = tkt.get("cover") == 24.6 and tkt.get("status") == "pend"
out["pv_bonus_no_fake"] = tkt.get("bonus") is None
out["pv_empty_ch_ok"] = doc["parlay_view"]["ch"]["hk"]["sizes"]["3"]["n"] == 0

td = doc["today"]
out["td_date"] = td["date"] == "2026-12-19" and td["matches"] == 1 and td["done"] == 0
# 12-19 未开赛 → 当日无结算样本
out["td_pending_null"] = td["by_ch"]["hk"]["n"] is None
out["td_top_sorted"] = (td["top"][0]["star"] or 0) >= 4 and td["top"][0]["id"] == "C"

# 结算口径一致性：把 A 挪到当日窗口 → today 应记 1 场 1 中
pred2 = json.loads(json.dumps(pred_doc))
for p in pred2["predictions"]:
    if p["fid"] == "A":
        p["date"] = "2026-12-19"
t2 = B.today(pred2)
out["td_settle_reuse"] = t2["by_ch"]["hk"]["n"] == 1 and t2["by_ch"]["hg"]["n"] is None
out["td_day_done"] = t2["done"] == 1 and t2["by_ch"]["hk"]["hit"] == 1
print(json.dumps(out, ensure_ascii=False))
`;

export default {
  name: "v2_blocks",
  run() {
    const failures = [];
    let total = 0;
    const ok = (c, label) => { total++; if (!c) failures.push(label); };
    let res = {};
    try {
      const raw = execFileSync("python3", ["-c", PY], { cwd: ROOT, encoding: "utf8", timeout: 120000 });
      res = JSON.parse(raw.trim().split("\n").pop());
    } catch (e) {
      return { passed: 0, total: 1, failures: ["python 侧六块导出跑不起来: " + String(e).slice(0, 400)] };
    }
    const checks = [
      ["six_keys", "channels/factors/star_rule/parlay/parlay_view/today 六块齐全且为对象"],
      ["check_clean", "check_blocks 对完好文档返回空错"],
      ["check_catches_missing", "check_blocks 能抓出缺块"],
      ["ch_n_sum", "channels 命中数 = ledger 各星级求和（★0 观望不计）"],
      ["ch_rate", "channels 命中率为百分比一位小数"],
      ["ch_star_rate", "channels 分星级命中率正确"],
      ["ch_no_fake_cns", "新仓无 CNS 一致度 → cns_th/watch 为 null，不造假"],
      ["ch_zero_star_null", "★0 观望星级不给样本数"],
      ["cm_stars_ok", "channels_from_matches 星级样本/命中率现算（hit=null 不计）"],
      ["cm_null_and_zero_skipped", "channels_from_matches 跳过 hit=null 与 ★0"],
      ["cm_window", "channels_from_matches window 取 matches 日期区间"],
      ["cm_none_when_empty", "channels_from_matches 无已结算行返回 None（退回 ledger）"],
      ["dy_rows", "daily_from_matches 按日期降序出逐日行"],
      ["dy_vals", "daily_from_matches 逐日样本/命中与 channels 同口径"],
      ["dy_m", "daily_from_matches 每日场次数 m"],
      ["dy_sum_eq_cm", "daily 各日 n 之和 = channels_from_matches 的 n（口径单点）"],
      ["dy_none_when_empty", "daily_from_matches 无已结算行返回 None"],
      ["dy_scope", "daily 块写明口径（★0 观望不计）"],
      ["fac_gap", "factors 分差档用已完场样本现算（gap_gt10 1/2）"],
      ["fac_no_fake", "LGBM/深盘买上盘无样本 → rate/n 为 null"],
      ["fac_pair", "LGBM 同向/反向/深盘买上盘三块 n 与 rate 同空同有（不编数）"],
      ["sr_from_config", "star_rule 阈值取自 config/rules.yaml"],
      ["sr_deep_watch", "star_rule 写明深盘≥1.5 一律观望（取自 rules.yaml）"],
      ["sr_parlay_min", "star_rule.parlay_min 取自 rules.yaml"],
      ["sr_floor_no_none", "star_rule 无 Python None 泄漏（无地板写「不设地板」）"],
      ["pa_min_star", "parlay 五频道齐，min_star 取自 rules.yaml"],
      ["pv_legs", "parlay_view 票面来自 dist/parlay.json by_channel"],
      ["pv_cover", "票面联合覆盖与状态 pend 正确"],
      ["pv_bonus_no_fake", "缺赔率的腿 → bonus 为 null 不编造"],
      ["pv_empty_ch_ok", "无腿频道给 0 张票不报错"],
      ["td_date", "today 取窗口最大比赛日且计数正确"],
      ["td_pending_null", "未完场当日不给命中率（null）"],
      ["td_top_sorted", "today.top 按星级降序取最高星"],
      ["td_settle_reuse", "today 结算复用 evaluate/ledger 口径"],
      ["td_day_done", "today.done 与命中数一致"],
    ];
    for (const [k, label] of checks) ok(res[k] === true, label);
    return { passed: total - failures.length, total, failures };
  },
};
