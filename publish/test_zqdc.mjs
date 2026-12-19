// publish/test_zqdc.mjs — 赛程/编号/比分真联网源 + form 内算 + 快照幂等 的离线守卫。
// 主契约: 北单24h窗口选集(月0基两种编码都吃)、date=窗口日非开球日、比分只在完场(-1)或
// 下半场且开球+150min 后写、竞彩号只标注不加场、form 严格早于该场日、快照 sha 剔 created_at
// 使同输入重跑落到 unchanged（续跑等价的地基）。
import { execFileSync } from "node:child_process";
import path from "node:path";

const ROOT = path.resolve(".");
const PY = process.env.PYTHON || "python3";

function py(code) {
  const out = execFileSync(PY, ["-c", code], { cwd: ROOT, encoding: "utf8" });
  return JSON.parse(out.trim().split("\n").pop());
}

const PROBE = `
import json, os, sys, tempfile
sys.path.insert(0, ".")
from datetime import datetime, timedelta
from ingest.sources import zqdc as Z
from ingest.align import form as F
from ingest.snapshots import writer as W
R = {}
# ── 1. 时间/月份
R["parse_time"] = Z.parse_time(["s","","","","","","","","","","","","2026,11,18,01,00,00"])
R["parse_time_disp"] = Z.parse_time(["s","","","","","","","","","","","01:00"])
R["parse_time_disp_md"] = Z.parse_time(["s","","","","","","","","","","","12-17 20:00"])
R["fix_month_zerobased"] = Z.fix_month("2026-11-18 01:00", "2026-12-17")
R["fix_month_keep"] = Z.fix_month("2026-12-18 01:00", "2026-12-17")
R["fix_month_yearroll"] = Z.fix_month("2026-11-05 01:00", "2026-12-17")
# ── 2. 完场判定
R["finished_old"] = Z.match_finished("2026-12-17 01:00", now=datetime(2026,12,17,5,0))
R["finished_recent"] = Z.match_finished("2026-12-17 01:00", now=datetime(2026,12,17,2,0))
# ── 3. 比分门
R["score_done"] = Z._score_of(["s"]*13+["-1","2","1"], "2026-12-17")
R["score_live"] = Z._score_of(["s"]*13+["3","1","0"], "2026-12-17")
R["score_pre"] = Z._score_of(["s"]*13+["0","0","0"], "2026-12-17")
# ── 4. 窗口选集（北单 + 竞彩只标注）
bd = lambda sid,bno,jz,mo,d: {"sid": sid, "league":"L", "home_team":"主","away_team":"客",
   "fields":["s"]*57+[jz,"",""]+["","","","","","","","","","","","","","","","","",""]
}
def mk(sid, bno, jz, f12):
    f = ["s"]*70
    f[0]=sid; f[2]="L"; f[5]="主"; f[8]="客"; f[12]=f12; f[13]="0"; f[14]="0"; f[15]="0"
    f[57]=jz; f[59]=bno
    return {"sid":sid, "league":"L", "home_team":"主","away_team":"客","fields":f}
rows_in = [mk("1","20","",'2026,11,18,01,00,00'),   # 12-18 01:00 落在 12-17 窗口
           mk("2","21","周四001",'2026,11,17,20,00,00'),
           mk("3","","周四002",'2026,11,17,21,00,00'),  # 非北单 → 不成行
           mk("4","22","",'2026,11,20,01,00,00')]        # 12-20 出窗
R["window"] = Z.select_rows(rows_in, "2026-12-17")
# 窗口空 + 窗口日 ≈ 今天(±1) → 退全部北单（历史日不回退，见 select_rows 注释：避免写坏不可变快照）
_td = datetime.now()
_near = "%d,%d,%d,01,00,00" % (_td.year, _td.month - 1, _td.day)   # 源月份 0 基
R["window_fallback"] = [r["fid"] for r in Z.select_rows([mk("9","30","",_near)], _td.strftime("%Y-%m-%d"))]
# 历史日窗口空 → 绝不回退（否则把当日在售场次错标成历史日期）
R["window_no_fallback_old"] = [r["fid"] for r in Z.select_rows([mk("9","30","",'2026,11,25,01,00,00')], "2026-12-17")]
# ── 5. form 严格早于
tl = {"甲":[("2026-12-01",3,1),("2026-12-05",0,2),("2026-12-09",2,2),("2026-12-13",1,0),("2026-12-17",5,0)]}
R["form_before"] = F.form_of(tl, "甲", "2026-12-17")
R["form_empty"] = F.form_of(tl, "无此队", "2026-12-17")
fs = [{"fid":"x","date":"2026-12-17","home":"甲","away":"乙","score":"","form":{"home_gd":None,"away_gd":None}}]
R["attach"] = (F.attach_form(fs, tl), fs[0]["form"])
R["keep"] = (F.attach_form(fs, tl), fs[0]["form"])
# ── 6. 快照幂等：sha 剔 created_at，同输入重跑 unchanged / 改了 refused
tmp = tempfile.mkdtemp(prefix="snapz-")
W.SNAP_DIR = __import__("pathlib").Path(tmp); W.INDEX = W.SNAP_DIR/"INDEX.json"
f1 = [{"fid":"1","date":"2026-12-17","home":"A","away":"B","score":"1 - 0",
       "markets":{"1x2":{"odds":[2.0,3.0,4.0]}},"form":{},"ids":{},"flags":{}}]
W.write_snapshot("2026-12-17", f1, watermark={"w":1})
W.write_snapshot("2026-12-17", f1, watermark={"w":1})
R["idem"] = json.loads(open(str(W.SNAP_DIR/"INDEX.json")).read())["snapshots"]["2026-12-17"]["n"]
R["rerun_same"] = W.write_snapshot("2026-12-17", f1, watermark={"w":1})["status"]
f2 = [dict(f1[0], score="2 - 0")]
R["rerun_changed"] = W.write_snapshot("2026-12-17", f2, watermark={"w":1})["status"]
R["force_changed"] = W.write_snapshot("2026-12-17", f2, watermark={"w":1}, force=True)["status"]
R["created_at_kept"] = json.loads(open(str(W.SNAP_DIR/"matches_20261217.json")).read())["created_at"]
print(json.dumps(R, ensure_ascii=False, default=str))
`;

