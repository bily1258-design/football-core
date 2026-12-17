// publish/test_hkjc.mjs — HKJC 源离线守卫：公司行解析 / 时间换算 / 补缺冲突。
// 不联网：用合成响应验纯函数。
import { execFileSync } from "node:child_process";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";

const ROOT = join(dirname(fileURLToPath(import.meta.url)), "..");

function py(code) {
  const out = execFileSync("python3", ["-c", code], { cwd: ROOT, encoding: "utf8" });
  return JSON.parse(out.trim().split("\n").pop());
}

// titan007 1x2d 的公司行格式: cid|...|name|open_w|open_d|open_l|...|curr_w|curr_d|curr_l
const ROW_HK = "432|1|HK Jockey Club|2.64|2.66|2.64|0|0|0|0|2.68|2.58|2.68|0";
const ROW_PIN = "177|1|Pinnacle|2.91|2.69|2.92|0|0|0|0|2.77|2.70|3.06|0";
const TXT =
  'var matchname_cn="测试联赛";\r\n' +
  'var MatchTime="2026,12-1,16,16,00,00";\r\n' +
  'var game=Array("' + ROW_HK + '","' + ROW_PIN + '");\r\n';

export default {
  name: "hkjc_source",
  run() {
    const failures = [];
    let total = 0;
    const ok = (cond, label) => { total++; if (!cond) failures.push(label); };

    const r = py(`
import json
from ingest.sources import hkjc as H
txt = ${JSON.stringify(TXT)}
comp = H.parse_companies(txt)
mt = H._match_time(txt)
bad = H.parse_companies('var game=Array("junk","432|1|X|1|2|3");')
facts = [
  {"fid": "1", "markets": {}},
  {"fid": "2", "markets": {"hk": {"odds": [9.0, 9.0, 9.0]}}},
  {"fid": "3", "markets": {}},
]
rows = [{"fid": "1", "hk": comp["432"]}, {"fid": "2", "hk": comp["432"]}]
st = H.attach_hkjc(facts, rows)
print(json.dumps({"comp": comp, "mt": mt, "bad": bad, "st": st, "m1": facts[0]["markets"], "m2": facts[1]["markets"], "m3": facts[2]["markets"]}))
`);

    // 解析
    ok(r.comp["432"] && r.comp["432"].name === "HK Jockey Club", "解析 HKJC 公司名");
    ok(JSON.stringify(r.comp["432"].odds) === JSON.stringify([2.68, 2.58, 2.68]), "解析 HKJC 当前赔率");
    ok(JSON.stringify(r.comp["432"].open) === JSON.stringify([2.64, 2.66, 2.64]), "解析 HKJC 开盘赔率");
    ok(r.comp["177"] && r.comp["177"].name === "Pinnacle", "同一次请求顺带解析平博");
    ok(Object.keys(r.comp).length === 2, "只收 cid 行");
    // 容错
    ok(Object.keys(r.bad).length === 0, "字段不足的行丢弃");
    // 时间换算: 2026-12-16 16:00 UTC -> 2026-12-17 00:00 +08
    ok(r.mt === "2026-12-17 00:00", "MatchTime UTC→+08 换算 (得到 " + r.mt + ")");
    // 补缺 / 不覆写 / 冲突计数
    ok(JSON.stringify(r.m1.hk.odds) === JSON.stringify([2.68, 2.58, 2.68]), "缺 hk 的场次补上");
    ok(r.m1.hk.open && r.m1.hk.open.length === 3, "带开盘价 open");
    ok(r.m1.hk.src === "titan007_hkjc", "打源标记");
    ok(JSON.stringify(r.m2.hk.odds) === JSON.stringify([9.0, 9.0, 9.0]), "已有 hk 不覆写");
    ok(!r.m3.hk, "未匹配场次不动");
    ok(r.st.filled === 1 && r.st.conflict === 1 && r.st.matched === 2, "统计 filled/conflict/matched");

    return { passed: total - failures.length, total, failures };
  },
};
