// compute/engine/build.mjs — dev/src/* 分域模块 → dist/engine.final.js 单文件（自带口径）。
// 幂等：同样输入逐字节一致（无时间戳、模块顺序固定、CFG 内联 sort_keys JSON）。
import { readFileSync, writeFileSync, mkdirSync, existsSync } from "node:fs";
import { createHash } from "node:crypto";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";

const HERE = dirname(fileURLToPath(import.meta.url));
const ROOT = join(HERE, "..", "..");                 // football-core/
const SRC = join(HERE, "src");
const OUT = join(ROOT, "dist", "engine.final.js");
const CFG_JSON = join(ROOT, "dist", "config.json");

// 固定顺序 = 依赖顺序
const ORDER = ["config.mjs", "dewater.mjs", "poisson.mjs", "lambda.mjs", "stars.mjs", "predict.mjs"];

export const API = ["predictFact", "baseEngine", "CHANNELS", "chHk", "chTg", "chHg", "chBd", "chJz",
  "dewater", "power", "tri", "handicap2way", "handicap3way", "topTotalGoals",
  "solve", "solveRatio", "totalTargetFromMarket", "starOf", "calibrateTri", "applyAdjust",
  "pFloor", "minP", "cfgGet", "CFG"];

function stripModule(src) {
  return src
    .replace(/^\s*import\s[^;]*;\s*$/gm, "")          // 单行 import
    .replace(/^export\s+(?=(const|let|var|function|class)\b)/gm, "")
    .trim();
}

function build() {
  if (!existsSync(CFG_JSON)) throw new Error("dist/config.json 缺失：先跑 publish/gen_real.py 的口径导出");
  const cfg = JSON.parse(readFileSync(CFG_JSON, "utf8"));
  const cfgLiteral = JSON.stringify(cfg);            // config.json 已 sort_keys

  const parts = ORDER.map((f) => {
    let s = stripModule(readFileSync(join(SRC, f), "utf8"));
    for (const name of API) { /* 无副作用：仅用于最终导出表 */ }
    return `// ── ${f} ──────────────────────────────────────────\n${s}`;
  });

  const head = [
    "/* engine.final.js — 由 compute/engine/build.mjs 从 compute/engine/src/*.mjs 生成，勿手改。",
    ` * 生成器版本: 1.0.0`,
    ` * 口径版本: ${JSON.stringify(cfg._meta && cfg._meta.versions)}`,
    " */",
  ].join("\n");

  const body = parts.join("\n\n");
  const footer = `\nexport { ${API.join(", ")} };\n`;
  let out = `${head}\n\nconst __CFG = ${cfgLiteral};\n\n${body}\n${footer}`;
  // config.mjs 里的占位符替换为内联口径
  out = out.replace("/*__FC_CONFIG__*/ null", "__CFG");
  if (out.includes("__FC_CONFIG__")) throw new Error("CFG 占位符未替换成功");
  return out;
}

function main() {
  const js = build();
  mkdirSync(dirname(OUT), { recursive: true });
  let prev = null;
  if (existsSync(OUT)) prev = readFileSync(OUT, "utf8");
  if (prev === js) {
    console.log("engine.final.js 未变（幂等）");
  } else {
    writeFileSync(OUT, js);
    console.log(prev === null ? "engine.final.js 已生成" : "engine.final.js 已更新");
  }
  const sha = createHash("sha256").update(js).digest("hex");
  console.log(JSON.stringify({ out: OUT, bytes: Buffer.byteLength(js), sha256: sha }));
}

if (process.argv[1] && process.argv[1].endsWith("build.mjs")) main();
export { build };
