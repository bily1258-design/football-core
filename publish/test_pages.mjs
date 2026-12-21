// publish/test_pages.mjs — Pages 静态出口 dist/pages/ 的守卫：
// ① 前端资源与 publish/assets/ 逐字节一致（前端只留一份，不在新仓改写）；
// ② data/v2.json 与 dist/product/v2.json 逐字节相同（出口不加工数据）；
// ③ 指纹 v2_stamp.json = sha256(v2.json)[:12]、首屏包 partial=true 且是全量子集；
// ④ 无本机绝对路径（Pages 产物要能原样推到远端）；
// ⑤ 同输入重跑逐字节一致（gen_pages 写临时目录比对）。
import { execFileSync } from "node:child_process";
import { createHash } from "node:crypto";
import { mkdtempSync, readFileSync, existsSync, statSync, rmSync } from "node:fs";
import { tmpdir } from "node:os";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";

const ROOT = join(dirname(fileURLToPath(import.meta.url)), "..");
const P = (...a) => join(ROOT, ...a);
const sha = (b) => createHash("sha256").update(b).digest("hex");
const FRONT = ["index.html", "v2.html", "v2.js", "v2.css"];

export default {
  name: "pages_export",
  run() {
    const failures = [];
    let total = 0;
    const ok = (c, label) => { total++; if (!c) failures.push(label); };
    const pages = P("dist", "pages");
    const v2prod = P("dist", "product", "v2.json");

    if (!existsSync(join(pages, "data", "v2.json"))) {
      return { passed: 0, total: 1, failures: ["dist/pages 未生成（先跑 publish/gen_pages.py）"] };
    }

    // ① 前端资源 = publish/assets 只读副本
    for (const f of FRONT) {
      const a = P("publish", "assets", f);
      const b = join(pages, f);
      ok(existsSync(b), `dist/pages/${f} 存在`);
      ok(existsSync(a) && existsSync(b) &&
        sha(readFileSync(a)) === sha(readFileSync(b)),
        `${f} 与 publish/assets 逐字节一致`);
    }

    // ①b 改了 v2.js / v2.css 必须同步换 ?v=（否则微信内旧缓存照跑旧脚本）
    for (const [asset, page] of [["v2.js", "v2.html"], ["v2.css", "v2.html"]]) {
      const html = readFileSync(P("publish", "assets", page), "utf8");
      const want = sha(readFileSync(P("publish", "assets", asset))).slice(0, 8);
      const m = html.match(new RegExp(asset.replace(".", "\\.") + "\\?v=([0-9a-f]{8})"));
      ok(!!m && m[1] === want, `${page} 的 ${asset}?v= 等于 sha256(${asset})[:8]`);
    }

    // ② 出口不加工数据
    const v2b = readFileSync(join(pages, "data", "v2.json"));
    ok(existsSync(v2prod) && sha(v2b) === sha(readFileSync(v2prod)),
      "data/v2.json 与 dist/product/v2.json 逐字节相同");
    const doc = JSON.parse(v2b.toString("utf8"));
    ok((doc.meta || {}).count === (doc.matches || []).length,
      "meta.count 与 matches 长度一致");
    ok((doc.matches || []).length > 0, "matches 非空");

    // ③ 指纹 + 首屏包
    const stamp = JSON.parse(readFileSync(join(pages, "data", "v2_stamp.json"), "utf8"));
    ok(stamp.v === sha(v2b).slice(0, 12), "stamp = sha256(v2.json)[:12]");
    ok(typeof stamp.v === "string" && stamp.v.length === 12, "stamp 12 位");
    const boot = JSON.parse(readFileSync(join(pages, "data", "v2_boot.json"), "utf8"));
    ok(boot.partial === true, "v2_boot.json partial=true");
    const ids = new Set((doc.matches || []).map((m) => m.id));
    ok((boot.matches || []).every((m) => ids.has(m.id)), "首屏包场次是全量真子集");
    ok((boot.matches || []).length <= (doc.matches || []).length, "首屏包不大于全量");
    ok(boot.meta && boot.meta.count === doc.meta.count, "首屏包沿用同一 meta.count");

    // ③b 按日分块（候补⑥）：一天一档 data/v2_day/<d>.json + 清单 data/v2_days.json
    const man = JSON.parse(readFileSync(join(pages, "data", "v2_days.json"), "utf8"));
    const daySum = {};
    for (const m of doc.matches || []) daySum[m.d] = (daySum[m.d] || 0) + 1;
    ok(man.manifest === true && Array.isArray(man.days) && man.days.length > 1, "v2_days.json 有清单");
    ok(man.total === (doc.matches || []).length, "清单 total = 全量场次数");
    ok(man.days.every((e) => daySum[e.d] === e.n), "清单各日 n 与 v2.json 一致");
    ok(Object.keys(daySum).every((d) => man.days.some((e) => e.d === d)), "v2.json 每日都在清单里");
    ok(man.days.reduce((a, e) => a + e.n, 0) === man.total, "各日 n 之和 = total");
    for (const e of man.days) {
      const b = readFileSync(join(pages, "data", "v2_day", e.d + ".json"));
      ok(sha(b).slice(0, 12) === e.sha, "v2_day/" + e.d + ".json sha 对得上清单");
      const o = JSON.parse(b.toString("utf8"));
      ok(o.d === e.d && o.n === e.n && o.matches.length === e.n, "v2_day/" + e.d + ".json 自洽");
    }
    ok(JSON.stringify(boot.days) === JSON.stringify(man.days), "首屏包 days 清单与 v2_days.json 同");

    // ③c 前端按日按需加载（老出口无 v2_day/ 时回退全量包）
    const js = readFileSync(join(pages, "v2.js"), "utf8");
    ok(js.includes("data/v2_day/") && js.includes("_loadOne") && js.includes("_ensureDay"), "v2.js 按日懒加载（候补⑨）");
    ok(js.includes("ST.data.days") && js.includes("_loadFull"), "v2.js 保留无清单时回退全量包");
    ok(js.includes("dayLoad"), "v2.js 暴露按日进度 dayLoad");
    ok(js.includes("const mn = mf ? (mf.n || 0) : 0") && js.includes("else if (mn) o = { n: Math.max(mn"),
      "未结算日（daily 无行）的日历格子用日清单 days[].n 兜底，不画成「无场次」");
    ok(js.includes("day-prog") && js.includes("载入 ${dl.loaded}/${dl.total} 天"), "「全部日期」补齐期间在日期条印进度（载入 N/M 天），补齐完自动消失");
    ok(js.includes("_cp.classList.contains('show')) renderCal()"), "日历弹层开着时 render() 带重画：懒加载后虚线格即时变实算");
    ok(js.includes("st.w === 'lz' ? ' lz'") && js.includes("st.w === 'uns' ? ' uns'") && js.includes("· 未出结果"),
      "日历格区分三态：实算 / 预览(虚线) / 有场次未出结果(空心点)");
    // 日历格 title 直接印命中/未中数（不用点进去才知道），每格都带 title
    ok(js.includes("命中 ' + st.hit + ' / 未中 ' + st.miss") && js.includes("' · ' + st.n + ' 场'"),
      "日历格 title 印命中/未中（实算与预览格同源，不重算）");
    ok(/cells \+= '<div class="' \+ cls \+ '" data-d="' \+ iso \+ '"' \+ ' title=/.test(js),
      "日历格无论有无场次都输出 title（悬停有反馈，不再只预览格才有）");
    const css = readFileSync(join(pages, "v2.css"), "utf8");
    ok(css.includes(".day-prog .trk i"), "进度条样式单点在 v2.css（.day-prog/.trk）");
    ok(css.includes(".cal-cell.lz{") && css.includes(".cal-cell.uns .den i.on{"), "日历三态样式落地");
    // ③c-2 候补⑨：首屏不再后台拉全部日块（真按需）—— 只有切日/全部日期才拉
    ok(!js.includes("_loadDays"), "v2.js 首屏不再自动补齐全部日块");
    ok(js.includes("if (booted && _man().length)") && js.includes("ST.ensureDay") && js.includes("ST.loadAll"),
      "v2.js 首屏只画 boot，明细分给切日(lazy)/全部日期(lazy)两条路");
    ok(js.includes("if (v === 'all') { if (ST.loadAll) ST.loadAll().then(_done); else _done(); }"),
      "「全部日期」才补齐所有日块");
    ok(js.includes("ST.dayPending") && js.includes("该日明细载入中"), "切日未到位时给载入提示，不报「这天没有场次」");
    ok(js.includes("function dailyRow") && js.includes("pre: 1"), "未加载日子的日历/日期条用后端 daily 块预览（前端不重算）");
    ok(js.includes("const dyRows = ((ST.data.daily || {}).rows) || []") && js.includes("dyBy"),
      "近 14 天曲线改读后端 daily 块（首屏即可画）");

    // ③d 逐日战绩块（候补⑧）：后端 daily 单点算，前端只渲染
    ok(!!(doc.daily && Array.isArray(doc.daily.rows) && doc.daily.rows.length > 0), "v2.json 带 daily 逐日战绩块");
    ok(JSON.stringify(boot.daily) === JSON.stringify(doc.daily), "首屏包 daily 与 v2.json 同（不必等全量）");
    const dr = doc.daily.rows;
    ok(dr.every((r, i) => i === 0 || dr[i - 1].d > r.d), "daily.rows 按日期降序");
    ok(dr.every((r) => r.ch && ["hk", "tg", "bd", "hg", "jz"].every((c) => r.ch[c] && (!r.ch[c].n) === (r.ch[c].rate == null))),
      "daily 每行五频道齐且无样本(n=0/空)即 rate 为空（不编数）");
    ok(["hk", "tg", "bd", "hg", "jz"].every((c) => {
      const a = dr.reduce((s, r) => s + (r.ch[c].n || 0), 0);
      const b = (doc.channels[c] || {}).n;
      return b == null || a === b;
    }), "daily 各日 n 之和 = channels 块 n（同一口径）");
    ok(js.includes("dailyHTML") && js.includes("dailyBox"), "v2.js 渲染逐日战绩块");

    // ④ 无本机绝对路径
    for (const f of FRONT.concat(["data/v2.json", "data/v2_boot.json", "data/v2_stamp.json", "data/v2_days.json", "data/v2_day/" + man.days[0].d + ".json"])) {
      const t = readFileSync(join(pages, f), "utf8");
      ok(!t.includes("/data/data/com.termux") && !t.includes("/home/"),
        `${f} 无本机绝对路径`);
    }

    // ⑤ 幂等：重跑到临时目录，逐字节比对 3 个 data 文件 + 4 个前端文件
    const tmp = mkdtempSync(join(tmpdir(), "fcpages_t_"));
    try {
      execFileSync("python3", [P("publish", "gen_pages.py"), "--out", tmp], { cwd: ROOT });
      for (const f of FRONT.concat(["data/v2.json", "data/v2_boot.json", "data/v2_stamp.json", "data/v2_days.json", "data/v2_day/" + man.days[0].d + ".json"])) {
        ok(sha(readFileSync(join(tmp, f))) === sha(readFileSync(join(pages, f))),
          `重跑逐字节一致: ${f}`);
      }
      ok(statSync(join(pages, "data", "v2.json")).size === Buffer.byteLength(v2b),
        "data/v2.json 字节数稳定");
      // boot 的场次窗口必须锚在 doc.meta.today（运行日），不能读系统时钟——
      // 否则跨零点跑测试会把「昨天起」挪成「今天起」，day 边界上必挂
      const gp = readFileSync(P("publish", "gen_pages.py"), "utf8");
      ok(gp.includes('(doc.get("meta") or {}).get("today")') && !/\n    t = today or datetime\.date\.today/.test(gp),
        "gen_pages.boot 的「今天」锚 doc.meta.today（跨零点幂等）");
      // boot 保留「meta.today − 1 天」起的场次（BOOT_KEEP_DAYS=1），窗口以运行日为准
      const bootFrom = new Date(Date.parse(doc.meta.today + "T00:00:00Z") - 86400000).toISOString().slice(0, 10);
      ok(boot.matches.length > 0 && boot.matches.every((m) => (m.d || "") >= bootFrom),
        `boot 场次都 ≥ meta.today−1（${bootFrom}），首屏窗口不读系统时钟`);
    } finally {
      rmSync(tmp, { recursive: true, force: true });
    }

    return { passed: total - failures.length, total, failures };
  },
};
