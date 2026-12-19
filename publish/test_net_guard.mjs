// publish/test_net_guard.mjs — net 源「只写今天及以后」守卫（不联网，纯函数）。
// 背景：net 的历史日走 500 完场页（500 fid 空间），存量快照是 titan fid 空间；
// 让历史日进 kept/覆写历史快照 = 同场双 fid 入库（跨日双计、命中率虚高）。
import { execFileSync } from "node:child_process";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";

const HERE = dirname(fileURLToPath(import.meta.url));
const ROOT = join(HERE, "..");

const PY = `
import json, sys
sys.path.insert(0, ${JSON.stringify(ROOT)})
from ingest.build_snapshot import net_keep_dates as K
rows = [
    {"fid": "1", "date": "2026-12-18"},
    {"fid": "2", "date": "2026-12-19"},
    {"fid": "3", "date": "2026-12-20"},
    {"fid": "4", "date": ""},
    {"fid": "5"},
    {"fid": "6", "date": "2026-12-21"},
]
print(json.dumps({"kept": [r["fid"] for r in K(rows, "2026-12-19")],
                  "empty": K([], "2026-12-19")}))
`;

export default {
  name: "net_guard",
  run() {
    const out = JSON.parse(execFileSync("python3", ["-c", PY], { encoding: "utf8" }));
    const failures = [];
    let total = 0, passed = 0;
    const ok = (cond, msg) => { total++; cond ? passed++ : failures.push(msg); };

    ok(JSON.stringify(out.kept) === JSON.stringify(["2", "3", "6"]),
       `历史日(date<today)必须被剔, 空/缺 date 必须被剔 → 得 ${JSON.stringify(out.kept)}`);
    ok(out.kept.includes("2") && out.kept.includes("3"), "今天/明天必须保留");
    ok(out.empty.length === 0, "空输入返回空");
    return { passed, total, failures };
  },
};
