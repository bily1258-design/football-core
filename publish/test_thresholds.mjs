// publish/test_thresholds.mjs — 星级阈值标定的守卫：
// ① 分位数切点在「取值撞点」上不得塌缩到同一取值；② 单调判定必须能报出倒挂；
// ③ 网格搜索：真单调数据要找到切点、纯噪声数据要如实报 monotone=false；④ auto_apply 恒 false。
// 纯离线、造合成样本，不打网络、不读 DB。
import { execFileSync } from "node:child_process";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";

const ROOT = join(dirname(fileURLToPath(import.meta.url)), "..");

const PY = `
import json, random, sys
sys.path.insert(0, ${JSON.stringify(ROOT)})
from evaluate.backtest import calibrate_thresholds as CT

random.seed(7)
out = {}

# ① 撞点：80% 的样本落在同一个取值 0.615 上（λ 量化后的真实形态）
rows = [(0.615, random.randint(0, 1)) for _ in range(4000)]
rows += [(round(random.uniform(0.50, 0.72), 3), random.randint(0, 1)) for _ in range(1000)]
r = CT.thresholds(rows, (0.06, 0.10, 0.12, 0.30))
cuts = r["cuts"]
out["cuts_distinct"] = all(a > b for a, b in zip(cuts, cuts[1:]))
out["levels5"] = sorted(l["star"] for l in r["levels"]) == [1, 2, 3, 4, 5]
out["auto_apply_false"] = r["auto_apply"] is False
out["quantile_has_monotone_key"] = isinstance(r.get("monotone"), dict)
out["quantile_flagged"] = (r["monotone"]["ok"] is False)   # 撞点随机数据必被标不单调

# ② monotone()：单调 vs 倒挂
good = [{"star": s, "thr": 0, "n": 500, "hit_rate": h} for s, h in [(1, .50), (2, .55), (3, .60), (4, .65), (5, .70)]]
bad = [{"star": s, "thr": 0, "n": 500, "hit_rate": h} for s, h in [(1, .50), (2, .60), (3, .58), (4, .66), (5, .70)]]
out["monotone_ok_true"] = CT.monotone(good)["ok"] is True
out["monotone_ok_false"] = CT.monotone(bad)["ok"] is False
out["monotone_fails_text"] = bool(CT.monotone(bad)["fails"]) and "★3" in CT.monotone(bad)["fails"][0]

# ③ 网格搜索：真单调（命中率随概率升）
sig = []
for _ in range(6000):
    p = round(random.uniform(0.5, 0.8), 3)
    h = 1 if random.random() < (p - 0.5) * 0.6 + 0.45 else 0
    sig.append((p, h))
s = CT.search_cuts(sig)
out["search_ok"] = bool(s["monotone"]["ok"])
out["search_cuts4"] = bool(s["cuts"]) and len(s["cuts"]) == 4 and all(a > b for a, b in zip(s["cuts"], s["cuts"][1:]))
out["search_min_n"] = min(l["n"] for l in s["levels"]) >= CT.MIN_N
out["search_auto_apply_false"] = s["auto_apply"] is False

# ④ 纯噪声：概率与命中率无关 → 必须如实报 false + 给 star_cap 建议
# 严格非单调：每个取值都给一命中一不中 → 任何切法每档命中率恒为 0.5
noise = []
for _ in range(3000):
    pv = round(random.uniform(0.5, 0.8), 3)
    noise += [(pv, 1), (pv, 0)]
z = CT.search_cuts(noise)
out["noise_flagged"] = (z["monotone"]["ok"] is False)
out["noise_levels_empty"] = z["levels"] == []
out["noise_has_suggestion"] = isinstance(z.get("suggestion"), str) and "star_cap" in z["suggestion"]


# ⑤ 口径只有一处：collect 必须复用生产 predict_fact，不得自己重算概率
srcf = open(${JSON.stringify(ROOT + "/evaluate/backtest/calibrate_thresholds.py")}, encoding="utf-8").read()
body = srcf.split("def collect(")[1].split("MIN_N")[0]
out["collect_uses_prod"] = ("predict_fact" in body) and ("lambda_solver" not in body) and ("top_total_goals" not in body)
out["has_hit_table"] = all(k in srcf for k in ['"hk"', '"tg"', '"w"', '"d"'])

print(json.dumps(out))
`;

export default {
  name: "star_threshold_calibration",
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
      ["cuts_distinct", "撞点上分位切点不得塌缩到同一取值"],
      ["levels5", "thresholds 输出 5 档"],
      ["auto_apply_false", "只出建议 auto_apply=false"],
      ["quantile_has_monotone_key", "thresholds 带 monotone 校验字段"],
      ["quantile_flagged", "撞点随机数据被标 monotone=false"],
      ["monotone_ok_true", "严格递增判 ok"],
      ["monotone_ok_false", "倒挂判 not ok"],
      ["monotone_fails_text", "倒挂 fails 指到具体档位"],
      ["search_ok", "真单调数据搜索到严格单调切点"],
      ["search_cuts4", "搜索给 4 个严格递减切点"],
      ["search_min_n", "搜索每档 ≥ MIN_N 样本"],
      ["search_auto_apply_false", "搜索只出建议"],
      ["noise_flagged", "纯噪声如实报 monotone=false"],
      ["noise_levels_empty", "纯噪声不给切点"],
      ["noise_has_suggestion", "纯噪声给 star_cap 降级建议"],
      ["collect_uses_prod", "collect 复用生产 predict_fact（口径只有一处）"],
      ["has_hit_table", "命中判定覆盖 hk/tg/让球三向"],
    ];
    for (const [k, label] of keys) if (o[k] !== true) failures.push(label + " (got " + JSON.stringify(o[k]) + ")");
    const total = keys.length + 1;
    if (err) failures.push("python 执行失败: " + err);
    return { passed: total - failures.length, total, failures };
  },
};
