// publish/run_tests.mjs — 跑 publish/test_*.mjs，汇总 PASS/FAIL。
// 契约：每个 test_*.mjs 默认导出 { name, run() }，run() 返回 { passed, total, failures: [] }。
import { readdirSync } from "node:fs";
import { dirname, join } from "node:path";
import { fileURLToPath, pathToFileURL } from "node:url";

const HERE = dirname(fileURLToPath(import.meta.url));
const files = readdirSync(HERE).filter((f) => /^test_.*\.mjs$/.test(f)).sort();

let passed = 0, total = 0, failedFiles = 0;
const failures = [];

for (const f of files) {
  const mod = await import(pathToFileURL(join(HERE, f)).href);
  const t = mod.default;
  if (!t || typeof t.run !== "function") { console.log(`SKIP ${f} 无 default.run`); continue; }
  try {
    const r = await t.run();
    passed += r.passed; total += r.total;
    if (r.passed !== r.total) failedFiles++;
    console.log(`${r.passed === r.total ? "PASS" : "FAIL"} ${t.name}: ${r.passed}/${r.total}`);
    for (const m of (r.failures || []).slice(0, 6)) { failures.push(`${t.name}: ${m}`); console.log("   - " + m); }
  } catch (e) {
    failedFiles++; total += 1;
    failures.push(`${t.name}: EXCEPTION ${e.message}`);
    console.log(`FAIL ${t.name}: EXCEPTION ${e.message}`);
  }
}

console.log(`\n== ${files.length} 个测试文件 / ${passed}-${total} 通过 (${total - passed} 失败) ==`);
console.log(JSON.stringify({ files: files.length, passed, total, failed: total - passed }));
process.exit(total === passed && failedFiles === 0 ? 0 : 1);
