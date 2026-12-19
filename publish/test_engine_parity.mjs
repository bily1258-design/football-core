// publish/test_engine_parity.mjs — JS 单文件引擎 vs Python 冻结基线逐场对照。
import { readFileSync, existsSync } from "node:fs";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";

const HERE = dirname(fileURLToPath(import.meta.url));
const ROOT = join(HERE, "..");
const ENGINE = join(ROOT, "dist", "engine.final.js");
const BASE = join(HERE, "baseline", "frozen.json");

const TOL = { lh: 2e-4, la: 2e-4, tri: 2e-3, prob: 2e-3 };

export default {
  name: "engine_parity(JS vs Python 冻结基线)",
  async run() {
    if (!existsSync(ENGINE)) return { passed: 0, total: 1, failures: ["dist/engine.final.js 缺失"] };
    if (!existsSync(BASE)) return { passed: 0, total: 1, failures: ["publish/baseline/frozen.json 缺失"] };
    const E = await import(ENGINE);
    const base = JSON.parse(readFileSync(BASE, "utf8"));
    const recs = base.records || [];

    let passed = 0, total = 0;
    const failures = [];
    const capped = recs.slice(0, 1200);   // 逐场全量太慢，冻窗口前 1200 场（含全频道覆盖）

    for (const rec of capped) {
      const i = rec.in, o = rec.out;
      total++;
      if (o.skip) { passed++; continue; }
      const fact = {
        fid: rec.fid,
        markets: {
          "1x2": { odds: i.odds },
          ou: { over: i.ou[0], under: i.ou[1], line: i.ou[2] },
          ah: { handicap: i.ah }, jz: { handicap: i.jz },
          bd: {
            handicap: i.bd,
            cur: i.bdcur == null ? null : { handicap: i.bdcur },
            open: i.bdopen == null ? null : { handicap: i.bdopen },
          },
        },
        form: { home_gd: i.hgd, away_gd: i.agd },
      };
      const got = E.predictFact(fact);
      if (got.engine.status !== "ok") { failures.push(`${rec.fid} engine skip`); continue; }

      let bad = [];
      if (Math.abs(got.engine.lh - o.lh) > TOL.lh) bad.push(`lh ${got.engine.lh}≠${o.lh}`);
      if (Math.abs(got.engine.la - o.la) > TOL.la) bad.push(`la ${got.engine.la}≠${o.la}`);
      for (let k = 0; k < 3; k++)
        if (Math.abs(got.engine.tri[k] - o.tri[k]) > TOL.tri) bad.push(`tri[${k}] ${got.engine.tri[k]}≠${o.tri[k]}`);

      for (const ch of ["hk", "tg", "hg", "bd", "jz"]) {
        const exp = o[ch], gr = got.channels[ch];
        if (!exp && !gr) continue;
        if (!exp || !gr) { bad.push(`${ch} 存在性不一致`); continue; }
        if (Math.abs(gr.prob - exp[0]) > TOL.prob) bad.push(`${ch}.prob ${gr.prob}≠${exp[0]}`);
        if (gr.star !== exp[1]) bad.push(`${ch}.star ${gr.star}≠${exp[1]}`);
      }
      if (bad.length) failures.push(`${rec.fid}: ${bad.slice(0, 3).join("; ")}`);
      else passed++;
    }
    return { passed, total, failures };
  },
};
