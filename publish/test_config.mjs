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

    // 星档回归守卫（2026-12-23 标定结论，防有人手滑把没依据的星档加回来）：
    // ① bd 不得有 star_cap（★2~★5 已用 n=5221 标定过，封顶是错的）；
    // ② hg 必须 star_cap: 1（★5 切点 0.522 < p_floor.hg 0.524 → 星数不带信息）；
    // ③ bd 不得出现 ★2（★2 51.4% < ★1 52.6%，方向相反）；
    // ④ 没有 star_cap 的频道，各档阈值必须严格高于 p_floor（否则星档只是在重复 floor 的话）。
    const pf = cfg.p_floor || {};
    chk("bd 无 star_cap", (cfg.stars.bd || {}).star_cap === undefined, JSON.stringify((cfg.stars.bd || {}).star_cap));
    chk("hg star_cap = 1", (cfg.stars.hg || {}).star_cap === 1, JSON.stringify((cfg.stars.hg || {}).star_cap));
    chk("bd 表无 ★2 档", !((cfg.stars.bd || {}).table || []).some((x) => Number(x[1]) === 2),
      JSON.stringify((cfg.stars.bd || {}).table));
    for (const [ch, s] of Object.entries(cfg.stars)) {
      if (s.star_cap !== undefined || pf[ch] === null || pf[ch] === undefined) continue;
      const thrs = (s.table || s.fallback_cuts || []).map((x) => (Array.isArray(x) ? Number(x[0]) : Number(x)));
      chk(`stars.${ch} 各档阈值 > p_floor(${pf[ch]})`, thrs.every((v) => v > Number(pf[ch])), JSON.stringify(thrs));
    }

    // ⑤ hk 不得出现 ★1 / ★2：2026-12-23 全窗复算（n=10964）★1 42.1%、★2 49.2%，都低于 hk 整体 52.3%，
    //    且 ★2 49.2% < ★3 57.7% 的档序成立但绝对命中率低于整体均值——挂出来就是「高星级标注低命中」。
    //    撤档靠 p_floor.hk 抬到最低切点(0.518)下面一点(0.5179)：低于地板的锁观望，不再落 ★1 尾巴。
    //    floor 必须「紧贴且严格低于」最低切点，否则 floor 与最低切点之间会长出一条 ★1 长尾。
    {
      const hkTab = (cfg.stars.hk || {}).table || [];
      const hkStars = hkTab.map((x) => Number(x[1]));
      const hkMin = Math.min(...hkStars.filter((v) => Number.isFinite(v)));
      chk("hk 表无 ★1/★2 档", !hkStars.some((v) => v <= 2), JSON.stringify(hkTab));
      chk("hk 最低档 ≥ ★3", hkMin >= 3, `min=${hkMin}`);
      const hkCut = Math.min(...hkTab.map((x) => Number(x[0])));
      chk("hk p_floor 紧贴且严格低于最低切点",
        Number(pf.hk) < hkCut && hkCut - Number(pf.hk) <= 0.005,
        `p_floor.hk=${pf.hk} minCut=${hkCut}`);
    }
    // ⑥ tg 不得出现 ★2 / ★4：tg 全窗 n=10964 五档 64.4/63.0/62.5/61.2/58.5，相邻档 z 全 <1，
    //    中段不可分（只有 ★1 显著偏低）→ 合并成三档 ★5 / ★3 / ★1，不再给没有区分度的 ★4 / ★2 背书。
    {
      const tgStars = ((cfg.stars.tg || {}).table || []).map((x) => Number(x[1]));
      chk("tg 表无 ★2/★4 档", !tgStars.includes(2) && !tgStars.includes(4), JSON.stringify((cfg.stars.tg || {}).table));
    }

    const passed = cases.filter((c) => c.ok).length;
    return { passed, total: cases.length, failures: cases.filter((c) => !c.ok).map((c) => `${c.n} :: ${c.d}`) };
  },
};
