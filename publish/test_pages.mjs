// publish/test_pages.mjs — Pages 静态出口 dist/pages/ 的守卫：
// ① 前端资源与 publish/assets/ 逐字节一致（前端只留一份，不在新仓改写）；
// ② data/v2.json 与 dist/product/v2.json 逐字节相同（出口不加工数据）；
// ③ 指纹 v2_stamp.json = sha256(v2.json)[:12]、首屏包 partial=true 且是全量子集；
// ④ 无本机绝对路径（Pages 产物要能原样推到远端）；
// ⑤ 同输入重跑逐字节一致（gen_pages 写临时目录比对）。
import { execFileSync } from "node:child_process";
import { createHash } from "node:crypto";
import { mkdtempSync, readFileSync, existsSync, statSync, rmSync } from "node:fs";
import { tmpdir } from "node:os";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";

const ROOT = join(dirname(fileURLToPath(import.meta.url)), "..");
const P = (...a) => join(ROOT, ...a);
const sha = (b) => createHash("sha256").update(b).digest("hex");
const FRONT = ["index.html", "v2.html", "v2.js", "v2.css"];

export default {
  name: "pages_export",
  run() {
    const failures = [];
    let total = 0;
    const ok = (c, label) => { total++; if (!c) failures.push(label); };
    const pages = P("dist", "pages");
    const v2prod = P("dist", "product", "v2.json");

    if (!existsSync(join(pages, "data", "v2.json"))) {
      return { passed: 0, total: 1, failures: ["dist/pages 未生成（先跑 publish/gen_pages.py）"] };
    }

    // ① 前端资源 = publish/assets 只读副本
    for (const f of FRONT) {
      const a = P("publish", "assets", f);
      const b = join(pages, f);
      ok(existsSync(b), `dist/pages/${f} 存在`);
      ok(existsSync(a) && existsSync(b) &&
        sha(readFileSync(a)) === sha(readFileSync(b)),
        `${f} 与 publish/assets 逐字节一致`);
    }

    // ② 出口不加工数据
    const v2b = readFileSync(join(pages, "data", "v2.json"));
    ok(existsSync(v2prod) && sha(v2b) === sha(readFileSync(v2prod)),
      "data/v2.json 与 dist/product/v2.json 逐字节相同");
    const doc = JSON.parse(v2b.toString("utf8"));
    ok((doc.meta || {}).count === (doc.matches || []).length,
      "meta.count 与 matches 长度一致");
    ok((doc.matches || []).length > 0, "matches 非空");

    // ③ 指纹 + 首屏包
    const stamp = JSON.parse(readFileSync(join(pages, "data", "v2_stamp.json"), "utf8"));
    ok(stamp.v === sha(v2b).slice(0, 12), "stamp = sha256(v2.json)[:12]");
    ok(typeof stamp.v === "string" && stamp.v.length === 12, "stamp 12 位");
    const boot = JSON.parse(readFileSync(join(pages, "data", "v2_boot.json"), "utf8"));
    ok(boot.partial === true, "v2_boot.json partial=true");
    const ids = new Set((doc.matches || []).map((m) => m.id));
    ok((boot.matches || []).every((m) => ids.has(m.id)), "首屏包场次是全量真子集");
    ok((boot.matches || []).length <= (doc.matches || []).length, "首屏包不大于全量");
    ok(boot.meta && boot.meta.count === doc.meta.count, "首屏包沿用同一 meta.count");

    // ④ 无本机绝对路径
    for (const f of FRONT.concat(["data/v2.json", "data/v2_boot.json", "data/v2_stamp.json"])) {
      const t = readFileSync(join(pages, f), "utf8");
      ok(!t.includes("/data/data/com.termux") && !t.includes("/home/"),
        `${f} 无本机绝对路径`);
    }

    // ⑤ 幂等：重跑到临时目录，逐字节比对 3 个 data 文件 + 4 个前端文件
    const tmp = mkdtempSync(join(tmpdir(), "fcpages_t_"));
    try {
      execFileSync("python3", [P("publish", "gen_pages.py"), "--out", tmp], { cwd: ROOT });
      for (const f of FRONT.concat(["data/v2.json", "data/v2_boot.json", "data/v2_stamp.json"])) {
        ok(sha(readFileSync(join(tmp, f))) === sha(readFileSync(join(pages, f))),
          `重跑逐字节一致: ${f}`);
      }
      ok(statSync(join(pages, "data", "v2.json")).size === Buffer.byteLength(v2b),
        "data/v2.json 字节数稳定");
    } finally {
      rmSync(tmp, { recursive: true, force: true });
    }

    return { passed: total - failures.length, total, failures };
  },
};
