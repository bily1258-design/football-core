// publish/test_evaluate.mjs — evaluate 旁路守卫：只读 / append-only / auto_apply=false / 不进生产阈值。
// 只读产物与源码，不跑网络。
import { readFileSync, existsSync, readdirSync } from "node:fs";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";

const ROOT = join(dirname(fileURLToPath(import.meta.url)), "..");
const R = (p) => readFileSync(join(ROOT, p), "utf8");
const J = (p) => JSON.parse(R(p));

function walk(dir, out = []) {
  for (const e of readdirSync(dir, { withFileTypes: true })) {
    const fp = join(dir, e.name);
    if (e.isDirectory()) { if (e.name !== "__pycache__") walk(fp, out); }
    else if (e.name.endsWith(".py")) out.push(fp);
  }
  return out;
}

export default {
  name: "evaluate_guard",
  run() {
    const failures = [];
    let total = 0;
    const ok = (c, label) => { total++; if (!c) failures.push(label); };

    const mods = walk(join(ROOT, "evaluate"));
    ok(mods.length >= 4, "evaluate 模块存在 (" + mods.length + ")");

    // ① 只读：任何 evaluate 模块都不得写 facts 快照 / football.db / config
    const forbidden = [];
    for (const m of mods) {
      const src = readFileSync(m, "utf8");
      const name = m.replace(ROOT + "/", "");
      // 写 config：open(...config...w) 或 Path(...config...).write_text
      if (/(open\([^\n]*config[^\n]*["']w["']|config[^\n]*\)\.write_text)/.test(src))
        forbidden.push(name + ":config-write");
      // 写库：evaluate 只允许 SELECT（不得 commit / 不得 DML）
      if (/\.commit\(|executemany|INSERT INTO|UPDATE facts|DELETE FROM/.test(src))
        forbidden.push(name + ":db-write");
      // 写事实快照：不得调 writer 的写端（读 list_snapshots 合法）
      if (/writer\.(write|save|append)|write_snapshot|save_snapshot/.test(src))
        forbidden.push(name + ":snapshot-write");
      // 外发：旁路不得把结论推出去
      if (/(requests\.post|urllib\.request\.urlopen\([^\n]*(push|upload|webhook))/.test(src))
        forbidden.push(name + ":outbound");
    }
    ok(forbidden.length === 0, "evaluate 只读（违规: " + forbidden.join(",") + "）");

    // ② 影子报告不自动改生产
    const rep = J("evaluate/shadow/report.json");
    ok(rep.auto_apply === false, "shadow/report.json auto_apply=false");
    ok(typeof rep.note === "string" && rep.note.length > 0, "shadow 报告写明只读口径");
    ok(rep.variant && rep.prod && rep.shadow, "shadow 报告分 prod/shadow 两栏");
    ok(!!(rep.verdict && typeof rep.verdict === "object"), "shadow 报告带 verdict 数字");
    const cmp = J("evaluate/shadow/lambda_compare.json");
    ok(cmp.auto_apply === false, "lambda_compare.json auto_apply=false");
    ok(!!cmp.newton && !!cmp.legacy && !!cmp.delta_newton_minus_legacy, "lambda 双跑三块齐全");

    // ③ CLV：append-only 快照 + 不足两份时报 insufficient_history
    const snapDir = join(ROOT, "evaluate/clv_snapshot/snapshots");
    ok(existsSync(snapDir), "clv 快照目录存在");
    const snaps = readdirSync(snapDir).filter((f) => f.endsWith(".json"));
    ok(snaps.length >= 1, "有 CLV 快照 (" + snaps.length + ")");
    ok(snaps.every((f) => /^\d{8}T\d{6}Z\.json$/.test(f)), "快照文件名即时间戳（append-only 不可覆写）");
    const cc = J("evaluate/clv_close/clv_close.json");
    ok(cc.rule && /只读/.test(cc.rule), "clv_close 写明只读口径");
    ok(["ok", "insufficient_history"].includes(cc.status), "clv_close 状态合法 (" + cc.status + ")");
    if (cc.status === "ok") {
      ok(typeof cc.mean_clv === "number" && typeof cc.share_positive === "number", "clv_close 给均值与正值占比");
    } else {
      ok(cc.status === "insufficient_history", "样本不足报 insufficient_history");
    }
    ok(Array.isArray(cc.snapshots) && cc.snapshots.length === cc.n_snapshots, "snapshots 与 n_snapshots 一致");

    // ④ 台账只读汇总，带版本与窗口
    const led = J("evaluate/ledger/ledger.json");
    ok(!!led.rule && !!led.window && !!led.versions, "ledger 带口径/窗口/版本");
    ok(!!led.watermark && !!led.watermark.total_matches, "ledger 带水位戳（manifest 兜底）");
    ok(!!led.run_id, "ledger 带 run_id");

    // ⑤ 影子只读源码不得 import 生产写端
    const srcAll = mods.map((m) => readFileSync(m, "utf8")).join("\n");
    ok(!/from\s+publish|import\s+publish/.test(srcAll), "evaluate 不 import publish（旁路隔离）");
    ok(!/run_pipeline/.test(srcAll), "evaluate 不触发主管道");

    return { passed: total - failures.length, total, failures };
  },
};
