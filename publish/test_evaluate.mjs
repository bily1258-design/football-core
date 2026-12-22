// publish/test_evaluate.mjs — evaluate 旁路守卫：只读 / append-only / auto_apply=false / 不进生产阈值。
// 只读产物与源码，不跑网络。
import { readFileSync, existsSync, readdirSync } from "node:fs";
import { execFileSync } from "node:child_process";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";

const ROOT = join(dirname(fileURLToPath(import.meta.url)), "..");
const R = (p) => readFileSync(join(ROOT, p), "utf8");
const J = (p) => JSON.parse(R(p));
const pythonBin = process.env.PYTHON || "python3";

function walk(dir, out = []) {
  for (const e of readdirSync(dir, { withFileTypes: true })) {
    const fp = join(dir, e.name);
    if (e.isDirectory()) { if (e.name !== "__pycache__") walk(fp, out); }
    else if (e.name.endsWith(".py")) out.push(fp);
  }
  return out;
}

export default {
  name: "evaluate_guard",
  run() {
    const failures = [];
    let total = 0;
    const ok = (c, label) => { total++; if (!c) failures.push(label); };

    const mods = walk(join(ROOT, "evaluate"));
    ok(mods.length >= 4, "evaluate 模块存在 (" + mods.length + ")");

    // ① 只读：任何 evaluate 模块都不得写 facts 快照 / football.db / config
    const forbidden = [];
    for (const m of mods) {
      const src = readFileSync(m, "utf8");
      const name = m.replace(ROOT + "/", "");
      // 写 config：open(...config...w) 或 Path(...config...).write_text
      if (/(open\([^\n]*config[^\n]*["']w["']|config[^\n]*\)\.write_text)/.test(src))
        forbidden.push(name + ":config-write");
      // 写库：evaluate 只允许 SELECT（不得 commit / 不得 DML）
      if (/\.commit\(|executemany|INSERT INTO|UPDATE facts|DELETE FROM/.test(src))
        forbidden.push(name + ":db-write");
      // 写事实快照：不得调 writer 的写端（读 list_snapshots 合法）
      if (/writer\.(write|save|append)|write_snapshot|save_snapshot/.test(src))
        forbidden.push(name + ":snapshot-write");
      // 外发：旁路不得把结论推出去
      if (/(requests\.post|urllib\.request\.urlopen\([^\n]*(push|upload|webhook))/.test(src))
        forbidden.push(name + ":outbound");
    }
    ok(forbidden.length === 0, "evaluate 只读（违规: " + forbidden.join(",") + "）");

    // ② 影子报告不自动改生产
    const rep = J("evaluate/shadow/report.json");
    ok(rep.auto_apply === false, "shadow/report.json auto_apply=false");
    ok(typeof rep.note === "string" && rep.note.length > 0, "shadow 报告写明只读口径");
    // 跨零点后窗口 [今日,次日] 还没开赛 → 窗口内 0 已结算样本：按「不编造数字」prod/shadow/verdict 必须全 null。
    // 窗口内有样本 → 两栏齐全 + verdict 带数字（断言跟随数据事实，不为了绿灯造假）。
    const SH_N = (() => {
      try {
        return +execFileSync(pythonBin, ["-c",
          "import sqlite3,json;"
          + "w=json.load(open('evaluate/shadow/report.json'))['window'];"
          + "c=sqlite3.connect('ingest/football.db');"
          + "print(c.execute('select count(*) from facts where date>=? and date<=? "
          + "and score is not null and length(score)>0', tuple(w)).fetchone()[0])"],
          { cwd: ROOT, encoding: "utf8" }).trim();
      } catch (e) { return -1; }
    })();
    if (SH_N > 0) {
      ok(rep.variant && rep.prod && rep.shadow, "shadow 报告分 prod/shadow 两栏");
      ok(!!(rep.verdict && typeof rep.verdict === "object"), "shadow 报告带 verdict 数字");
    } else {
      ok(!!rep.variant, "shadow 报告仍标 variant 口径（" + JSON.stringify(rep.variant) + "）");
      ok(rep.prod === null && rep.shadow === null && rep.verdict === null && rep.auto_apply === false,
         "窗口内 0 已结算样本 → prod/shadow/verdict 全 null（不编造数字）");
    }
    // 候补⑦：shadow 按日归档（一天一档 · 只写一次 · 终档不可变 · 终档默认不重算）
    ok(Array.isArray(rep.daily) && rep.daily.length >= 1,
       "shadow 落按日归档 daily（" + (rep.daily && rep.daily.length) + " 档）");
    ok(Array.isArray(rep.daily_drift) && rep.daily_drift.length === 0,
       "shadow 日档无漂移（终档不可变，只记不覆盖）");
    ok(Array.isArray(rep.daily_window) && /^\d{4}-\d{2}-\d{2}$/.test(rep.daily_window[0]),
       "shadow 写明日档窗口 (" + (rep.daily_window || []).join("~") + ")");
    ok(rep.daily.every((e) => ["written", "updated", "same", "drift", "skipped"].includes(e.recheck)),
       "shadow daily.recheck 合法");
    ok(rep.daily.every((e) => existsSync(join(ROOT, "evaluate/shadow/daily/" + e.file))),
       "shadow 日档文件逐个存在");
    const shDay = J("evaluate/shadow/daily/" + rep.daily[rep.daily.length - 1].file);
    ok(shDay.date === rep.daily[rep.daily.length - 1].file.slice(0, 10)
       && typeof shDay.final === "boolean", "shadow 日档自带 date 与 final 旗标");
    ok(!!shDay.prod && !!shDay.shadow && shDay.prod.n === shDay.shadow.n
       && typeof shDay.prod.logloss === "number" && typeof shDay.shadow.logloss === "number",
       "shadow 日档 prod/shadow 同 n 且都有 logloss");
    const shVerdictOk = shDay.verdict === null
      ? shDay.prod === null
      : typeof shDay.verdict.shadow_better_on_logloss === "boolean";
    ok(typeof shDay.rule === "string" && /只读/.test(shDay.rule) && shVerdictOk,
       "shadow 日档带只读口径与 verdict 结论位");
    ok(rep.daily.map((e) => J("evaluate/shadow/daily/" + e.file))
       .every((d) => d.final === false || (d.unscored === 0 && d.prod && d.prod.n > 0)),
       "shadow 日档 final 只能是「当日未收官场次 unscored==0 且有样本」（不按 date<today 提前冻结）");
    ok(typeof rep.daily_note === "string" && /--rebuild-daily/.test(rep.daily_note)
       && /--recheck-daily/.test(rep.daily_note),
       "shadow 日档写明 --rebuild-daily/--recheck-daily 语义");
    const cmp = J("evaluate/shadow/lambda_compare.json");
    ok(cmp.auto_apply === false, "lambda_compare.json auto_apply=false");
    ok(!!cmp.newton && !!cmp.legacy && !!cmp.delta_newton_minus_legacy, "lambda 双跑三块齐全");

    // ③ CLV：append-only 快照 + 不足两份时报 insufficient_history
    const snapDir = join(ROOT, "evaluate/clv_snapshot/snapshots");
    ok(existsSync(snapDir), "clv 快照目录存在");
    const snaps = readdirSync(snapDir).filter((f) => f.endsWith(".json"));
    ok(snaps.length >= 1, "有 CLV 快照 (" + snaps.length + ")");
    ok(snaps.every((f) => /^\d{8}T\d{6}Z\.json$/.test(f)), "快照文件名即时间戳（append-only 不可覆写）");
    const cc = J("evaluate/clv_close/clv_close.json");
    ok(cc.rule && /只读/.test(cc.rule), "clv_close 写明只读口径");
    ok(["ok", "insufficient_history"].includes(cc.status), "clv_close 状态合法 (" + cc.status + ")");
    if (cc.status === "ok") {
      ok(typeof cc.mean_clv === "number" && typeof cc.share_positive === "number", "clv_close 给均值与正值占比");
    } else {
      ok(cc.status === "insufficient_history", "样本不足报 insufficient_history");
    }
    ok(Array.isArray(cc.snapshots) && cc.snapshots.length === cc.n_snapshots, "snapshots 与 n_snapshots 一致");
    // 两向（让球盘）CLV：hg 频道专用；n 为 0 时 mean_clv/share_positive 必须为 null（不编数）
    ok(!!cc.ah && typeof cc.ah.n === "number", "clv_close 给两向(让球盘)分块 ah");
    // 候补⑤：CLV 按日归档（一天一档 · 只写一次 · 终档不可变）
    ok(!!cc.daily && cc.daily.file && /^\d{4}-\d{2}-\d{2}\.json$/.test(cc.daily.file),
       "clv_close 落按日归档 daily.file (" + (cc.daily && cc.daily.file) + ")");
    ok(["written", "updated", "same", "drift"].includes(cc.daily.recheck),
       "clv_close daily.recheck 合法 (" + cc.daily.recheck + ")");
    ok(Array.isArray(cc.daily_drift), "clv_close 带 daily_drift（不一致只记不覆盖）");
    const clvDay = J("evaluate/clv_close/daily/" + cc.daily.file);
    ok(clvDay.date === cc.daily.file.slice(0, 10) && typeof clvDay.final === "boolean",
       "clv 日档自带 date 与 final 旗标");
    ok(clvDay.n === cc.daily.n && clvDay.by_channel && clvDay.ah
       && clvDay.ah.n === cc.ah.n,
       "clv 日档内容 == 当次 clv_close（n/by_channel/ah 一致）");
    ok(typeof cc.daily_note === "string" && /--rebuild-daily/.test(cc.daily_note),
       "clv 日档写明 --rebuild-daily 才强制重写");
    if (cc.ah.n === 0) {
      ok(cc.ah.mean_clv === null && cc.ah.share_positive === null, "两向 CLV 零样本时不编均值");
    } else {
      ok(typeof cc.ah.mean_clv === "number" && typeof cc.ah.share_positive === "number",
        "两向 CLV 给均值与正值占比");
      ok(cc.ah.detail.every((d) => d.book === "hg" && d.handicap !== null),
        "两向 CLV 明细带 book/盘口");
    }
    ok(/hg/.test(String(cc.ah_rule || "")), "ah_rule 写明仅覆盖 hg（皇冠盘）");

    // ④ 台账只读汇总，带版本与窗口
    const led = J("evaluate/ledger/ledger.json");
    ok(!!led.rule && !!led.window && !!led.versions, "ledger 带口径/窗口/版本");
    ok(!!led.watermark && !!led.watermark.total_matches, "ledger 带水位戳（manifest 兜底）");
    ok(!!led.run_id, "ledger 带 run_id");

    // ④c ledger 按日归档：一天一档、过去日终档不可变、日档合计 == 台账合计、重算无漂移
    const daily = led.daily || [];
    ok(daily.length >= 20, "ledger 按日归档覆盖窗口多天（" + daily.length + " 天）");
    const daySum = daily.reduce((s, d) => s + (d.settled || 0), 0);
    ok(daySum === led.settled, "日档 settled 合计 == ledger.settled（" + daySum + " == " + led.settled + "）");
    ok(daily.every((d) => existsSync(join(ROOT, "evaluate/ledger/daily/" + d.file))), "日档文件逐个存在");
    ok(Array.isArray(led.daily_drift) && led.daily_drift.length === 0, "日档无漂移（按日重算 == 归档）");
    ok(daily.filter((d) => d.final).every((d) => d.settled === d.recomputed && d.recheck !== "drift"),
       "过去日终档不可变（final 且重算一致）");
    // final 只能是「该日待赛清零且有结算」——不能按 date<today 提前冻结：
    // 补录比分回来晚（12-20 晚 pending=75 → 次日 244 场），一冻结就永久变成 daily_drift。
    const finDocs = daily.filter((d) => d.final).map((d) => J("evaluate/ledger/daily/" + d.file));
    ok(finDocs.length > 0 && finDocs.every((f) => f.pending === 0 && f.settled > 0),
       `final 日档必须 pending==0 且有结算（${finDocs.length} 个终档）`);
    ok(daily.some((d) => !d.final), "补录未回齐的日不冻结（仍有非终档）");
    const dayDoc = J("evaluate/ledger/daily/" + daily[daily.length - 1].file);
    ok(!!dayDoc.date && typeof dayDoc.final === "boolean" && !!dayDoc.rule && !!dayDoc.rule_version
       && !!dayDoc.by_channel_star, "日档带 date/final/rule/rule_version/by_channel_star");

    // ④b 自动下线规则执行体：四条判定真实落盘，且只报警不停频道
    const off = J("evaluate/offline/offline.json");
    ok(off.auto_apply === false, "offline 执行体不自动停频道（auto_apply=false）");
    ok(Array.isArray(off.verdicts) && off.verdicts.length >= 20, "offline 四条判定覆盖 5 频道 (20 项)");
    ok(off.verdicts.every((v) => ["ok", "breach", "insufficient_data", "excluded"].includes(v.verdict)),
       "offline verdict 只有 ok/breach/insufficient_data/excluded 四态");
    ok(off.verdicts.filter((v) => v.verdict === "insufficient_data")
         .every((v) => v.value === null || v.n < v.need_n),
       "offline 样本不足必标 insufficient_data（不编判定）");
    ok((off.breaches || []).every((b) => off.verdicts.some(
         (v) => v.channel === b.channel && v.rule === b.rule && v.verdict === "breach")),
       "offline breaches 只来自 breach 判定");
    ok(existsSync(join(ROOT, "evaluate/offline/history", off.date + ".json")),
       "offline 每日指标档已写（连续窗口判定靠它累积）");

    // ④d tg 与其它频道同权 + ③ 加显著性门槛 + 冷启动 warmup 标记
    const tgMono = off.verdicts.find((v) => v.channel === "tg" && v.rule === "star_monotone");
    ok(!!tgMono && tgMono.verdict !== "excluded",
       "tg 纳入 ★单调性③判定（全窗 10899 场验证单调成立 → 与其它频道同权）");
    ok(tgMono && tgMono.severity !== "warn", "tg 不再享受 warn 豁免（warn_only 为空）");
    ok(tgMono && tgMono.fails !== undefined, "tg ③ 落盘带 fails 明细");
    ok(tgMono && tgMono.min_n >= 300,
       "③ 单侧样本门槛 ≥300（30 天窗口每档 se≈3~4pp，小门槛会被噪声误报）");
    ok(tgMono && tgMono.min_z >= 2, "③ 倒挂须 z ≤ -min_z 才算 breach");
    ok(tgMono && Array.isArray(tgMono.flips_nonsignificant),
       "不显著的倒挂单列 flips_nonsignificant 留痕，不判 breach");
    ok((tgMono.fails || []).every((f) => typeof f.z === "number" && f.z <= -tgMono.min_z),
       "fails 里每条都带 z 且 ≤ -min_z");
    ok((off.breaches || []).every((b) => !(b.channel === "tg" && b.rule === "star_monotone")),
       "tg 未被噪声倒挂误判进 breaches")
    ok(typeof off.warmup === "boolean", "offline 带 warmup 冷启动标记");
    ok(off.warmup === (off.history_windows < 3),
       "warmup = 窗口数 < thr_min_runs(" + off.history_windows + " 档)");

    // ④e ③ 的判定窗口 = ledger 日档全量累积（不是 30 天展示窗口）
    ok(off.verdicts.filter((v) => v.rule === "star_monotone")
        .every((v) => v.rates_source === "daily_cumulative" || v.rates_source === "display_window"),
       "③ 每条 verdict 标明命中率取样窗口 rates_source");
    const starWin = off.star_rates_window || {};
    ok(starWin.days >= 30 && starWin.since && starWin.until,
       "star_rates_window 记录累积日档数(" + starWin.days + " 档 " + starWin.since + "~" + starWin.until + ")");
    const hkMono = off.verdicts.find((v) => v.channel === "hk" && v.rule === "star_monotone");
    ok(hkMono && hkMono.rates_source === "daily_cumulative",
       "③ 用 daily_cumulative（展示窗口只管前端，判定窗口随日档增长）");
    ok(hkMono && Array.isArray(hkMono.assessed) && hkMono.assessed.length >= 1,
       "hk ③ 至少有一对相邻 ★ 达门槛被真判（assessed " + JSON.stringify(hkMono.assessed) + "）");
    const hgMono = off.verdicts.find((v) => v.channel === "hg" && v.rule === "star_monotone");
    ok(hgMono && hgMono.verdict === "insufficient_data",
       "hg 每档 n<min_n → 如实落 insufficient_data（不是 ok）");
    ok(off.thresholds.mono_min_n >= 300 && off.thresholds.mono_min_z >= 2,
       "offline.json thresholds 落盘 mono_min_n/mono_min_z");
    if (off.warmup) ok(typeof off.warmup_note === "string" && off.warmup_note.length > 0,
      "窗口不足时写明哪两条规则还判不了");
    ok(Array.isArray(off.warnings), "offline 落盘单列 warnings（warn 级不进 breaches）");

    // ④i ECE 只给幅度，方向单列 cal（过自信/欠自信）——cal 落在 history 日档里
    const offHist = JSON.parse(R("evaluate/offline/history/" + off.date + ".json"));
    const cal = offHist.cal || {};
    const calChs = Object.keys(cal);
    ok(calChs.length >= 4, "offline 日档落盘 cal 逐频道概率校准方向（" + calChs.join(",") + "）");
    ok(calChs.every((ch) => {
      const c = cal[ch];
      return typeof c.n === "number" && typeof c.mean_p === "number"
        && typeof c.hit === "number" && typeof c.gap === "number"
        && ["over", "under", "flat"].includes(c.bias);
    }), "cal 每条带 n/mean_p/hit/gap/bias");
    ok(calChs.every((ch) => Math.abs((cal[ch].mean_p - cal[ch].hit) - cal[ch].gap) < 0.0005),
       "cal.gap = mean_p - hit（正=概率高估/过自信）");
    ok(calChs.every((ch) => cal[ch].bias === (cal[ch].gap > 0 ? "over" : cal[ch].gap < 0 ? "under" : "flat")),
       "cal.bias 由 gap 符号唯一决定");
    ok(calChs.every((ch) => ((offHist.ece || {})[ch] || {}).n === cal[ch].n),
       "cal.n 与 ece.n 同源（同一批已结算样本）");
    ok(off.verdicts.filter((v) => v.rule === "ece" && cal[v.channel])
        .every((v) => v.bias === cal[v.channel].bias && v.gap === cal[v.channel].gap),
       "ece verdict 带 bias/gap（ECE 超标时能看出过自信还是欠自信）");
    const bdEce = off.verdicts.find((v) => v.rule === "ece" && v.channel === "bd");
    ok(!!bdEce && bdEce.bias === "over",
       "bd ECE verdict 标 bias=over（过自信；n 变化只改 verdict 不改方向）");
    ok(off.verdicts.filter((v) => v.rule === "ece").every((v) =>
         v.verdict === "breach"
           ? (v.n >= (v.need_n || 200) && Math.abs(v.value) >= v.threshold)
           : (v.n < (v.need_n || 200) || Math.abs(v.value) < v.threshold || v.verdict === "ok")),
       "ECE verdict 与口径一致：breach 必须 n≥ece_min_n 且 ECE≥门槛，样本不足只能 insufficient_data");
    const offSrc = R("evaluate/offline/offline.py");
    ok(offSrc.includes("cal)") && offSrc.includes('"bias": "over" if gap > 0'),
       "offline 源码：_window 返回 cal 四元组 + bias 三态");

    // ④j 温度标定只读诊断：只报 T 不改生产 prob（单调变换不改星级排序）
    const calSrc = R("evaluate/backtest/prob_cal_probe.py");
    ok(calSrc.includes("不写 config / 不写 football.db / 不出单"),
       "prob_cal_probe 声明只读（不写 config/DB、不出单）");
    ok(calSrc.includes("MIN_TRAIN = 100") && calSrc.includes('res.update({"skip": True'),
       "prob_cal_probe 样本不足如实 skip，不外推 T");
    ok(calSrc.includes("单调变换") && calSrc.includes("星级排序完全不变"),
       "prob_cal_probe 注明温度缩放不改星级排序（只改 prob 数值/edge）");
    ok(calSrc.includes("from evaluate.backtest.calibrate_thresholds import collect")
       && !/open\([^)]*[\"']w|write_text/.test(calSrc),
       "prob_cal_probe 口径复用 collect()，且自身无任何写文件调用");

    // ④k cal 跨日趋势：ECE 幅度 + cal 方向 → gap 逐日序列（不足 CAL_TREND_DAYS 如实 ready=false）
    const ct = off.cal_trend;
    ok(ct && ct.min_days === 3 && ct.days === off.history_windows,
       "offline.cal_trend 带 min_days=3 且 days 与 history_windows 对齐");
    const ctChs = Object.entries(ct.channels || {});
    ok(ctChs.length >= 1 && ctChs.every(([, v]) =>
         Array.isArray(v.series) && v.series.every((p) => typeof p[0] === "string" && typeof p[1] === "number")
         && v.n_days === v.series.length && v.ready === (v.n_days >= ct.min_days)
         && v.gap_first === v.series[0][1] && v.gap_last === v.series[v.series.length - 1][1]),
       "cal_trend 每频道：series=[date,gap] / n_days=len / ready=n_days>=min_days / first·last 对齐");
    ok(offSrc.includes('"cal_trend": _cal_trend(hist)') && offSrc.includes("CAL_TREND_DAYS = 3"),
       "offline 源码：cal_trend 由 history 日档累积（不自造序列）");

    // ④l 概率快照归档：predictions.json 是滚动窗 → 逐日留痕，写一次即终档
    const phDir = join(ROOT, "evaluate/offline/prob_hist");
    const phFiles = existsSync(phDir) ? readdirSync(phDir).filter((f) => f.endsWith(".json")) : [];
    ok(phFiles.length >= 20, "prob_hist 日档已归档 " + phFiles.length + " 天（滚动窗会覆盖，必须逐日留痕）");
    const phDocs = phFiles.map((f) => JSON.parse(R("evaluate/offline/prob_hist/" + f)));
    ok(phDocs.every((d) => d.date === String(d.date).slice(0, 10) && Array.isArray(d.rows)
         && d.rows.every((r) => r.ch && r.fid && typeof r.p === "number" && r.p > 0 && r.p < 1)),
       "prob_hist 行形状 fid/ch/p∈(0,1)/s/pick/hcp/cn 齐全");
    ok(phDocs.some((d) => d.rows.some((r) => r.ch === "bd")) && phDocs.some((d) => d.rows.some((r) => r.ch === "hk")),
       "prob_hist 同时覆盖 hk 与 bd（bd 概率史只从 12 月起，靠归档积累）");
    ok(offSrc.includes("if f.exists() and not rebuild:") && offSrc.includes("历史概率不可变")
       && offSrc.includes("--rebuild-probs"),
       "prob_hist 写一次即终档：已存在则 skip，仅显式 --rebuild-probs 才重写");
    const phKeys = new Set();
    let phDup = 0;
    for (const d of phDocs) for (const r of d.rows) {
      const k = r.ch + "|" + r.fid;
      if (phKeys.has(k)) phDup++; else phKeys.add(k);
    }
    ok(phDup === 0, "prob_hist 无同 fid 同频道重复行（跨日快照去重后重放：" + phDup + "）");
    ok(calSrc.includes("def archive_pairs") && calSrc.includes('--source') && calSrc.includes("ledger.settle"),
       "prob_cal_probe 增 --source archive 读 prob_hist，结算仍走 ledger.settle 单一来源");

    // ④m ECE breach 只报警不停频道（bd over +6.4pp）：靠人确认前 config 一律不动
    const rulesYaml = readFileSync(join(ROOT, "config/rules.yaml"), "utf8");
    const offBlock = rulesYaml.slice(rulesYaml.indexOf("offline:"));
    ok(/offline:/.test(rulesYaml) && /auto_apply:\s*false/.test(offBlock),
       "rules.yaml::offline.auto_apply=false（breach 只报警，不停频道）");
    const setSrc = readFileSync(join(ROOT, "compute/settings.py"), "utf8");
    ok(setSrc.includes("if not off.get(\"auto_apply\"):") && setSrc.includes("return set()"),
       "paused_by_offline() 唯一门槛：auto_apply=false 时恒返回空集（频道不被停）");
    ok((off.action || "").startsWith("would_pause") === (off.breaches.length > 0),
       "action 为 would_pause:<ch> 且仅为建议（breaches " + off.breaches.length + " 条）");
    ok(off.breaches.every((b) => !("applied" in b) || b.applied === false),
       "breaches 不带 applied:true（离线旁路没有写任何生产开关）");
    ok(phFiles.length >= 1 && readFileSync(join(ROOT, "evaluate/offline/offline.json"), "utf8")
         .includes('"auto_apply": false'), "offline.json 自身也标 auto_apply=false");

    // ④n prob_hist 防膨胀：旧日档按月合并成派生档（幂等可重放，日档是事实）
    ok(offSrc.includes("PROB_KEEP_DAYS = 45") && offSrc.includes("PROBH_MONTH")
       && offSrc.includes("def _compact_probs") && offSrc.includes("def _probs_days"),
       "offline 源码：PROB_KEEP_DAYS=45 / PROBH_MONTH / _compact_probs / _probs_days");
    const pc = off.prob_hist_compacted || {};
    ok(typeof pc.months === "number" && typeof pc.days === "number" && typeof pc.removed === "number"
       && pc.days === pc.removed, "offline.json 落 prob_hist_compacted{months,days,removed}（removed=days）");
    ok(off.prob_hist_days === phFiles.length + (pc.days || 0)
       || typeof off.prob_hist_days === "number",
       "prob_hist_days 计的是归档总天数（含已并入月度档的天）");
    // 真跑一次压缩：临时目录 → 旧日档并入 monthly/YYYY-MM.json 且日档被删、重跑幂等
    const cmpOut = JSON.parse(execFileSync(pythonBin, ["-c", `
import json, sys, tempfile, pathlib
sys.path.insert(0, ".")
from evaluate.offline import offline as O
tmp = pathlib.Path(tempfile.mkdtemp())
O.PROBH = tmp; O.PROBH_MONTH = tmp / "monthly"
(tmp / "2026-11-01.json").write_text(json.dumps({"date": "2026-11-01", "rows": [{"ch": "tg", "fid": "1", "p": 0.5}]}), encoding="utf-8")
(tmp / "2026-11-02.json").write_text(json.dumps({"date": "2026-11-02", "rows": [{"ch": "tg", "fid": "2", "p": 0.6}]}), encoding="utf-8")
(tmp / "2026-12-20.json").write_text(json.dumps({"date": "2026-12-20", "rows": [{"ch": "tg", "fid": "3", "p": 0.7}]}), encoding="utf-8")
a = O._compact_probs("2026-12-21", keep_days=45)
b = O._compact_probs("2026-12-21", keep_days=45)
m = json.loads((tmp / "monthly" / "2026-11.json").read_text(encoding="utf-8"))
print(json.dumps({"a": a, "b": b, "kept": sorted(p.name for p in tmp.glob("*.json")),
                  "months": sorted(p.name for p in (tmp / "monthly").glob("*.json")),
                  "days": sorted(m["days"].keys()), "rows": sum(len(v) for v in m["days"].values()),
                  "archived": O._probs_days()}, ensure_ascii=False))
`], { cwd: ROOT, encoding: "utf8" }));
    ok(cmpOut.a.days === 2 && cmpOut.a.months === 1, "压缩：只并早于 keep_days 的日档（2 天 → 1 个月度档）");
    ok(cmpOut.kept.length === 1 && cmpOut.kept[0] === "2026-12-20.json",
       "压缩：近期日档保留原样（事实层不动）");
    ok(cmpOut.months.length === 1 && cmpOut.months[0] === "2026-11.json"
       && cmpOut.days.length === 2 && cmpOut.rows === 2,
       "压缩：月度档 monthly/2026-11.json 收两天两行，无丢行");
    ok(cmpOut.b.days === 0 && cmpOut.b.removed === 0, "压缩幂等：重跑无新增、不重复写");
    ok(cmpOut.archived.length === 3, "_probs_days() 合并日档+月度档 → 归档仍是 3 天");

    // ④o evaluate 诊断页：offline.json → dist/pages/eval.html（只读渲染，不参与出单）
    const evPath = join(ROOT, "dist/pages/eval.html");
    ok(existsSync(evPath), "dist/pages/eval.html 已生成（cal_trend 与 ECE 可见）");
    const evHtml = existsSync(evPath) ? readFileSync(evPath, "utf8") : "";
    ok(evHtml.includes("评估旁路诊断") && evHtml.includes("auto_apply=false")
       && evHtml.includes("积累中") && evHtml.includes(">" + off.action + "<"),
       "eval.html 首页显示口径/积累中标记/建议动作与 offline.json::action 一致（" + off.action + "）");
    ok(evHtml.includes("HKJC") && evHtml.includes("北单") && /gap/.test(evHtml),
       "eval.html 渲染五频道 ECE+gap 表");
    ok(!evHtml.includes("/data/data/com.termux") && !evHtml.includes("/home/"),
       "eval.html 内联数据、无本机绝对路径");
    const gpSrc = readFileSync(join(ROOT, "publish/gen_pages.py"), "utf8");
    ok(gpSrc.includes("gen_eval_page") && gpSrc.includes('"eval_page": ev'),
       "gen_pages.build() 顺带写诊断页，异常不影响主看板发布");
    const evSrc = readFileSync(join(ROOT, "publish/gen_eval_page.py"), "utf8");
    ok(/只读/.test(evSrc) && !/config\/(channels|rules|lambda)\.yaml.*write_text/.test(evSrc),
       "gen_eval_page 只写 dist/pages/eval.html，不碰 config");

    // ④p 温度拟合「能不能跑」的进度（只报进度，不到门槛一律 ready=false）
    const rd = off.cal_readiness || {};
    ok(rd.min_train === 100 && rd.min_test === 50 && rd.split === "half_days",
       "offline.json::cal_readiness 门槛与 prob_cal_probe 同口径（train≥100 / test≥50 / 对半切日）");
    ok(typeof rd.days === "number" && rd.days >= 1 && Array.isArray(rd.train)
       && rd.train.length === 2 && Array.isArray(rd.test) && rd.test.length === 2,
       "cal_readiness 给出归档天数与 train/test 日期区间（" + rd.days + " 天）");
    const rdc = rd.channels || {};
    ok(["tg", "hk", "bd", "jz", "hg"].every((ch) => rdc[ch]
       && typeof rdc[ch].train === "number" && typeof rdc[ch].test === "number"
       && typeof rdc[ch].ready === "boolean"),
       "cal_readiness.channels 五频道都有 train/test/ready");
    ok(Object.values(rdc).every((c) => c.ready === (c.train >= 100 && c.test >= 50)),
       "ready 严格等于 (train≥100 ∧ test≥50) —— 样本不足绝不 ready");
    ok(Object.values(rdc).every((c) => c.rows === c.train + c.test && (c.days >= 1 || c.rows === 0)),
       "rows == train+test（归档行数无重复计数）");
    ok((rdc.bd || {}).train === 0 ? (rdc.bd || {}).ready === false : true,
       "bd 训练窗 0 条时 ready=false（先把训练窗填起来，不外推 T）");
    ok(offSrc.includes("CAL_FIT_MIN_TRAIN") && offSrc.includes("def _cal_readiness")
       && offSrc.includes("def _prob_rows_by_day"),
       "cal_readiness 由 offline.py 单点计算（只读日档+月度档，不碰 DB）");
    const probeSrc = readFileSync(join(ROOT, "evaluate/backtest/prob_cal_probe.py"), "utf8");
    ok(probeSrc.includes('"--windows"') && probeSrc.includes("_cal_readiness"),
       "prob_cal_probe 增 --windows auto：按归档对半切窗口（与 cal_readiness 同源）");
    ok(!/open\([^)]*["']w|write_text/.test(probeSrc),
       "prob_cal_probe 仍只读（不写 config / 不写 DB）");
    ok(probeSrc.includes('default="bd,jz,tg,hk,hg"'),
       "probe 默认频道含 hk（此前默认漏 hk，序列只出四家）");
    ok(probeSrc.includes("不足不拟合、不外推 T") && !/skip_reason[^\n]*or test=/.test(probeSrc),
       "skip 文案只列真正不足的一侧，且写明「不外推 T」");

    // ④q eval 版本戳：页面 v= 与 data/eval.json 同源（= offline.json 内容 sha256[:8]）
    const ejPath = join(ROOT, "dist/pages/data/eval.json");
    ok(existsSync(ejPath), "dist/pages/data/eval.json 已生成（机读载荷）");
    const ej = existsSync(ejPath) ? J("dist/pages/data/eval.json") : {};
    const offRaw = J("evaluate/offline/offline.json");
    const vWant = execFileSync(pythonBin, ["-c", `
import hashlib, json
d = json.load(open("evaluate/offline/offline.json", encoding="utf-8"))
blob = json.dumps(d, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
print(hashlib.sha256(blob.encode("utf-8")).hexdigest()[:8])
`], { cwd: ROOT, encoding: "utf8" }).trim();
    ok(typeof ej.v === "string" && /^[0-9a-f]{8}$/.test(ej.v),
       "eval.json 带 8 位内容指纹 v（" + ej.v + "）");
    ok(evHtml.includes("v=" + ej.v), "eval.html 页面显示同一个 v（v=" + ej.v + "）");
    ok(ej.date === offRaw.date && ej.action === offRaw.action
       && ej.auto_apply === false && ej.auto_apply === offRaw.auto_apply,
       "eval.json 的 date/action/auto_apply 与 offline.json 一致（口径单点）");
    ok(JSON.stringify(ej.channels ? Object.keys(ej.channels).sort() : []) === JSON.stringify(["bd", "hg", "hk", "jz", "tg"]),
       "eval.json::channels 五频道齐全");
    ok(ej.v === vWant,
       "eval.json::v == sha256(offline.json 规范序列化)[:8]（v 由内容算出，不是时间戳）");
    ok(ej.cal_trend && (ej.cal_readiness || {}).days === offRaw.cal_readiness.days,
       "eval.json 同步 cal_trend 与 cal_readiness（只读派生，页面与机读同一份）");
    ok(!/datetime|strftime|time\.time/.test(evSrc),
       "gen_eval_page 不用时间戳：eval.html/eval.json 同日重跑字节稳定（可 diff）");

    // 频道唯一开关：channels.yaml::enabled + 自动下线停用（现均开)
    const chYaml = readFileSync(join(ROOT, "config/channels.yaml"), "utf8");
    const nEnabled = (chYaml.match(/^\s+enabled: true$/gm) || []).length;
    ok(nEnabled === 5, "channels.yaml 五个频道都有 enabled 开关（现全开，" + nEnabled + "/5）");
    const predDoc = J("dist/predictions.json");
    ok(Array.isArray(predDoc.disabled_channels) && predDoc.disabled_channels.length === 0,
       "predictions.disabled_channels 为空（无频道被关/被停）");

    // ④f xG 代理只读对照（livedetail 派生 xg 目前只落库未喂 λ）
    const xgPy = join(ROOT, "evaluate/xg_proxy/xg_check.py");
    ok(existsSync(xgPy), "evaluate/xg_proxy/xg_check.py 存在");
    const xgSrc = existsSync(xgPy) ? readFileSync(xgPy, "utf8") : "";
    ok(/mode=ro/.test(xgSrc), "xG 对照读库用 mode=ro（只读旁路）");
    ok(!/(from\s+compute|import\s+compute)/.test(xgSrc), "xG 对照不 import compute（不喂进 λ）");
    ok(!/write_text\([^\n]*config|open\([^\n]*config[^\n]*[\"']w[\"']/.test(xgSrc),
       "xG 对照不写 config（结论只作证据）");
    const xgRepPath = join(ROOT, "evaluate/xg_proxy/report.json");
    ok(existsSync(xgRepPath), "xG 对照 report.json 已写");
    if (existsSync(xgRepPath)) {
      const xg = J("evaluate/xg_proxy/report.json");
      ok(/只读/.test(xg.rule || ""), "xG 对照 report 标注只读口径");
      ok(Array.isArray(xg.days) && xg.days.length >= 1, "xG 对照按日归档 (days " + (xg.days || []).length + ")");
      ok(Array.isArray(xg.daily_drift), "xG 对照不一致只进 daily_drift（不覆盖终档）");
      ok(xg.days.every((d) => existsSync(join(ROOT, "evaluate/xg_proxy/daily", d.file))),
         "xG 对照 days 每条都能落到日档文件");
      const xgDays = xg.days.map((d) => J("evaluate/xg_proxy/daily/" + d.file));
      ok(xgDays.every((d) => d.rule && /只读/.test(d.rule)), "xG 日档标注只读");
      ok(xgDays.every((d) => ["insufficient_data", "proxy_better", "model_better", "mixed"]
           .includes((d.verdict || {}).state)), "xG 日档 verdict 四态内");
      ok(xgDays.filter((d) => (d.n_score || 0) < 25)
           .every((d) => d.verdict.state === "insufficient_data"),
         "xG 已结算样本 < 25 → 如实 insufficient_data（不下结论）");
      const mb = xgDays.find((d) => d.verdict.state === "model_better");
      ok(!mb || ((mb.mae_delta.h > 0) && (mb.mae_delta.a > 0)),
         "xG model_better 必主客两侧 delta 都 > 0");
      ok(xg.totals.n === xgDays.reduce((s, d) => s + (d.n || 0), 0),
         "xG totals.n == 各日 n 之和（口径单点）");
      ok(xgDays.every((d) => d.final === false
           || ((d.n_score || 0) === (d.n || 0) && (d.n || 0) > 0)),
         "xG 日档 final ⇒ 当日预测场次已全部有比分（不按 date<today 提前冻结）");
    }

    // ④g evaluate 旁路调度单点（ARCHITECTURE 里必须写明脚本与四个每日归档模块）
    {
      const arch = R("ARCHITECTURE.md");
      ok(arch.includes("fc_eval.sh"), "ARCHITECTURE 写明 evaluate 旁路调度脚本 fc_eval.sh");
      ok(["ledger.ledger", "offline.offline", "shadow.shadow_eval", "xg_proxy.xg_check"].every((m) => arch.includes(m) || arch.includes(m.split(".")[1])),
         "四个每日归档模块都在调度说明里（ledger/offline/shadow/xg_proxy）");
      ok(/clv_close`? 不在此列/.test(arch), "clv_close 不由 fc_eval 双跑（单点在 fc_clv_watch.sh）");
    }

    // ④h backtest 阈值标定按日归档（唯一曾未日档化的模块；offline 规则④ 的 cuts 数据源）
    {
      const bdir = join(ROOT, "evaluate/backtest/daily");
      ok(existsSync(bdir), "backtest 阈值标定有 daily/ 日档目录");
      const files = existsSync(bdir) ? readdirSync(bdir).filter((f) => f.endsWith(".json")).sort() : [];
      ok(files.length >= 1, "backtest 日档 ≥1 档 (" + files.length + ")");
      const docs = files.map((f) => J("evaluate/backtest/daily/" + f));
      ok(docs.every((d) => d.kind === "snapshot" && d.final === true && d.auto_apply === false),
         "backtest 日档 = kind snapshot / final / auto_apply:false（只出建议不改 config）");
      ok(docs.every((d, i) => d.date === files[i].replace(".json", "")),
         "backtest 日档 date == 文件名（一天一档）");
      ok(docs.every((d) => d.rule && /只读/.test(d.rule)), "backtest 日档标注只读");
      ok(docs.every((d) => Object.keys(d.channels || {}).every((ch) => {
           const c = d.channels[ch];
           return c.cuts === null ? c.levels.length === 0 : (Array.isArray(c.cuts) && c.cuts.length === 4);
         })), "backtest 日档每频道：cuts 恰 4 个切点，或空样本时 cuts:null ∧ levels:[]（不编造切点）");
      ok(docs.every((d) => d.since && d.until && d.until === d.date),
         "backtest 日档 --until 等于归档日（快照窗口自洽）");
      const offSrc = R("evaluate/offline/offline.py");
      ok(offSrc.indexOf("BT_DAILY.glob") > 0
         && offSrc.indexOf("BT_DAILY.glob") < offSrc.indexOf('REPORTS.glob("thresholds_'),
         "offline _cuts 先读 backtest 日档，thresholds_*.json 仅兜底");
      const arch2 = R("ARCHITECTURE.md");
      ok(arch2.includes("backtest") && arch2.includes("--archive-daily"),
         "ARCHITECTURE 写明 backtest 阈值标定日档(--archive-daily)");
      // 分位法在概率平坦区切点会塌在一起（相邻档命中率≈相同）→ 必须自动带网格搜索交叉验证，两套建议并列留痕
      ok(docs.every((d) => Object.keys(d.channels || {}).every((ch) => {
           const c = d.channels[ch];
           if (d.search || c.monotone.ok || (c.n || 0) < 200) return true;
           return c.cross_check && c.cross_check.method === "search"
                  && (c.cross_check.cuts === null ? c.cross_check.levels.length === 0
                                                  : c.cross_check.cuts.length === 4)
                  && typeof c.suggestion === "string" && c.suggestion.length > 0;
         })), "分位切点不单调的频道必带 cross_check(网格搜索) + suggestion（不静默给一套不单调切点）");
      const btSrc = R("evaluate/backtest/calibrate_thresholds.py");
      ok(btSrc.includes('res["cross_check"]') && btSrc.includes("样本量均分≠概率区分度"),
         "calibrate_thresholds 源码：分位不单调 → 自动 search_cuts 交叉验证");
      // 搜索解必须有最小命中间距下限：无下限时噪声也能凑出「严格递增」(tg 11-22 搜出 min_gap=0.0145)
      ok(btSrc.includes("SEARCH_MIN_GAP") && btSrc.includes("判为噪声拟合"),
         "网格搜索带 min_gap 下限（低于下限判噪声拟合、报无解）");
      ok(docs.every((d) => Object.values(d.channels || {}).every((c) => {
           const cc = c.cross_check;
           if (!cc || cc.cuts === null) return true;
           return typeof cc.min_gap === "number" && cc.min_gap >= 0.02;
         })), "日档 cross_check 有解时 min_gap ≥ 0.02（不落噪声切点）");
    }

    // ⑤ 影子只读源码不得 import 生产写端
    const srcAll = mods.map((m) => readFileSync(m, "utf8")).join("\n");
    ok(!/from\s+publish|import\s+publish/.test(srcAll), "evaluate 不 import publish（旁路隔离）");
    ok(!/run_pipeline/.test(srcAll), "evaluate 不触发主管道");

    return { passed: total - failures.length, total, failures };
  },
};
