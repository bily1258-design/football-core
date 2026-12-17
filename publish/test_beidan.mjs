// publish/test_beidan.mjs — 北单(500 bjdc) 源离线守卫：行解析 / 让球符号 / 期号对齐 / 补缺冲突。
// 不联网：合成 <tr> 与行数据，验纯函数。
import { execFileSync } from "node:child_process";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";

const ROOT = join(dirname(fileURLToPath(import.meta.url)), "..");

function py(code) {
  const out = execFileSync("python3", ["-c", code], { cwd: ROOT, encoding: "utf8" });
  return JSON.parse(out.trim().split("\n").pop());
}

// 让球胜平负行（照 500 真实结构裁）：value 里是 js 对象串，编号在 span.chnum，
// 北单指数在 input value="胜/平/负" 后面的 span.sp_value 上。
const TR_RQ = `<tr class="vs_lines" style="display:none" value="{index:'20',leagueName:'澳超',homeTeam:'阿德莱德联',guestTeam:'墨尔本胜利',endTime:'2026-12-17 16:35',rangqiuNum:'-1',scheduleDate:'2026-12-17'}" fid="1450955">
<td><span class="chnum">20</span></td>
<td class="league"><a href="https://liansai.500.com/zuqiu-20046/">澳超</a></td>
<td><span class="eng">16:35</span></td>
<td class="tr"><a title="阿德莱德联">阿德莱德联</a></td>
<td><strong>-1</strong></td>
<td class="tl"><a title="墨尔本胜利">墨尔本胜利</a></td>
<td><span class="sp_w35 eng pjoz">2.28</span><span class="asianhand">受半球</span></td>
<td class="h_br"><label class="label_n"><input type="checkbox" class="chbox" value="胜" onclick="return false"/><span class="sp_value">1.86</span></label></td>
<td class="h_br"><label class="label_n"><input type="checkbox" class="chbox" value="平" onclick="return false"/><span class="sp_value">3.40</span></label></td>
<td class="h_br"><label class="label_n"><input type="checkbox" class="chbox" value="负" onclick="return false"/><span class="sp_value">1.38</span></label></td>
</tr>`;

// 胜负过关行：足球，rq=-0.5，两边 SP
const TR_SF_FB = `<tr fid="1450955" matchtype="足球" lg="足球-澳超" homesxname="阿德莱德联" awaysxname="墨尔本胜利" pdate="26125" gdate="2026-12-17" ordernum="20" rq="-0.5" pendtime="2026-12-17 16:35">
<td data-type="sf" value="1" data-sp="2.00"><span>2.00</span></td>
<td data-type="sf" value="2" data-sp="1.64"><span>1.64</span></td>
</tr>`;

// 胜负过关行：篮球，±两位数分差 → 必须被丢掉
const TR_SF_BK = `<tr fid="9990001" matchtype="篮球" lg="篮球-NBA" homesxname="湖人" awaysxname="凯尔特人" pdate="26125" gdate="2026-12-17" ordernum="49" rq="-11.5" pendtime="2026-12-17 11:00">
<td data-type="sf" value="1" data-sp="1.25"><span>1.25</span></td>
<td data-type="sf" value="2" data-sp="0.79"><span>0.79</span></td>
</tr>`;

