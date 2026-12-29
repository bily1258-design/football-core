// publish/test_display_guard.mjs — 显示层两处口径守卫（用户实拍发现）：
// ① 同一 fid 在多个日档快照里各有一份 → 逐日表跨日重复展示；
//    run_pipeline._dedup_facts 必须去重（已有比分 > 日期更晚 > 靠后），且输出顺序稳定；
// ② 已完场有比分但 ★0 观望（深盘/低置信按口径不判）→ 卡片不能只留空白，
//    必须出「观望 · 不计判定」章（isObs / badgeHTML('obs') / 抽屉命中核对文案）；
// ③ 卡片编号原取 r.bn || r.jn → 两号同存的场次在竞足 tab 显示北单号。修法：竞足行自带
//    jzno = _CN_WD[销售日星期] + 3 位编号（fmt.sales_day 12:00 分界），槽位按 tab 取号，
//    ov（跨频道）合并成「北单号 / 竞彩号」。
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

    // ③ 编号口径（2026-12-21 用户定）：卡片编号原 r.bn || r.jn → 竞足 tab 出北单号。
    //    修法：竞足行自带 jzno（销售日星期 + 3 位编号），槽位按当前 tab 取号，ov 跨频道合并。
    const fmtpy = readFileSync(P("compute", "predict", "fmt.py"), "utf8");
    ok(/^SALES_CUTOFF_H = 12$/m.test(fmtpy), "fmt.py 销售日分界 12:00 单点常量");
    ok(/_CN_WD = \("周一", "周二", "周三", "周四", "周五", "周六", "周日"\)/.test(fmtpy),
      "_CN_WD 周一→周日 顺序（Monday=0）");
    ok(/def sales_day\(date: str, match_time: str\)/.test(fmtpy),
      "sales_day(date, match_time)：跨日场归前一日");
    ok(/def jz_no\(jn: str, date: str, match_time: str\)/.test(fmtpy),
      "jz_no：源 jn 只取编号数字，星期一律按销售日重算");
    const chpy = readFileSync(P("compute", "predict", "channels.py"), "utf8");
    ok(/"jzno": fmt\.jz_no\(jn, fact\.get\("date"\)/.test(chpy),
      "channels.display 出 jzno（与 bn/jn 同层）");
    const gv = readFileSync(P("publish", "gen_v2.py"), "utf8");
    ok(/"jzno": disp\.get\("jzno"\) or "",/.test(gv), "gen_v2 把 jzno 透传到前端行");
    ok(/if \(ST\.ch === 'jz'\) return jz;/.test(js), "竞足 tab 取竞彩号（不再显示北单号）");
    ok(/if \(ST\.ch === 'ov'\) return \[bn, jz\]\.filter\(Boolean\)\.join\(' \/ '\);/.test(js),
      "ov 跨频道槽位合并：北单号 / 竞彩号");
    ok(!/r\.bn \|\| r\.jn/.test(js), "旧的 r.bn || r.jn 取值已全部下线");
    ok(!/esc\(r\.bn \|\|/.test(js), "卡片编号槽位两处均走 noOf(r)");

    // 数据层：竞足场必须有 jzno，且格式恒为 周X + 3 位
    const PYJ = `
import json, re
d = json.load(open(${JSON.stringify(P("dist", "predictions.json"))}))
pr = d["predictions"]
fmt_ok = re.compile(r"^周[一二三四五六日]\\d{3}$")
have_jn = [p for p in pr if (p.get("display") or {}).get("jn")]
jz_rows = [p for p in pr if "jz" in (p.get("channels") or {})]
print("jz_rows", len(jz_rows))
print("jz_rows_with_jzno", sum(1 for p in jz_rows if (p.get("display") or {}).get("jzno")))
print("jn_rows", len(have_jn))
print("jn_rows_with_jzno", sum(1 for p in have_jn if (p.get("display") or {}).get("jzno")))
print("bad_format", sum(1 for p in pr if (p.get("display") or {}).get("jzno")
      and not fmt_ok.match(p["display"]["jzno"])))
both = [p for p in pr if (p.get("display") or {}).get("bn") and (p.get("display") or {}).get("jn")]
print("both_bn_jn", len(both))
`;
    const J_OUT = execFileSync("python3", ["-c", PYJ], { encoding: "utf8" });
    const num = (k) => { const m = J_OUT.match(new RegExp(k + " ([0-9]+)")); return m ? +m[1] : -1; };
    ok(num("jz_rows") > 0 && num("jz_rows") === num("jz_rows_with_jzno"),
      "竞足场（渠道 jz）100% 带 jzno（" + num("jz_rows") + " 场）");
    ok(num("jn_rows") === num("jn_rows_with_jzno"), "有竞彩编号的场次 100% 出 jzno");
    ok(num("bad_format") === 0, "jzno 格式恒为 周X + 3 位数字");
    ok(num("both_bn_jn") > 0, "确有两号同存的场次（竞足 tab 曾显示北单号）");

    // ④ 移动端断点与溢出检测工具在位（用户定的验收手段）
    const css = readFileSync(P("publish", "assets", "v2.css"), "utf8");
    ok(/\.grid\{[^}]*grid-template-columns:1fr;/.test(css.replace(/\s+/g, "")) ||
       /grid-template-columns:1fr/.test(css), "移动端（默认）卡片单列 1fr");
    ok(/\.side b\{[^}]*nowrap/.test(css.replace(/\s+/g, "")) || /white-space:nowrap/.test(css),
      "队名单行 nowrap");
    ok(/text-overflow:ellipsis/.test(css), "队名超长走省略号（截断兜底）");
    const mdom = readFileSync(P("publish", "measure_v2_dom.py"), "utf8");
    ok(/documentElement\.scrollWidth/.test(mdom) && /scrollWidth > b\.clientWidth/.test(mdom),
      "measure_v2_dom.py：横向溢出 + seg 队名 ellipsis 双检测");
    ok(/inScroller/.test(mdom), "横向滚动容器（tab 条）内的超宽不算溢出");
    ok(/if mobile and v\["cols"\] > 1:/.test(mdom), "移动端非单列判失败");

    // ⑤ 日期条标签口径（round-3 F1）：meta.today 是「最后一个有结算结果的日子」
    //    （gen_v2: anchor = generated_at[:10]），隔天打开就成旧值。若用它当
    //    「今天」的锚，12-29 会被印成「明天」——投注看板日期标签写错就是下错日子。
    //    口径：相对词（今天/明天/昨天）锚真实系统时钟；默认落点仍锚 meta.today
    //    （否则数据过期时首屏空白）。且额外 chip 只在选中日不等于那三格时出现。
    ok(/function todayStr\(\)/.test(js) && /new Date\(\)/.test(js.slice(js.indexOf("function todayStr()"))),
      "todayStr() 读系统时钟（相对词不锚 meta.today）");
    ok(/const dataDay = \(\) => \(ST\.data\.meta && ST\.data\.meta\.today\)/.test(js),
      "dataDay() 单独保留 meta.today 作默认落点");
    ok(/function dateOf\(key\) \{\s*\n\s*const t = dataDay\(\);/.test(js),
      "dateOf('today') 仍锚 meta.today（数据过期时首屏不空白）");
    ok(/const t = todayStr\(\);\s*\n\s*if \(iso === t\) return '今天';/.test(js),
      "dLabel 的相对词锚系统时钟");
    ok(/const quickIso = quick\.map\(dateOf\);/.test(js) && /quickIso\.indexOf\(selIso\) < 0/.test(js),
      "额外 chip 与三格去重（不再出现两个「明天 12.29」）");
    ok(!/ST\.date = v === todayStr\(\) \? 'today' : v;/.test(js),
      "ST.date 归一改锚 dataDay（否则点「明天」会跳回 meta.today）");

    return { passed: total - failures.length, total, failures };
  },
};
