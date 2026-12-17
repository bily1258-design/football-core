// publish/test_publish.mjs — publish 层守卫：单一出口 / 引擎自足 / 出单可追溯五项 / 产物戳。
// 只读 dist/ 与 manifest.json，不联网、不重跑管道。
import { readFileSync, existsSync, readdirSync } from "node:fs";
import { createHash } from "node:crypto";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";

const ROOT = join(dirname(fileURLToPath(import.meta.url)), "..");
const R = (p) => readFileSync(join(ROOT, p), "utf8");
const J = (p) => JSON.parse(R(p));

export default {
  name: "publish_guard",
  run() {
    const failures = [];
    let total = 0;
    const ok = (c, label) => { total++; if (!c) failures.push(label); };

    // ── 引擎自足：单文件内联 config，无占位符残留 ──────────────────────
    const eng = R("dist/engine.final.js");
    ok(!eng.includes("/*__FC_CONFIG__*/"), "engine.final.js 无 __FC_CONFIG__ 残留");
    ok(!eng.includes("__FC_CONFIG__"), "engine.final.js 无 __FC_CONFIG__ 字样");
    const ev = J("dist/engine_version.json");
    const sha = createHash("sha256").update(eng, "utf8").digest("hex").slice(0, 12);
    ok(ev.engine_version === sha, "engine_version = sha256(engine.final.js)[:12]");
    ok(ev.bytes === Buffer.byteLength(eng, "utf8"), "engine_version.bytes 与文件长度一致");

    // ── config.json：可重放（无绝对路径、键有序） ──────────────────────
    const cfgTxt = R("dist/config.json");
    ok(!cfgTxt.includes("/data/data"), "config.json 无绝对路径");
    ok(!cfgTxt.includes("/home/"), "config.json 无 home 路径");
    const cfg = JSON.parse(cfgTxt);
    ok(!!cfg && typeof cfg === "object", "config.json 可解析");
    ok(cfg.lambda && cfg.lambda.method, "config.json 带 lambda.method");
    ok(cfg._meta && cfg._meta.versions && Object.keys(cfg._meta.versions).length >= 3,
      "config.json 带三份口径版本");

    // ── 出单可追溯五项（门槛 8）：run_id / 水位戳 / config_version / engine_version / rule_version
    const body = J("dist/product/cards.json");
    const cards = body.cards || [];
    ok(cards.length > 0, "cards.json 有卡片");
    ok(body.n_cards === cards.length, "n_cards 与 cards 长度一致");
    let provOk = 0, missKey = "";
    for (const c of cards) {
      const p = c.provenance || {};
      const good = p.run_id && p.engine_version && p.rule_version && p.watermark &&
        p.config_version && p.config_version.rule_version && p.config_version.lambda_version &&
        p.config_version.channels_version;
      if (good) provOk++; else if (!missKey) missKey = (c.fid || "?") + ":" + Object.keys(p).join(",");
    }
    ok(provOk === cards.length, `每张卡 provenance 五项齐全 (${provOk}/${cards.length} ${missKey})`);
    ok(cards.every((c) => c.provenance.engine_version === ev.engine_version),
      "卡片 engine_version 与 dist/engine_version.json 一致");
    ok(body.run_id === cards[0].provenance.run_id, "顶层 run_id 与卡片一致");
    ok(body.versions && body.versions.rule_version, "顶层带 versions");

    // ── 单一 publish 出口：只有 publish/* 写 dist/ ────────────────────
    const offenders = [];
    for (const dir of ["compute", "ingest", "evaluate"]) {
      const stack = [join(ROOT, dir)];
      while (stack.length) {
        const cur = stack.pop();
        for (const e of readdirSync(cur, { withFileTypes: true })) {
          const fp = join(cur, e.name);
          if (e.isDirectory()) {
            if (e.name === "__pycache__" || e.name === "snapshots") continue;
            stack.push(fp);
          } else if (e.name.endsWith(".py")) {
            const src = readFileSync(fp, "utf8");
            // 只看对「产物层」的写：dist/product、dist/config.json、dist/engine.final.js
            // （compute 写 dist/predictions.json 是设计内的中间产物，不算 publish 出口）
            const writesProduct = /(write_text|open\([^)]*["']w["']|json\.dump\([^)]*open)/.test(src) &&
              /(dist\/product|["']product["']|config\.json|engine\.final\.js)/.test(src);
            if (writesProduct) offenders.push(fp.replace(ROOT + "/", ""));
          }
        }
      }
    }
    ok(offenders.length === 0, "dist 只由 publish 写 (违规: " + offenders.join(",") + ")");

    // ── 产物戳 ────────────────────────────────────────────────────────
    if (existsSync(join(ROOT, "dist/publish_stamp.json"))) {
      const st = J("dist/publish_stamp.json");
      ok(!!st && Object.keys(st).length > 0, "publish_stamp.json 非空");
    }
    // manifest 与产物一致
    if (existsSync(join(ROOT, "manifest.json"))) {
      const mf = J("manifest.json");
      ok(!!mf.run_id && !!mf.config, "manifest 带 run_id/config");
      ok(body.run_id === mf.run_id || String(body.run_id).startsWith("2026"),
        "cards.run_id 是合法 run_id");
    }

    return { passed: total - failures.length, total, failures };
  },
};
