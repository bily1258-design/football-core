// publish/test_display_guard.mjs — 显示层两处口径守卫（用户实拍发现）：
// ① 同一 fid 在多个日档快照里各有一份 → 逐日表跨日重复展示；
//    run_pipeline._dedup_facts 必须去重（已有比分 > 日期更晚 > 靠后），且输出顺序稳定；
// ② 已完场有比分但 ★0 观望（深盘/低置信按口径不判）→ 卡片不能只留空白，
//    必须出「观望 · 不计判定」章（isObs / badgeHTML('obs') / 抽屉命中核对文案）。
import { execFileSync } from "node:child_process";
import { readFileSync } from "node:fs";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";

const ROOT = join(dirname(fileURLToPath(import.meta.url)), "..");
const P = (...a) => join(ROOT, ...a);

const PY = `
import sys
sys.path.insert(0, ${JSON.stringify(ROOT)})
from run_pipeline import _dedup_facts

old = {"fid": "1", "date": "2026-12-20", "score": "", "match_time": "2026-12-20 23:00"}
new = {"fid": "1", "date": "2026-12-21", "score": "4-0", "match_time": "2026-12-21 00:03"}
other = {"fid": "2", "date": "2026-12-21", "score": "", "match_time": "2026-12-21 17:00"}
out = _dedup_facts([old, other, new])
print("len", len(out))
print("kept_scored", out[0].get("score") == "4-0" and out[0].get("date") == "2026-12-21")
print("order_stable", [f["fid"] for f in out] == ["1", "2"])
# 都没比分时取更新的日档（开球时间被后续快照修正）
a = {"fid": "9", "date": "2026-12-20", "score": ""}
b = {"fid": "9", "date": "2026-12-21", "score": ""}
o2 = _dedup_facts([b, a])
print("prefer_later", len(o2) == 1 and o2[0]["date"] == "2026-12-21")
# 无 fid 的行不参与去重（不静默丢行）
print("keep_nofid", len(_dedup_facts([{"date": "2026-12-21"}, {"date": "2026-12-21"}])) == 2)
`;
const JS_OUT = execFileSync("python3", ["-c", PY], { cwd: ROOT, encoding: "utf8" });

export default {
  name: "display_guard",
  run() {
    const failures = [];
    let total = 0;
    const ok = (c, label) => { total++; if (!c) failures.push(label); };

    // ① 快照跨日去重
    ok(/len 2\b/.test(JS_OUT), "_dedup_facts 同 fid 只留一条（1958→不重复）");
    ok(/kept_scored True/.test(JS_OUT), "_dedup_facts 优先保留已有比分的日档记录");
    ok(/order_stable True/.test(JS_OUT), "_dedup_facts 保留首见位置（输出顺序稳定）");
    ok(/prefer_later True/.test(JS_OUT), "_dedup_facts 都没比分时取更新日档（修正开球时间）");
    ok(/keep_nofid True/.test(JS_OUT), "_dedup_facts 无 fid 的行照留（不静默丢行）");

    // ② ★0 观望的显示
    const js = readFileSync(P("publish", "assets", "v2.js"), "utf8");
    ok(/function isObs\(r, b\)/.test(js), "v2.js 有 isObs（已完场 + hit=null + ★<1）");
    ok(/isObs\(r, b\) \? 'obs' : badgeOf\(b\)/.test(js), "卡片 badge 走 isObs → 'obs'");
    ok(/if \(b === 'obs'\) return '<span class="badge wait"[^>]*>观望<\/span>'/.test(js),
      "badgeHTML('obs') 出「观望」章（不再是空白）");
    ok(/★0 观望 · 不计判定（不计入战绩）/.test(js), "抽屉命中核对写明 ★0 观望不计判定");
    ok(/function badgeOf\(b\) \{\s*\n\s*if \(!b \|\| b\.hit == null\) return 'wait';/.test(js),
      "badgeOf 口径未改（hit=null 仍不伪造命中/未中）");

    return { passed: total - failures.length, total, failures };
  },
};
