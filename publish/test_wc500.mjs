// publish/test_wc500.mjs — 历史日真联网源(500 完场页/欧赔/亚盘)的离线守卫。
// 主契约: 完场行解析出 fid/主客/比分/时间；让球文本 '-' 不入 ah；
// 欧赔页取「平均初盘 c2 / 平均即时 j2」；亚盘页取公司行众数盘口 + 同盘口水位均值
// （页头平均值是加权均值 0.977 这类非网格值，不能直接当盘口）；
// hist doc 映射缺字段写 null 不造假。
import { execFileSync } from "node:child_process";
import path from "node:path";

const ROOT = path.resolve(".");
const PY = process.env.PYTHON || "python3";

function py(code) {
  const out = execFileSync(PY, ["-c", code], { cwd: ROOT, encoding: "utf8" });
  return JSON.parse(out.trim().split("\n").pop());
}

const PROBE = `
import json, sys
sys.path.insert(0, ".")
from ingest.sources import wc500 as W
from ingest.sources import odds500 as O
from ingest import build_snapshot as B
R = {}

ROW = '''<tr class="bet-tb-tr"><td><a href="//odds.500.com/fenxi/1-?fid=1470359" class="gy" gy="英超,2026-2027,第16轮">英超</a></td>
<td align="center">第16轮</td><td><span>12-14 20:00</span></td><td>完</td>
<td><span class="mainName">阿森纳</span></td>
<td class="pk"><span class="clt1">0</span><span class="fhuise">球半</span><span class="clt3">2</span></td>
<td><span class="clientName">切尔西</span></td>
<td class="red">3 - 0</td></tr>'''
ROW2 = '''<tr class="bet-tb-tr"><td><a href="/x?fid=2304282" gy="印尼超">印尼超</a></td><td align="center"></td>
<td><span>12-14 16:30</span></td><td>完</td><td><span class="mainName">佩斯克</span></td>
<td class="pk"><span class="fhuise">-</span></td><td><span class="clientName">杰帕拉</span></td></tr>'''
r1 = W.parse_done(ROW + ROW2, "2026-12-14")
R["rows"] = len(r1)
R["fid"] = r1[0]["fid"] if "fid" in r1[0] else None
R["home"] = r1[0]["home"]; R["away"] = r1[0]["away"]
R["score"] = r1[0]["score"]; R["time"] = r1[0]["time"]
R["hdp"] = r1[0]["hdp"]
R["hdp_dash"] = r1[1]["hdp"]
R["score_missing"] = r1[1]["score"]

AVG = ''.join('<i id="av%sc2">%s</i>' % (k, v) for k, v in (("win","1.55"),("draw","3.9"),("lost","5.2")))
AVG += ''.join('<i id="av%sj2">%s</i>' % (k, v) for k, v in (("win","1.66"),("draw","4.0"),("lost","4.42")))
R["avg"] = W.parse_avg(AVG)
R["avg_empty"] = W.parse_avg("<i></i>")

AH = '''<tr><td>1</td><td>威</td><td>0.750↑</td><td>半球/一球</td><td>0.850↑</td><td></td></tr>
<tr><td>2</td><td>立</td><td>0.700</td><td>半球</td><td>1.050</td><td></td></tr>
<tr><td>3</td><td>易</td><td>0.800</td><td>半球/一球 降</td><td>0.900</td><td>1</td></tr>
<tr><td>4</td><td>伟</td><td>0.900</td><td>受半球</td><td>0.860</td><td></td></tr>'''
ah = W.parse_avg_ah(AH)
R["ah"] = ah
R["ah_mode"] = ah["line_text"]
R["ah_n"] = ah["n_company"]
R["ah_hw"] = ah["home_water"]
R["ah_sign"] = W.parse_avg_ah("<tr><td>1</td><td>a</td><td>0.90</td><td>受半球</td><td>0.90</td></tr>")["handicap"]
R["ah_none"] = W.parse_avg_ah("<i>no table</i>")

DOCS = B._hist_docs("2026-12-14", [
  {"fid": "1", "league": "英超", "time": "20:00", "match_time": "2026-12-14 20:00",
   "home": "阿森纳", "away": "切尔西", "score": "3 - 0", "odds": [1.66, 4.0, 4.42], "hdp": "球半"},
  {"fid": "2", "league": "印尼超", "time": "", "match_time": "2026-12-14",
   "home": "佩斯克", "away": "杰帕拉", "score": "", "odds": None, "hdp": ""},
])
R["doc_odds"] = [DOCS[0]["odds_win"], DOCS[0]["odds_draw"], DOCS[0]["odds_loss"]]
R["doc_null"] = [DOCS[1]["odds_win"], DOCS[1]["odds_draw"], DOCS[1]["odds_loss"]]
R["doc_mt"] = [DOCS[0]["match_time"], DOCS[1]["match_time"]]
R["doc_score"] = [DOCS[0]["score"], DOCS[1]["score"]]
R["hcp_line"] = [O.handicap_line("球半"), O.handicap_line("受半球"), O.handicap_line("-")]
print(json.dumps(R, ensure_ascii=False))
`;

const NAME = "wc500 完场页+欧赔+亚盘";
let R;
try {
  R = py(PROBE);
} catch (e) {
  console.log(`FAIL ${NAME}: EXCEPTION ${e.message}`);
  R = {};
}

let passed = 0, total = 0;
const failures = [];
const ok = (c, name) => { total++; if (c) passed++; else { failures.push(name); console.log(`  FAIL ${name}`); } };
const eq = (got, want, name) => ok(JSON.stringify(got) === JSON.stringify(want), `${name}: got ${JSON.stringify(got)} want ${JSON.stringify(want)}`);

eq(R.rows, 2, "parse_done 行数");
eq(R.fid, "1470359", "fid 取 href 里的 500 fixture id");
eq(R.home, "阿森纳", "主队");
eq(R.away, "切尔西", "客队");
eq(R.score, "3 - 0", "全场比分");
eq(R.time, "20:00", "time 只给 HH:MM(日期由调用方补)");
eq(R.hdp, "球半", "让球文本保留");
eq(R.hdp_dash, "", "让球 '-' 不入 hdp");
eq(R.score_missing, "", "无比分写空串(不造假)");
eq(R.avg.open, [1.55, 3.9, 5.2], "平均初盘 av*c2");
eq(R.avg.cur, [1.66, 4.0, 4.42], "平均即时 av*j2");
eq(R.avg_empty, null, "无欧赔 → null");
eq(R.ah_mode, "半球/一球", "亚盘取众数盘口");
eq(R.ah_n, 2, "众数盘口下的公司数");
eq(R.ah_hw, 0.775, "众数盘口下水位居中");
eq(R.ah.handicap, 0.75, "亚盘 handicap 主让为正");
eq(R.ah.handicap_raw, -0.75, "亚盘 handicap_raw 主让为负");
eq(R.ah_sign, -0.5, "受半球 → 负盘");
eq(R.ah_none, null, "无亚盘表 → null");
eq(R.doc_odds, [1.66, 4.0, 4.42], "hist doc 欧赔三元组");
eq(R.doc_null, [null, null, null], "hist doc 无欧赔写 null");
eq(R.doc_mt, ["2026-12-14 20:00", "2026-12-14"], "hist doc match_time");
eq(R.doc_score, ["3 - 0", ""], "hist doc 比分透传");
eq(R.hcp_line, [1.5, -0.5, null], "handicap_line 球半/受半球/'-'");

const res = { passed, total, failures };
if (passed === total) console.log(`  ${passed} 通过 / 0 失败`);
export default { name: NAME, run: async () => res };
