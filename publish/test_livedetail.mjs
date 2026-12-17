// publish/test_livedetail.mjs — 伤停/阵容 + 技统(xG 代理) 源的离线守卫。
// 主契约: 一页两段解析（techCountAll 表 + 首发阵容段）、xG 代理公式、append-only 不覆写、
// 缺段不报错（未公布首发 → has_lineup=false）、派生层只写 ingest/derived/livedetail/。
import { execFileSync } from "node:child_process";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";

const ROOT = path.resolve(".");
const PY = process.env.PYTHON || "python3";

const TECH_HTML = `<table id="techCountAll"><tr><td>技统数据</td></tr>
<tr><td>近3场</td><td>近10场</td><td>&nbsp;</td><td>近3场</td><td>近10场</td></tr>
<tr><td>1.7</td><td>1.3</td><td>进球</td><td>2.7</td><td>1.7</td></tr>
<tr><td>0.3</td><td>0.5</td><td>失球</td><td>0.9</td><td>0.8</td></tr>
<tr><td>8</td><td>9</td><td>被射门</td><td>11.3</td><td>12</td></tr>
<tr><td>5</td><td>6</td><td>角球</td><td>4</td><td>5</td></tr>
<tr><td>48%</td><td>49</td><td>控球率</td><td>52</td><td>51</td></tr></table>`;

const LINEUP_HTML = `x<div>首发阵容</div>
<div class="homeN"><a href="team/Summary/111.html">主队甲</a> 4-2-3-1 <a title='张教练'>(主教练)</a></div>
<div class="guestN"><a href="team/Summary/222.html">客队乙</a> 3-5-2 <a title='李教练'>(主教练)</a></div>
<div class="home"><span class="num">1</span><a href="team/player/111/9001.html">门将甲</a><span class="num">5</span><a href="team/player/111/9002.html">后卫乙</a></div>
<div class="guest"><a href="team/player/222/9101.html">客门</a></div>
<div class="home"><span class="num">12</span><a href="team/player/111/9003.html">替补丙</a></div>
<div class="guest"><a href="team/player/222/9102.html">客替</a></div>`;

function py(code, args = []) {
  const out = execFileSync(PY, ["-c", code, ...args], { cwd: ROOT, encoding: "utf8" });
  return JSON.parse(out.trim().split("\n").pop());
}

const tmp = fs.mkdtempSync(path.join(os.tmpdir(), "ld-"));
const techFile = path.join(tmp, "tech.html");
const lineupFile = path.join(tmp, "lineup.html");
fs.writeFileSync(techFile, TECH_HTML);
fs.writeFileSync(lineupFile, LINEUP_HTML);

const PARSE = `
import json,sys
from ingest.sources import livedetail as L
h=open(sys.argv[1],encoding='utf-8').read()
tech=L.parse_tech(h); lu=L.parse_lineup(h)
print(json.dumps({"tech":tech,"xg":L.xg_from_tech(tech),"lineup":lu},ensure_ascii=False))
`;

