// publish/test_lgbm.mjs — LGBM v11 迁移守卫（离线，不联网）。
// 主契约:
//   1. 模型资产 models/lgbm_v11.json 身份（sha256/version/n_features/树数/lr）锁定
//   2. FEATURE_NAMES 与模型 feature_names 逐位一致（39 维，顺序不可动）
//   3. calc_model_probs / extract_features / predict_proba 与旧仓 ai_analysis.py 黄金值
//      逐位对齐（旧仓只读参考，新仓不得跨仓 import）
//   4. features_from_fact: hk 优先 → 1x2；无盘口返回 null 不造假；缺源字段置 0.0
//   5. CLI 同输入重跑逐字节一致（generated_at 取快照 created_at，不写 now()）
import { execFileSync } from "node:child_process";
import path from "node:path";

const ROOT = path.resolve(".");
const PY = process.env.PYTHON || "python3";

function py(code) {
  const out = execFileSync(PY, ["-c", code], { cwd: ROOT, encoding: "utf8" });
  return JSON.parse(out.trim().split("\n").pop());
}

const PROBE = `
import json, sys, hashlib
sys.path.insert(0, ".")
from compute.predict import lgbm as L
R = {}

g = json.load(open("publish/fixtures/lgbm_golden.json"))
m = L.load_model()

# 1 模型资产身份
R["sha"] = hashlib.sha256(open("models/lgbm_v11.json", "rb").read()).hexdigest()
R["version"] = m.get("version")
R["n_features_model"] = m.get("n_features")
R["n_trees"] = sum(len(t) for t in m.get("trees") or [])
R["lr"] = m.get("learning_rate")
R["golden_asset"] = g.get("model_asset")
R["golden_sha"] = g.get("model_file_sha256")

# 2 特征名逐位一致
R["names_eq"] = list(L.FEATURE_NAMES) == list(m.get("feature_names") or [])
R["names_eq_golden"] = list(L.FEATURE_NAMES) == list(g["feature_names"])
R["n_names"] = len(L.FEATURE_NAMES)

# 3a calc_model_probs
cmp_out = []
for c in g["case_model_probs"]:
    ow, od, ol, lg = c["in"]
    w, d, l, base = L.calc_model_probs(ow, od, ol, PRIORS := {"英超": (0.45, 0.25, 0.30), "国际友谊赛": (0.40, 0.28, 0.32)}, 0.15, lg)
    cmp_out.append({"out": [w, d, l], "baseline": list(base) if base else None})
R["cmp_out"] = cmp_out
R["cmp_golden"] = g["case_model_probs"]

# 3b extract_features + predict_proba
cf = []
for c in g["case_features"]:
    i = c["in"]
    feats = L.extract_features(
        i["ow"], i["od"], i["ol"],
        i["model_w"], i["model_d"], i["model_l"], i["margin"],
        open_w=i.get("open_w"), open_d=i.get("open_d"), open_l=i.get("open_l"),
        poisson_w=i.get("poisson_w"), poisson_d=i.get("poisson_d"), poisson_l=i.get("poisson_l"),
        implied_w=i.get("implied_w"), implied_d=i.get("implied_d"), implied_l=i.get("implied_l"),
        home_rank=i.get("home_rank"), away_rank=i.get("away_rank"),
        home_pts=i.get("home_pts"), away_pts=i.get("away_pts"),
        home_form_pts=i.get("home_form_pts"), away_form_pts=i.get("away_form_pts"),
        home_form_gd=i.get("home_form_gd"), away_form_gd=i.get("away_form_gd"),
        home_goals_3=i.get("home_goals_3"), away_goals_3=i.get("away_goals_3"),
        home_conceded_3=i.get("home_conceded_3"), away_conceded_3=i.get("away_conceded_3"),
        xg_home_3=i.get("xg_home_3"), xg_away_3=i.get("xg_away_3"),
        xg_home_10=i.get("xg_home_10"), xg_away_10=i.get("xg_away_10"),
    )
    cf.append({"features": list(feats), "proba": list(L.predict_proba(m, feats))})
R["cf_out"] = cf
R["cf_golden"] = g["case_features"]

# 4 features_from_fact 映射
F_HK = {"fid": "900001", "date": "2026-12-19", "league": "英超", "home": "A", "away": "B",
        "markets": {"hk": {"odds": [1.62, 3.8, 5.2], "open": [1.7, 3.6, 4.8]},
                    "1x2": {"odds": [1.70, 3.6, 4.9], "open": [1.72, 3.5, 4.7]}},
        "form": {"home_gd": 0.8, "away_gd": -0.4}}
feats, meta = L.features_from_fact(F_HK, {"英超": (0.45, 0.25, 0.30)})
R["hk_src"] = meta["odds_src"]
R["hk_filled"] = meta["filled"]
R["hk_close"] = [feats[L.FEATURE_NAMES.index(k)] for k in ("pin_close_w", "pin_close_d", "pin_close_l")]
R["hk_open"] = [feats[L.FEATURE_NAMES.index(k)] for k in ("pin_open_w", "pin_open_d", "pin_open_l")]
R["hk_form"] = [feats[L.FEATURE_NAMES.index("home_form_gd")], feats[L.FEATURE_NAMES.index("away_form_gd")]]
R["hk_zero"] = [feats[L.FEATURE_NAMES.index(k)] for k in ("home_rank", "away_rank", "home_pts", "away_pts", "xg_home_3", "xg_away_10")]

F_X2 = {"fid": "900002", "date": "2026-12-19", "league": "西甲", "home": "C", "away": "D",
        "markets": {"1x2": {"odds": [2.10, 3.3, 3.4], "open": [2.05, 3.25, 3.6]}}}
f2, m2 = L.features_from_fact(F_X2, {})
R["x2_src"] = m2["odds_src"]
R["x2_close"] = [f2[L.FEATURE_NAMES.index(k)] for k in ("pin_close_w", "pin_close_d", "pin_close_l")]
R["x2_open"] = [f2[L.FEATURE_NAMES.index("pin_open_w")]]

F_NO = {"fid": "900003", "date": "2026-12-19", "league": "西甲", "home": "E", "away": "F", "markets": {}}
f3, m3 = L.features_from_fact(F_NO, {})
R["no_odds_none"] = f3 is None
R["no_odds_src"] = m3["odds_src"]

# predict_facts: 无模型 → status no_model；无盘口 → no_odds；其余 ok
recs = L.predict_facts([F_HK, F_X2, F_NO], {"英超": (0.45, 0.25, 0.30)})
R["recs"] = [{k: r.get(k) for k in ("fid", "status", "dir", "n_filled")} for r in recs]
R["recs_sorted"] = [r["fid"] for r in recs]

print(json.dumps(R, ensure_ascii=False))
`;

