// publish/test_sources.mjs — 源层（odds500 亚盘）离线守卫：盘口文本映射 / 符号 / 对齐补缺。
// 不联网：只测纯函数与合成样本，网络行为在 CLI 实跑里验。
import { execFileSync } from "node:child_process";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";

const HERE = dirname(fileURLToPath(import.meta.url));
const ROOT = join(HERE, "..");

const PY = `
import json, sys
sys.path.insert(0, ${JSON.stringify(ROOT)})
from ingest.sources.odds500 import handicap_line as H, parse_asian as P, attach_ah as A

print(json.dumps({
  "lines": {t: H(t) for t in ["平手","平手/半球","半球","半球/一球","一球","一球/球半","球半",
      "球半/两球","两球","两球/两球半","两球半","两球半/三球","三球","受平手","受平手/半球",
      "受半球","受一球","受两球半","平/半","半/一","一/球半","乱写",""]},
  "asian": P("0.980,一球,0.800"),
  "asian_bad": [P(""), P("0.9,一球"), P("x,一球,0.8")],
  "align": (lambda: (lambda facts, rows: A(facts, rows))(
      [{"fid":"1","date":"2026-12-13","ids":{"jingcai_no":"周日001"},"markets":{}},
       {"fid":"2","date":"2026-12-13","ids":{"jingcai_no":"周日002"},
        "markets":{"ah":{"handicap":0.5,"home_water":0.9,"away_water":0.9}}},
       {"fid":"3","date":"2026-12-13","ids":{"jingcai_no":"周日003"},"markets":{}},
       {"fid":"4","date":"2026-12-13","ids":{},"markets":{}}],
      [{"fid":"","code":"周日001","date":"2026-12-13",
        "asian":{"am":{"handicap":0.75,"handicap_text":"半球/一球","home_water":0.9,"away_water":0.9},
                 "hg":{"handicap":1.0,"handicap_text":"一球","home_water":0.8,"away_water":1.0}}},
       {"fid":"","code":"周日002","date":"2026-12-13",
        "asian":{"am":{"handicap":0.25,"handicap_text":"平手/半球","home_water":1.0,"away_water":0.8}}}]))(),
  "fill": (lambda: (lambda facts: (A(facts, [{"fid":"","code":"周日001","date":"2026-12-13",
        "asian":{"am":{"handicap":0.75,"handicap_text":"半球/一球","home_water":0.9,"away_water":0.9},
                 "hg":{"handicap":1.0,"handicap_text":"一球","home_water":0.8,"away_water":1.0}}}]), facts[0]["markets"]))(
      [{"fid":"1","date":"2026-12-13","ids":{"jingcai_no":"周日001"},"markets":{}}]))(),
}, ensure_ascii=False))
`;

export default {
  name: "sources_guard(odds500 盘口映射/符号/对齐)",
  async run() {
    const out = execFileSync("python3", ["-c", PY], { cwd: ROOT, encoding: "utf8" });
    const r = JSON.parse(out.trim().split("\n").pop());
    const cases = [];
    const chk = (n, ok, d = "") => cases.push({ n, ok, d });

    const want = {
      "平手": 0.0, "平手/半球": 0.25, "半球": 0.5, "半球/一球": 0.75, "一球": 1.0,
      "一球/球半": 1.25, "球半": 1.5, "球半/两球": 1.75, "两球": 2.0, "两球/两球半": 2.25,
      "两球半": 2.5, "两球半/三球": 2.75, "三球": 3.0,
      "受平手": -0.0, "受平手/半球": -0.25, "受半球": -0.5, "受一球": -1.0, "受两球半": -2.5,
      "平/半": 0.25, "半/一": 0.75, "一/球半": 1.25,
    };
    for (const [t, v] of Object.entries(want)) {
      const got = r.lines[t];
      chk(`盘口「${t}」= ${v}`, got !== null && Math.abs(got - v) < 1e-9, String(got));
    }
    chk("未知盘口 -> null", r.lines["乱写"] === null, String(r.lines["乱写"]));
    chk("空盘口 -> null", r.lines[""] === null, String(r.lines[""]));
    chk("主让为正：一球 = +1.0", r.lines["一球"] === 1.0, String(r.lines["一球"]));
    chk("受让为负：受半球 = -0.5", r.lines["受半球"] === -0.5, String(r.lines["受半球"]));

    chk("parse_asian 解析三列", !!r.asian && r.asian.handicap === 1.0
      && r.asian.home_water === 0.98 && r.asian.away_water === 0.8, JSON.stringify(r.asian));
    chk("parse_asian 容错：坏输入 -> null/None",
      r.asian_bad.every((x) => x === null), JSON.stringify(r.asian_bad));

    // 对齐：3 场能对上（001 补缺、002 冲突不覆写、003 未匹配；004 无编号跳过）
    const a = r.align;
    chk("对齐命中 2 场（by_code）", a.matched === 2 && a.by_code === 2, JSON.stringify(a));
    chk("补缺 1 场", a.filled === 1, JSON.stringify(a));
    chk("冲突 1 场（不覆写）", a.conflict === 1, JSON.stringify(a));
    chk("未匹配 2 场", a.missed === 2, JSON.stringify(a));

    // 落库口径：优先澳门盘(am)，不取皇冠(hg)；且 src 打标
    const m = (Array.isArray(r.fill) ? r.fill[r.fill.length - 1] : r.fill).ah;
    chk("补缺取 am 盘（0.75 不是 hg 1.0）", m.handicap === 0.75, JSON.stringify(m));
    chk("src = odds500_am", m.src === "odds500_am", String(m.src));
    chk("handicap_raw 留档", m.handicap_raw === 0.75, JSON.stringify(m));

    const passed = cases.filter((c) => c.ok).length;
    return { passed, total: cases.length, failures: cases.filter((c) => !c.ok).map((c) => `${c.n} :: ${c.d}`) };
  },
};