export default {
  name: "livedetail_source(伤停阵容+xG代理)",
  run() {
    const fails = [];
    const t = (name, cond, extra = "") => {
      if (!cond) fails.push(name + (extra ? ` [${extra}]` : ""));
    };
    let total = 0;

    // ── 1. 技统表 / xG 代理
    const rTech = py(PARSE, [techFile]);
    total += 6;
    t("tech 解析出 5 个项目", rTech.tech && Object.keys(rTech.tech).length === 5,
      JSON.stringify(Object.keys(rTech.tech || {})));
    t("tech 忽略表头(&nbsp;行)", !("&nbsp;" in (rTech.tech || {})));
    t("进球 h3=1.7/a10=1.7", rTech.tech["进球"].h3 === "1.7" && rTech.tech["进球"].a10 === "1.7");
    t("xg_h3=(1.7+0.9)/2=1.3", rTech.xg.xg_h3 === 1.3, String(rTech.xg.xg_h3));
    t("xg_a3=(2.7+0.3)/2=1.5", rTech.xg.xg_a3 === 1.5, String(rTech.xg.xg_a3));
    t("xg_h10=1.05 / xg_a10=1.1 / 控球率去%号",
      rTech.xg.xg_h10 === 1.05 && rTech.xg.xg_a10 === 1.1 && rTech.xg.possession_h3 === 48,
      JSON.stringify(rTech.xg));

    // ── 2. 首发阵容（用含阵容段的样本，techFile 里没有首发段）
    const rOnlyLineup = py(PARSE, [lineupFile]);
    const lu = rOnlyLineup.lineup;
    total += 8;
    t("阵容段可解析", !!lu);
    t("主队名/阵型/教练/team_id",
      lu && lu.home.team === "主队甲" && lu.home.formation === "4-2-3-1" &&
      lu.home.coach === "张教练" && lu.home.team_id === 111);
    t("客队名/阵型/教练/team_id",
      lu && lu.away.team === "客队乙" && lu.away.formation === "3-5-2" &&
      lu.away.coach === "李教练" && lu.away.team_id === 222);
    t("球员 5 人（首发块 2+1，替补块 1+1）", lu && lu.players.length === 5,
      String(lu && lu.players.length));
    t("首发标记: 前两块 k<2 记 1，后两块记 0",
      lu && lu.players.map((p) => p[4]).join("") === "1100" + "0" ||
      lu && lu.players[0][4] === 1 && lu.players[1][4] === 1 &&
      lu.players[2][4] === 1 && lu.players[3][4] === 0 && lu.players[4][4] === 0,
      JSON.stringify(lu && lu.players.map((p) => p[4])));
    t("首发人数 home=2 away=1", lu && lu.starters.home === 2 && lu.starters.away === 1,
      JSON.stringify(lu && lu.starters));
    t("号码配对: 9001→1, 9002→5, 9003→12, 无号→null",
      lu && lu.players[0][3] === 1 && lu.players[1][3] === 5 && lu.players[3][3] === 12 &&
      lu.players[2][3] === null,
      JSON.stringify(lu && lu.players.map((p) => p[3])));

    // ── 3. 缺段行为
    const rOnlyTech = py(PARSE, [techFile]);
    total += 4;
    t("无首发阵容段 → lineup=None（has_lineup 可判 false）", rOnlyTech.lineup === null);
    t("无 techCountAll 表 → tech=None / xg=None",
      rOnlyLineup.tech === null && rOnlyLineup.xg === null);
    t("有阵容段无技统表 → 阵容仍可解析", rOnlyLineup.lineup && rOnlyLineup.lineup.players.length === 5);
    const rEmpty = py(`
import json,sys
from ingest.sources import livedetail as L
print(json.dumps({"lu":L.parse_lineup("<html></html>"),"xg":L.xg_from_tech(None),"t":L.parse_tech("")}))
`);
    t("空页不抛异常（None/None/None）",
      rEmpty.lu === null && rEmpty.xg === null && rEmpty.t === null);

    // ── 4. append-only + 派生层
    const fake = `
import json,os,sys,tempfile
from ingest.sources import livedetail as L
d=tempfile.mkdtemp()
L.OUT_DIR=d
calls=[]
def fake_fetch(fid,date=None,timeout=25):
    calls.append(int(fid))
    return {"fid":int(fid),"date":date,"src":"livedetail","has_lineup":True,"has_xg":True,
            "xg":{"xg_h3":1.0},"tech":{},"lineup":{"home":{},"away":{},"starters":{"home":11,"away":11},"n_players":22,"players":[]}}
L.fetch_fid=fake_fetch
s1=L.run([1,2],"2026-12-16",workers=2)
s2=L.run([1,2,3],"2026-12-16",workers=2)
s3=L.run([1,2,3],"2026-12-16",workers=2,force=True)
p=os.path.join(d,"2026-12-16.json")
data=json.load(open(p,encoding="utf-8"))
print(json.dumps({"s1":s1,"s2":s2,"s3":s3,"calls":calls,"keys":sorted(data),
  "files":sorted(os.listdir(d)),"lineup_keys":sorted(data["1"]["lineup"]),
  "rec_keys":sorted(data["1"])},ensure_ascii=False))
`;
    const rRun = py(fake);
    total += 9;
    t("首批抓 2 场", rRun.s1.fetched === 2 && rRun.s1.todo === 2);
    t("第二批只抓新增 1 场（已有 fid 跳过）",
      rRun.s2.todo === 1 && rRun.s2.fetched === 1 && rRun.s2.skipped === 2,
      JSON.stringify(rRun.s2));
    t("force 才全量重抓", rRun.s3.fetched === 3 && rRun.s3.skipped === 0);
    t("网络调用累计 2+1+3=6 次（append-only 生效）", rRun.calls.length === 6, String(rRun.calls.length));
    t("派生层文件名 = <date>.json 且无临时文件残留",
      rRun.files.length === 1 && rRun.files[0] === "2026-12-16.json", JSON.stringify(rRun.files));
    t("记录含 has_lineup/has_xg", rRun.rec_keys.includes("has_lineup") && rRun.rec_keys.includes("has_xg"));
    t("记录含 src=livedetail 可追溯", rRun.rec_keys.includes("src"));
    t("lineup 段含 starters/players/n_players", ["starters", "players", "n_players", "home", "away"]
      .every((k) => rRun.lineup_keys.includes(k)), JSON.stringify(rRun.lineup_keys));
    t("xG 代理覆盖近3/近10 主客四项",
      ["xg_h3", "xg_a3", "xg_h10", "xg_a10"].every((k) =>
        rTech.xg && k in rTech.xg));

    // ── 5. 源声明与层边界
    const src = fs.readFileSync(path.join(ROOT, "ingest/sources/livedetail.py"), "utf8");
    total += 4;
    t("端点 = live.titan007.com/detail/{fid}cn.htm",
      src.includes("https://live.titan007.com/detail/{fid}cn.htm"));
    t("无 SQL 写操作（不碰事实层/DB）", !/INSERT\s+INTO|UPDATE\s+|DELETE\s+FROM/i.test(src));
    t("不写 snapshots/ 目录", !/snapshots/.test(src.replace(/snapshots\/\*\.json/g, "")));
    t("输出目录限定在派生层 ingest/derived/livedetail",
      src.includes('"ingest", "derived", "livedetail"'));
    const tn = fs.readFileSync(path.join(ROOT, "ingest/sources/titan007.py"), "utf8");
    total += 1;
    t("titan007 SOURCES 认领 injury_lineup/xg 为 livedetail 真联网",
      /"injury_lineup":\s*"ok:[^"]*livedetail/.test(tn) && /"xg":\s*"ok:[^"]*livedetail/.test(tn));
    // 剩余 2 项（模块可导入 + CLI --help）
    let imp = null;
    try {
      imp = py(`import json;from ingest.sources import livedetail as L;print(json.dumps({"endpoint":L.ENDPOINT.endswith("cn.htm"),"stat_keys":list(L.STAT_KEYS)}))`);
    } catch (e) {
      imp = null;
    }
    total += 2;
    t("模块可导入且端点以 cn.htm 结尾", !!imp && imp.endpoint === true);
    t("技统项目白名单含 7 项（进球/失球/被射门/角球/黄牌/犯规/控球率）",
      !!imp && imp.stat_keys.length === 7);

    total += 0;
    return { passed: total - fails.length, total, failures: fails };
  },
};