let R;
try {
  R = py(PROBE);
} catch (e) {
  console.log(JSON.stringify({ passed: 0, total: 1, failures: [String(e.message).slice(0, 300)] }));
  process.exit(1);
}

let passed = 0, total = 0;
const failures = [];
function ok(cond, msg) { total++; if (cond) passed++; else failures.push(msg); }
function eq(a, b, msg) { ok(JSON.stringify(a) === JSON.stringify(b), `${msg} (got ${JSON.stringify(a)})`); }

eq(R.parse_time, "2026-11-18 01:00", "f[12] 解析小时分钟");
eq(R.parse_time_disp, "", "f[11] 仅 HH:MM 不可反推日期 → 留空");
ok(/^\d{4}-12-17 20:00$/.test(R.parse_time_disp_md), "f[11] 带日期形态可用");
eq(R.fix_month_zerobased, "2026-12-18 01:00", "月0基校正 (11→12)");
eq(R.fix_month_keep, "2026-12-18 01:00", "正确月份不被改动");
eq(R.fix_month_yearroll, "2026-12-05 01:00", "跨年回卷");

ok(R.finished_old === true, "开球+4h 判完场");
ok(R.finished_recent === false, "开球+1h 不完场");

eq(R.score_done, "2-1", "status=-1 写比分");
eq(R.score_live, "", "status=3 且未过 150min 不写比分");
eq(R.score_pre, "", "未开赛不写比分");

const w = R.window || [];
eq(w.length, 3, "北单∪竞彩池在窗口内成行(出窗剔除)");
eq(w.map((r) => r.fid).sort(), ["1", "2", "3"], "窗口选集 fid");
ok(w.every((r) => r.date === "2026-12-17"), "date=窗口日不是开球日");
eq(w.filter((r) => r.beidan_no).length, 2, "北单行都带北单号");
eq(w.find((r) => r.fid === "3").source, "jingcai", "竞彩池行标 source=jingcai 且无北单号");
eq(w.find((r) => r.fid === "1").match_time, "2026-12-18 01:00", "跨日开球时间保留");
eq(w.find((r) => r.fid === "2").jingcai_no, "周四001", "竞彩号只标注");
eq(R.window_fallback, ["9"], "窗口无命中退全部北单（窗口日≈今天）");
eq(R.window_no_fallback_old, [], "历史日窗口空不回退（不把在售场次错标成历史日）");

eq(R.form_before, [1.75, 0.25], "form pts/gd (前4场, 严格排除本日 5-0)");
eq(R.form_empty, [0, 0], "无历史 form=0");
eq(R.attach[1], { home_gd: 0.25, away_gd: 0.0 }, "attach_form 填写 gd");
eq(R.keep[1], { home_gd: 0.25, away_gd: 0.0 }, "已算过的 form 不覆写");

eq(R.idem, 1, "快照 n 落盘");
eq(R.rerun_same, "unchanged", "同输入重跑 → unchanged（created_at 不进 sha）");
eq(R.rerun_changed, "refused_immutable", "内容变了 → 拒绝覆盖事实层");
eq(R.force_changed, "written", "force=true 才允许覆盖");
ok(typeof R.created_at_kept === "string" && R.created_at_kept.length >= 19, "created_at 复用已有值");

const res = { passed, total, failures };
if (passed !== total) console.log(JSON.stringify(res));
export default { name: "zqdc+form+快照幂等", run: async () => res };