export default {
  name: "beidan_source",
  run() {
    const failures = [];
    let total = 0;
    const ok = (cond, label) => { total++; if (!cond) failures.push(label); };

    const r = py(`
import json
from ingest.sources import beidan500 as B
rqrow = B.parse_rq_row(${JSON.stringify(TR_RQ)}, "26125")
sfrow = B.parse_sf_row(${JSON.stringify(TR_SF_FB)})
bkrow = B.parse_sf_row(${JSON.stringify(TR_SF_BK)})
bd = B.build_bd(rqrow, sfrow)
bd_nop = B.build_bd({"hcp": "-2", "sp": [], "period": "26125", "num": "11", "date": "2026-12-16",
                     "league": "洲际杯", "home": "巴黎圣日耳曼", "away": "马梅洛迪日落"}, None)
rows = [
  {"fid": "1", "league": "澳超", "home": "阿德莱德联", "away": "墨尔本胜利", "date": "2026-12-17",
   "num": "20", "period": "26125", "_bd": bd},
  {"fid": "2", "league": "澳超", "home": "阿德莱德联", "away": "墨尔本胜利", "date": "2026-12-17",
   "num": "20", "period": "26124", "_bd": bd},
]
facts = [
  {"fid": "1", "date": "2026-12-17", "home": "阿德萊德聯", "away": "墨爾本勝利",
   "ids": {"beidan_no": "20"}, "markets": {}},
  {"fid": "2", "date": "2026-12-17", "home": "阿德萊德聯", "away": "墨爾本勝利",
   "ids": {"beidan_no": "20"}, "markets": {"bd": {"handicap": 0.5, "period": "26124"}}},
  {"fid": "3", "date": "2026-12-17", "home": "完全无关队", "away": "另一个队",
   "ids": {"beidan_no": "20"}, "markets": {}},
]
j = B.join_rows(rows, facts)
st = B.attach_bd(facts, rows, j)
print(json.dumps({"rq": rqrow, "sf": sfrow, "bk": bkrow, "bd": bd, "bd_nop": bd_nop,
                  "joined": {k: v["fid"] for k, v in j.items()}, "st": st,
                  "m1": facts[0]["markets"], "m2": facts[1]["markets"], "m3": facts[2]["markets"]}))
`);

    // 行解析
    ok(r.rq && r.rq.home === "阿德莱德联" && r.rq.away === "墨尔本胜利", "让球胜平负行解析队名");
    ok(JSON.stringify(r.rq.sp) === JSON.stringify(["1.86", "3.40", "1.38"]), "让球胜平负行解析 3way 指数");
    ok(r.rq.hcp === "-1" && r.rq.num === "20" && r.rq.period === "26125", "取让球数/编号/期号");
    ok(r.rq.league === "澳超" && r.rq.date === "2026-12-17", "取联赛与日期");
    ok(r.sf && r.sf.rq === "-0.5" && r.sf.sp.length === 2 && r.sf.league === "澳超", "胜负过关行解析 rq + 2way 指数");
    ok(r.bk === null, "胜负过关篮球行（±两位数分差）丢弃");
    // 让球符号：500 rangqiuNum 负=主让 → canonical 主让为正
    ok(r.bd.open && r.bd.open.handicap === 1.0, "canonical 让球 主让为正（开盘 -1 → 1）");
    ok(r.bd.cur && r.bd.cur.handicap === 0.5, "canonical 让球 主让为正（即时 -0.5 → 0.5）");
    ok(r.bd.handicap === 0.5, "顶层 handicap 取即时盘");
    ok(r.bd.open.home === 0.86 && r.bd.open.draw === 2.4 && r.bd.open.push === true, "3way 开盘水位 = SP-1");
    ok(r.bd.cur.home === 1.0 && r.bd.cur.away === 0.64, "2way 即时水位 = SP-1");
    ok(r.bd.src === "odds500_bjdc" && r.bd.period === "26125" && r.bd.num === "20", "打源标记/期号/编号");
    // 停售只留让球数
    ok(r.bd_nop.handicap === 2.0 && !r.bd_nop.cur && r.bd_nop.price_missing === true, "停售场次只补给让球数");
    // 对齐
    ok(r.joined["1"] === "1", "无期号场次配到当期行");
    ok(r.joined["2"] === "2", "fact 带期号 26124 → 必须配 26124 行（期号强制）");
    ok(!r.joined["3"], "队名不像 → 不对齐");
    // 补缺 / 不覆写 / 冲突
    ok(r.m1.bd && r.m1.bd.handicap === 0.5 && r.m1.bd.src === "odds500_bjdc", "缺 bd 的场次补上");
    ok(r.m1.bd.cur && r.m1.bd.cur.home === 1.0, "补上即时水位");
    ok(r.m2.bd.handicap === 0.5 && !r.m2.bd.src, "已有 bd 不覆写");
    ok(r.st.matched === 2 && r.st.filled === 1 && r.st.same === 1 && r.st.conflict === 0,
       "统计 matched/filled/same/conflict");

    return { passed: total - failures.length, total, failures };
  },
};