function close(a, b, tol = 1e-9) {
  if (a === null || b === null || a === undefined || b === undefined) return a === b;
  if (Array.isArray(a) && Array.isArray(b)) {
    return a.length === b.length && a.every((v, i) => close(v, b[i], tol));
  }
  return Math.abs(a - b) <= tol;
}

export default {
  name: "lgbm_v11",
  async run() {
    let R;
    try {
      R = py(PROBE);
    } catch (e) {
      return { passed: 0, total: 1, failures: [`probe 失败: ${e.message}`] };
    }
    const cases = [];
    const ok = (name, cond, detail) => cases.push({ name, pass: !!cond, detail });

    // 1 模型资产身份
    ok("模型资产 sha256 与黄金一致", R.sha === R.golden_sha, `${String(R.sha).slice(0, 12)} vs ${String(R.golden_sha).slice(0, 12)}`);
    ok("资产路径固定 models/lgbm_v11.json", R.golden_asset === "models/lgbm_v11.json", String(R.golden_asset));
    ok("模型 version=11", Number(R.version) === 11, String(R.version));
    ok("模型 n_features=39", Number(R.n_features_model) === 39, String(R.n_features_model));
    ok("树数=360(120×3类)", Number(R.n_trees) === 360, String(R.n_trees));
    ok("learning_rate=0.05", Math.abs(Number(R.lr) - 0.05) < 1e-12, String(R.lr));

    // 2 特征名顺序
    ok("FEATURE_NAMES 与模型 feature_names 逐位一致", R.names_eq === true, "");
    ok("FEATURE_NAMES 与黄金 fixture 一致", R.names_eq_golden === true, "");
    ok("特征 39 维", Number(R.n_names) === 39, String(R.n_names));

    // 3a calc_model_probs
    for (let i = 0; i < R.cmp_golden.length; i++) {
      const g = R.cmp_golden[i], o = R.cmp_out[i];
      ok(`calc_model_probs[${i}] 概率对齐旧仓`, close(o.out, g.out), JSON.stringify([o.out, g.out]));
      ok(`calc_model_probs[${i}] baseline 对齐`, close(o.baseline, g.baseline), JSON.stringify([o.baseline, g.baseline]));
    }

    // 3b extract_features + predict_proba
    for (let i = 0; i < R.cf_golden.length; i++) {
      const g = R.cf_golden[i], o = R.cf_out[i];
      ok(`extract_features[${i}] 39 维对齐旧仓`, close(o.features, g.features), "");
      ok(`predict_proba[${i}] 概率对齐旧仓`, close(o.proba, g.proba, 1e-9), JSON.stringify([o.proba, g.proba]));
      ok(`predict_proba[${i}] 归一化`, Math.abs(o.proba.reduce((a, b) => a + b, 0) - 1) < 1e-9, "");
    }

    // 4 features_from_fact 映射
    ok("hk 盘口优先取 hk", R.hk_src === "hk", String(R.hk_src));
    // pin_* 特征是「去水后的隐含概率」而非原始赔率（训练端口径）
    const dew = (a) => { const s = a.reduce((x, y) => x + 1 / y, 0); return a.map((o) => (1 / o) / s); };
    ok("hk close 入 pin_close*（去水隐含概率）", close(R.hk_close, dew([1.62, 3.8, 5.2]), 1e-6), JSON.stringify(R.hk_close));
    ok("hk close 特征和为 1", Math.abs(R.hk_close.reduce((a, b) => a + b, 0) - 1) < 1e-9, "");
    ok("hk open 入 pin_open*（去水隐含概率）", close(R.hk_open, dew([1.7, 3.6, 4.8]), 1e-6), JSON.stringify(R.hk_open));
    ok("form.gd 入 home/away_form_gd", close(R.hk_form, [0.8, -0.4], 1e-9), JSON.stringify(R.hk_form));
    ok("无源特征如实置 0.0", close(R.hk_zero, [0, 0, 0, 0, 0, 0], 1e-9), JSON.stringify(R.hk_zero));
    ok("无 hk 时落 1x2", R.x2_src === "1x2", String(R.x2_src));
    ok("1x2 close 入 pin_close*（去水隐含概率）", close(R.x2_close, dew([2.1, 3.3, 3.4]), 1e-6), JSON.stringify(R.x2_close));
    ok("1x2 open 入 pin_open*（去水隐含概率）", close(R.x2_open, [dew([2.05, 3.25, 3.6])[0]], 1e-6), JSON.stringify(R.x2_open));
    ok("无盘口 → features None（不造假）", R.no_odds_none === true, "");
    ok("无盘口 src=None", R.no_odds_src === null, String(R.no_odds_src));

    // predict_facts 状态机
    const st = Object.fromEntries(R.recs.map((r) => [r.fid, r.status]));
    ok("有盘口 → status ok", st["900001"] === "ok" && st["900002"] === "ok", JSON.stringify(st));
    ok("无盘口 → status no_odds", st["900003"] === "no_odds", JSON.stringify(st));
    ok("三场都出记录（不静默丢场）", R.recs.length === 3, String(R.recs.length));

    // 5 CLI 同输入重跑逐字节一致（generated_at 取快照 created_at，不写 now()）
    try {
      const { mkdtempSync, writeFileSync, readFileSync, rmSync } = await import("node:fs");
      const os = await import("node:os");
      const tmp = mkdtempSync(path.join(os.tmpdir(), "lgbdet"));
      const snap = path.join(tmp, "matches_20261219.json");
      writeFileSync(snap, JSON.stringify({
        date: "2026-12-19", created_at: "2026-12-18 12:00:00",
        facts: [
          { fid: "910001", date: "2026-12-19", league: "英超", home: "A", away: "B",
            markets: { hk: { odds: [1.62, 3.8, 5.2], open: [1.7, 3.6, 4.8] } } },
          { fid: "910002", date: "2026-12-19", league: "西甲", home: "C", away: "D",
            markets: { "1x2": { odds: [2.1, 3.3, 3.4] } } },
        ],
      }));
      const a = path.join(tmp, "a.json"), b = path.join(tmp, "b.json");
      execFileSync(PY, ["-m", "compute.predict.lgbm", "--snapshot", snap, "--out", a], { cwd: ROOT, encoding: "utf8" });
      execFileSync(PY, ["-m", "compute.predict.lgbm", "--snapshot", snap, "--out", b], { cwd: ROOT, encoding: "utf8" });
      const ja = JSON.parse(readFileSync(a, "utf8")), jb = JSON.parse(readFileSync(b, "utf8"));
      ok("CLI 重跑逐字节一致", readFileSync(a, "utf8") === readFileSync(b, "utf8"), "");
      ok("generated_at 取快照 created_at（不写 now）", ja.generated_at === "2026-12-18 12:00:00", String(ja.generated_at));
      ok("CLI 输出 records 2 条且按 fid 稳定", ja.records.length === 2 && ja.records[0].fid === "910001", JSON.stringify(ja.records.map((r) => r.fid)));
      ok("旁路只写 lgbm.json（不改 predictions）", !JSON.stringify(ja).includes("prediction"), "");
      rmSync(tmp, { recursive: true, force: true });
    } catch (e) {
      ok("CLI 重跑逐字节一致", false, e.message);
      ok("generated_at 取快照 created_at（不写 now）", false, "");
      ok("CLI 输出 records 2 条且按 fid 稳定", false, "");
      ok("旁路只写 lgbm.json（不改 predictions）", false, "");
    }

    const failures = cases.filter((c) => !c.pass).map((c) => `${c.name} ${c.detail || ""}`.trim());
    return { passed: cases.length - failures.length, total: cases.length, failures };
  },
};
