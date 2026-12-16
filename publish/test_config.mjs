// publish/test_config.mjs — 口径与单文件产物守卫（防回归到「外部依赖 / 绝对路径 / 阈值乱序」）。
import { readFileSync, existsSync } from "node:fs";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";

const HERE = dirname(fileURLToPath(import.meta.url));
const ROOT = join(HERE, "..");
const CFG_P = join(ROOT, "dist", "config.json");
const ENG_P = join(ROOT, "dist", "engine.final.js");

export default {
  name: "config_guard(口径版本/阈值序/单文件自足)",
  async run() {
    const cases = [];
    const chk = (n, ok, d = "") => cases.push({ n, ok, d });
    if (!existsSync(CFG_P) || !existsSync(ENG_P)) {
      return { passed: 0, total: 1, failures: ["dist/config.json 或 engine.final.js 缺失"] };
    }
    const cfg = JSON.parse(readFileSync(CFG_P, "utf8"));
    const eng = readFileSync(ENG_P, "utf8");

    // 版本齐备
    for (const f of ["lambda.yaml", "rules.yaml", "channels.yaml"]) {
      chk(`config ${f} 版本存在`, !!(cfg._meta.versions || {})[f], JSON.stringify(cfg._meta.versions));
      chk(`config ${f} sha 存在`, !!(cfg._meta.hashes || {})[f]);
    }
    // 不含绝对路径（跨机可重放）
    chk("config.json 无绝对路径", !JSON.stringify(cfg).includes("/data/data/"));
    // λ 口径
    chk("lambda.method = newton_inverse", cfg.lambda.method === "newton_inverse", cfg.lambda.method);
    chk("legacy 默认关闭", cfg.legacy && cfg.legacy.enabled === false);
    // 评星阈值降序
    for (const [ch, s] of Object.entries(cfg.stars)) {
      const thrs = (s.table || s.fallback_cuts || []).map((x) => (Array.isArray(x) ? x[0] : x));
      const desc = thrs.every((v, i) => i === 0 || thrs[i - 1] >= v);
      chk(`stars.${ch} 阈值降序`, desc, JSON.stringify(thrs));
    }
    // 串关排除清单 + 无 edge 频道
    chk("parlay.exclude 非空", Array.isArray(cfg.parlay.exclude) && cfg.parlay.exclude.length > 0);
    chk("hg 标 edge: none", (cfg.channels.hg || {}).edge === "none");
    chk("parlay.exclude_no_edge = true", cfg.parlay.exclude_no_edge === true);
    // 口径规则句保留
    chk("channels.rule 保留「命中率不跨频道合并」", String(cfg.rule || "").includes("不跨频道合并"));
    // 单文件自足：不得含 import / readFileSync / require
    chk("engine.final.js 无 import 语句", !/^\s*import\s/m.test(eng));
    chk("engine.final.js 无文件读取", !/readFileSync|require\(|node:fs/.test(eng));
    chk("engine.final.js 已内联口径", eng.includes("var __CFG") || eng.includes("const __CFG"));
    chk("engine.final.js 无占位符残留", !eng.includes("__FC_CONFIG__"));

    const passed = cases.filter((c) => c.ok).length;
    return { passed, total: cases.length, failures: cases.filter((c) => !c.ok).map((c) => `${c.n} :: ${c.d}`) };
  },
};
