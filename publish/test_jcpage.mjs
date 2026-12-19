// publish/test_jcpage.mjs — 竞彩销售页(titan cp)全量编号源的离线守卫。
// 主契约: 行按 <tr id="row_<matchid>" name="周X"> 解析；fid 取 HomeTeam_/GuestTeam_ 的
// titan sid（与 facts.fid 同一 id 空间，可直接对齐，不做模糊匹配）；jingcai_no = 周X+三位序号；
// 开赛时间从 title="开赛时间：…" 取，date/time 由它派生（= 事实层「比赛日」口径）；
// 让球取 polygoal；页内 spfItem 的 主胜/平局/客胜 直接当欧赔，缺则写 null（不造假）。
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
from ingest.sources import jcpage as J
R = {}

FULL = '''<tr id="row_5618002" name="周五" class="ni" 
\t\t  onmouseover="x;" onMouseOut="y;"
\t\t  cansale="true" gamename="法国杯" polygoal="-1" matchid="5618002">
\t\t<td onClick="hideRow('row_5618002');">002</td>
\t\t<td style="color: #FFFFFF;"><a href='//info.titan007.com/cn/CupMatch/54.html'>法国杯</a></td>
\t\t<td title="开赛时间：2026-12-19 01:00" style="display:none;">01:00</td>
\t\t<td title="截止时间：2026-12-18 22:00">22:00</td>
\t\t<td align="right"><a class="teamN" href="//bf.titan007.com/panlu/3119723.htm" id="HomeTeam_3119723">尼斯</a></td>
\t\t<td><span class="score scoreRed">-</span></td>
\t\t<td align="left"><a class="teamN" href="//bf.titan007.com/panlu/3119723.htm" id="GuestTeam_3119723">图卢兹</a></td>
\t\t<td colspan="5"><table class='spfItem'><tr id="spfTr_5618002"><td><b>&nbsp;</b></td>
<td id="cell_5618002_52" title="主胜" bgcolor='#FFE8D5' onClick="x"><span id="sp_5618002_52">2.07</span></td>
<td id="cell_5618002_53" title="平局" bgcolor='#FFE8D5' onClick="x"><span id="sp_5618002_53">3.06</span></td>
<td id="cell_5618002_54" title="客胜" bgcolor='#FFE8D5' onClick="x"><span id="sp_5618002_54">3.03</span></td>
</tr></table></td></tr>'''

NOSPF = '''<tr id="row_5620001" name="周六" class="ni" 
\t\t  cansale="false" gamename="英超" polygoal="+1" matchid="5620001">
\t\t<td>001</td><td>英超</td>
\t\t<td title="开赛时间：2026-12-19 23:00" style="display:none;">23:00</td>
\t\t<td title="截止时间：2026-12-19 22:45">22:45</td>
\t\t<td align="right"><a class="teamN" href="x" id="HomeTeam_3099001">阿森纳</a></td>
\t\t<td><span class="score">-</span></td>
\t\t<td align="left"><a class="teamN" href="x" id="GuestTeam_3099001">切尔西</a></td>
\t\t<td colspan="5"><table class='spfItem'><tr id="spfTr_5620001"><td></td></tr></table></td></tr>'''

NOKICK = '''<tr id="row_5630001" name="周日" gamename="未知" matchid="5630001">
\t\t<td>001</td><td>未知</td>
\t\t<td align="right"><a id="HomeTeam_3100001">主A</a></td>
\t\t<td align="left"><a id="GuestTeam_3100001">客B</a></td></tr>'''

rows = J.parse_page(FULL + NOSPF + NOKICK)
R["n"] = len(rows)
R["sorted_first"] = rows[0]["date"]
a = {r["fid"]: r for r in rows}

R["fid"] = sorted(a)
R["no"] = a["3119723"]["jingcai_no"]
R["day"] = a["3119723"]["day"]
R["seq"] = a["3119723"]["seq"]
R["date"] = a["3119723"]["date"]
R["time"] = a["3119723"]["time"]
R["kickoff"] = a["3119723"]["kickoff"]
R["hd"] = a["3119723"]["handicap"]
R["odds"] = [a["3119723"]["odds_win"], a["3119723"]["odds_draw"], a["3119723"]["odds_loss"]]
R["cansale"] = a["3119723"]["cansale"]
R["home"] = a["3119723"]["home"]; R["away"] = a["3119723"]["away"]

R["nospf_odds"] = [a["3099001"]["odds_win"], a["3099001"]["odds_draw"], a["3099001"]["odds_loss"]]
R["nospf_no"] = a["3099001"]["jingcai_no"]
R["nospf_hd"] = a["3099001"]["handicap"]
R["nokick_date"] = a["3100001"]["date"]
R["nokick_no"] = a["3100001"]["jingcai_no"]

# 无 date 的行不进 as_rows（不让空日期污染事实层）
ar = J.as_rows(rows)
R["as_rows_n"] = len(ar)
R["as_rows_keys"] = sorted(ar[0].keys())
R["as_rows_nodaterows"] = sum(1 for r in ar if not r.get("date"))
# match_time 必须带日期（只有 HH:MM 会让 match_time[:10] 定比赛日的口径全落空）
R["as_rows_mt"] = ar[0].get("match_time")
R["as_rows_mt_day_ok"] = all((r.get("match_time") or "")[:10] == r.get("date") for r in ar)
print(json.dumps(R, ensure_ascii=False))
`;

const NAME = "jcpage 竞彩销售页全量编号";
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

eq(R.n, 3, "解析行数（3 个 tr 全中）");
eq(R.fid, ["3099001", "3100001", "3119723"], "fid 取 HomeTeam_/GuestTeam_ 的 titan sid");
eq(R.no, "周五002", "jingcai_no = 周X + 三位序号");
eq(R.day, "周五", "day 取 name 属性");
eq(R.seq, "002", "seq 三位序号");
eq(R.date, "2026-12-19", "date 由开赛时间派生（销售日 12-18 → 比赛日 12-19）");
eq(R.time, "01:00", "time 取开赛 HH:MM");
eq(R.kickoff, "2026-12-19 01:00", "kickoff 原样保留");
eq(R.hd, "-1", "让球取 polygoal");
eq(R.odds, [2.07, 3.06, 3.03], "页内 spfItem 主胜/平局/客胜 → 欧赔");
eq(R.cansale, true, "cansale=true");
eq(R.home, "尼斯", "主队");
eq(R.away, "图卢兹", "客队");
eq(R.nospf_odds, [null, null, null], "页内无 SPF → null（不造假）");
eq(R.nospf_no, "周六001", "缺 SPF 仍能拿到编号");
eq(R.nospf_hd, "+1", "polygoal 正负原样");
eq(R.nokick_date, "", "缺开赛时间 → date 空串");
eq(R.nokick_no, "周日001", "缺开赛时间仍有编号");
eq(R.as_rows_n, 2, "as_rows 丢掉无 date 的行");
eq(R.as_rows_nodaterows, 0, "as_rows 输出无空 date");
eq(R.as_rows_keys, ["away_team", "date", "fid", "handicap", "home_team", "jingcai_no", "league", "match_time", "odds_draw", "odds_loss", "odds_win"], "as_rows 字段集与 zqdc 同构");
eq(R.as_rows_mt, "2026-12-19 01:00", "match_time 带日期（不只 HH:MM）");
eq(R.as_rows_mt_day_ok, true, "每行 match_time[:10] 都等于 date");

const res = { passed, total, failures };
if (passed === total) console.log(`  ${passed} 通过 / 0 失败`);
export default { name: NAME, run: async () => res };
