# ARCHITECTURE — football-core

一条链：`ingest → compute → publish`，`evaluate` 旁路只读。

evaluate 旁路调度（与生产链物理隔离）：`~/.hermes/scripts/fc_eval.sh`（Hermes cron `60ad050dc3bc` 每日 18:10，生产链 13:20/17:20 之后）= ledger 日档 → backtest 阈值标定日档（calibrate_thresholds --archive-daily，约 4 分钟：三频道各跑一遍生产 predict_fact）→ offline 规则判定 → shadow 影子双跑日档 → xg_proxy xG 代理对照，除标定外各约 0~4s，日志 `~/fc_eval.log`、静默不推送。`clv_close` 不在此列——已由 `fc_clv_watch.sh`（每 20 分钟 `7,27,47`）调度，单点不双跑。该脚本只读：不改生产配置、不出单、不改判定。

本文件是**可照着改**的规范：字段、续跑语义、口径现值、下线清单、验收门槛。

---

## 0. 决策原则

1. **事实层不可变，派生层可重放**：任何"权威"只允许有一个写入方；看板 / JSON / HTML 全部由 manifest 重放得到。
2. **口径只有一处**：λ 与星级都从版本化 `config/*.yaml` 读，禁止各频道各算一份。
3. **评估与生产物理隔离**：`evaluate/shadow/` 只读；`fit_temperature.py` / `calibrate_thresholds.py` 只输出**建议值**到 `reports/*.json`，**不自动改** `config/`。
4. **收敛只留复活条件，不留并行分支**：下线的东西写 `deprecated + 复活条件`，不留在代码路径里当兼容层。

## 1. 骨架与落地状态

```
football-core/
├── ingest/                 ✅ 多源 → 逐日快照 → 对齐 → 主库（10,815 场 / 156 天，含在售日；基线窗口 ≤D-1 = 10,747 场）
│   ├── sources/            ✅ titan007 欧赔 + odds500 亚盘 + HKJC(hk) + 北单(bd) + livedetail(伤停/阵容+xG代理) + zqdc(赛程/期号/竞彩号/比分+平博欧赔) + wc500(历史日: 500完场页/平均欧赔/亚盘众数) + jcpage(竞彩销售页全量编号+页内SPF欧赔+竞彩让球盘, `sid==facts.fid`) 真联网；overpage(titan完场页) 降级兜底；deprecated: nowscore(从未实现) / legacy_bridge(只作存量历史)
│   ├── derived/livedetail/ 派生层（可重放）阵容+xG 快照，append-only，事实层不动
│   ├── snapshots/          ✅ matches_YYYYMMDD.json（不可变，拒覆写）
│   ├── align/              ✅ normalize(联赛中文/AH 合并/符号归正) + dedup(双键去重) + form(近5场 gd/pts 内算)
│   └── football.db         ✅ 唯一建模读源（run_meta / facts / predictions）
├── compute/
│   ├── manifest.py         ✅ manifest 与 stage_done 的唯一写入方
│   ├── engine/             ✅ src/{config,dewater,poisson,lambda,stars,predict}.mjs + build.mjs → dist/engine.final.js（19,744B，纯 JS 数学核，不含 LGBM）
│   └── predict/            ✅ dewater → lambda_solver(Newton) → poisson → stars → channels → parlay → pipeline；+ `lgbm.py`（LGBM v11 推理，只读旁路，产物 `dist/lgbm.json`）
├── models/                 ✅ lgbm_v11.json（旧仓 `data/cache/lgbm_model.json` 只读副本，v11/39 特征/120 树×3/lr 0.05；sha256 锁定于 `publish/fixtures/lgbm_golden.json`）
├── config/                 ✅ lambda.yaml(v2.0.0) / rules.yaml(v3.40.0) / channels.yaml(v1.0.1)（带 version + sha256）
├── publish/                ✅ gen_real.py(--check) / gen_v2.py(v2 同构导出) / gen_pages.py + deploy_pages.py(Pages 出口, 前端静态资源在 assets/) / run_tests.mjs / test_{engine_parity,math,config,sources,hkjc,beidan,livedetail,publish,evaluate,zqdc,livedetail,thresholds,v2,wc500,jcpage,lgbm,pages}.mjs（16 文件 1581 项）/ gen_baseline.py / baseline/frozen.json
├── evaluate/
│   ├── backtest/           ✅ calibration / fit_temperature / calibrate_thresholds（+ `--archive-daily` → daily/<date>.json 当日标定快照，一天一档只写一次；offline 规则④「cuts 跨窗极差」的数据源）
│   ├── ledger/ clv_close/ clv_snapshot/   ✅ ledger.py / clv_close.py / clv_snapshot.py
│   └── shadow/             ✅ shadow_eval.py（只读，report.json 带 auto_apply: false）
├── run_pipeline.py         ✅ 三阶段调度器（flock + stage_done + anomalies）
└── manifest.json           ✅ 由调度器写，一次 run 一份
```

## 2. 单一权威定义

| 文件 | 唯一角色 | 写入方 | 约束 |
|---|---|---|---|
| `ingest/snapshots/*.json` | 不可变事实 | `ingest` | 追加，永不覆写（`--force` 才 superseded 并记 INDEX） |
| `ingest/football.db` | 建模读源 | `ingest` | 重建；`compute` 只读 |
| `manifest.json` | 本次链路身份 | 调度器 `run_pipeline.py` | 每 run 写一次，阶段只能 append |
| `dist/*.json` | 派生 | `publish` | 可重放，不得被别的脚本当输入读 |

旧仓 `results.json`(38MB) / `data.js` / 7 天窗合并主数据 一律降级为 publish 产物。

## 3. 三阶段管道 + 续跑

```
ingest ──▶ compute ──▶ publish
  ↑           ↑           ↑
水位戳    config版本    幂等校验
              └── evaluate（旁路只读，永不阻塞主链）
```

```bash
python3 run_pipeline.py --since 2026-12-10 --until 2026-12-17            # 全链
python3 run_pipeline.py --since 2026-12-10 --until 2026-12-17 --source net   # 日更：ingest 走真联网
python3 -m ingest.build_snapshot --since 2026-12-14 --until 2026-12-18 --enrich --force  # 一次性补齐 markets.hk/jz（非确定性，仅补在售窗口）
python3 run_pipeline.py --since 2026-12-10 --until 2026-12-17 --resume   # 从水位续跑
python3 run_pipeline.py ... --verify                                     # publish 复算 sha
python3 run_pipeline.py ... --from compute                               # 指定起始阶段
python3 publish/gen_real.py --check                                      # publish 幂等校验（逐字节）
python3 publish/gen_baseline.py && node publish/run_tests.mjs            # 重冻基线 + 跑测试
node publish/run_tests.mjs                                               # 实跑结果：16 文件 / 1581-1581 通过
python3 publish/gen_v2.py                                                # v2 同构导出 dist/product/v2.json（旧看板字段）
python3 publish/gen_pages.py [--check]                                   # Pages 出口 dist/pages/（前端 assets + data/{v2,v2_boot,v2_stamp}.json）
python3 publish/deploy_pages.py [--push]                                 # 干跑 / 推 gh-pages（建站产物分支，整站 force 替换）
```

续跑语义（已实现，`compute/manifest.py`）：

⚠️ `--from compute`（或任何跳过 ingest 的跑法）会让 `cards.json` 的 provenance 与
ledger 的水位戳为空 —— 水位戳只由 ingest 阶段写。跳过 ingest 后
`publish_guard`/`evaluate_guard` 各挂 1 项（「每张卡 provenance 五项齐全」、「ledger 带水位戳」）。
验收前请跑完整链（`run_pipeline.py --since ... --until ...`）。

v2 同构导出（`publish/gen_v2.py` → `dist/product/v2.json`，已挂进 gen_real 的 publish 阶段）：

- 字段与旧看板 `docs/data/v2.json` 同名同义（顶层 id/d/t/sd/lg/h/a/sc/bn/jn/od/ah/lam/dist/
  pred/pp/warn/watch/hit/src + 频道 hk/tg/hg/bd/jz）。
- **只读** `dist/predictions.json`，不读 DB、不重算概率与星级（`test_v2` 源码契约守着）；
  展示字段由 compute 侧写进 `row.display`，`dist` 8 档由 engine 侧 `poisson.dist8` 给。
- 新仓没有的口径一律 `null`（`imp` / `cns` / `alt_adj` / `lg` / `dp` / `wraw` / `up`），不伪造。
- 缺盘口的频道整条不输出（不是 0 分假记录）：当前 `jz` 覆盖率 0 —— 竞彩让球盘
  `markets.jz` 已接入（`odds500.attach_ah` 取 `data-rangqiu` 取负翻转），但只当日/在售，
  且 `facts.ids.jingcai_no` 大面积空、500 的 fid ≠ titan fid → 对齐失效，需补编号/队名对齐。
- 它还不是看板的线上数据源：旧仓 `docs/data/v2.json` 未被动，切线上要等 3 交易日影子双跑。

```text
stage_ok(m, stage):
    rec  = m.stages[stage]
    mark = state/<stage>.stage_done.json
    return rec.status == "done"
       and mark.run_id == m.run_id
       and all(product(p).sha256 == rec.product.sha256 for p in rec.products)

main(--resume):
    m = load(manifest.json) or new_run(since, until, channels)
    for st in [ingest, compute, publish][from:]:
        if resume and st != "publish" and stage_ok(m, st): continue   # 跳过
        stage_start(m, st)
        try: run_stage(st); stage_done(m, st, products, watermark)
        except e: m.stages[st] = {status: "failed", error}; save(); return 1
```

- 阶段级 `flock(LOCK_NB)` 于 `state/pipeline.lock`，抢不到锁立刻退出 rc=3（不排队不阻塞 cron）。
- 异常一律进 `manifest.anomalies[]`（snapshot 拒覆写、`gen_real` 缺失、重放不逐字节一致等），进回测报告，不静默。
- 调度收敛目标：12:10 / 16:10 双发 + 每 20 分钟 CLV → 一个调度器；`@reboot` 只留一个。

## 4. manifest.json 字段规范

```jsonc
{
  "run_id": "20261217T174502_2026-12-10_2026-12-17_a1b2c3",  // 时间戳_窗口_config哈希，可复算
  "created_at": "2026-12-17 17:45:02",
  "updated_at": "…",
  "window": {"since": "2026-12-10", "until": "2026-12-17"},   // 含首尾
  "channels": ["hk","tg","hg","bd","jz"],
  "watermarks": {"ingest": "2026-12-17 08:00:00", "compute": "…"},
  "config": {
    "lambda.yaml":   {"version": "1.0.0", "sha256": "…"},
    "rules.yaml":    {"version": "1.1.0", "sha256": "…"},
    "channels.yaml": {"version": "…",    "sha256": "…"}
  },
  "versions": {"rule_version": "1.1.0", "lambda_version": "1.0.0",
               "channels_version": "…", "engine_version": "none"},
  "stages": {
    "ingest":  {"status": "done", "finished_at": "…", "watermark": "…",
                "products": [{"path": "ingest/football.db", "exists": true,
                              "bytes": 3407872, "sha256": "…16位"}],
                "counts": {"in_window": 0, "after_dedup": 0, "dropped_dups": 0, "dates": 0},
                "market_coverage": {"1x2": 0, "ah": 0, "bd": 0, "jz": 0}},
    "compute":  {"status": "done", "n_facts": 0, "legs_ok": 0, "products": […]},
    "publish":  {"status": "done", "idempotent": true, "products": […]}
  },
  "anomalies": [{"stage": "publish", "kind": "gen_real_missing",
                 "detail": "…", "at": "…"}]
}
```

规则：`status ∈ pending|running|done|failed`；`products[].sha256` 是续跑判断的唯一依据；`anomalies` 只增不减。

## 5. 口径统一（现值）

### λ — `config/lambda.yaml` v2.0.0

```yaml
lambda:
  method: newton_inverse    # 替代 kh = 0.75 + 0.50*q  /  λ = 1.40k, 1.15k
  params: [lh, la]
  iters: 60
  tol: 1.0e-9
  total_goals:
    source: [over_under, total_goals_sp, fallback]   # λΣ 由盘口定
    fallback_scale: 1.10                             # 无盘口才兜底
```
```yaml
legacy:                      # 只供 diff 回放，不进生产
  enabled: false
  formula: "k = 0.75 + 0.50*q ; lh = 1.40*k ; la = 1.15*k"
```
old 4 处 `kh=0.75+0.5q`、`sgf` 线性映射、v3.39 λ 一律标 deprecated（只供回放，`enabled: false`）。

### 星级 — `config/rules.yaml` v3.40.0

```yaml
cal_t: {hk: 1.5, hg: 4.0, jz: 0.75, tg: 1.2, bd: null}
stars:
  hk: {type: at_least,      table: [[.638,5],[.550,4],[.518,3],[.423,2]], floor: 1}
  tg: {type: at_least_cov,  table: [[.670,5],[.650,4],[.630,3],[.620,2]], floor: 1}
  jz: {type: at_least,      table: [[.726,5],[.679,4],[.648,3],[.613,2]], floor: 1}
  hg: {type: at_least,      table: [[.522,5],[.515,4],[.510,3],[.505,2]], floor: 1}
  bd: {type: quantile, quantiles: [.85,.775,.30,.05], fallback_cuts: [.577,.542,.426,.380], floor: 1}
parlay:
  rule_version: "3.40.0"
  min_star_leg: 0            # 待影子验证后再定 4（旧仓 MIN_STAR=0，改它必须过评估）
  min_p: {jz: .56, bd: .55, hg: .580, hk: .560}
  exclude: [star0_watch, gap_watch, deep_handicap_watch, low_priority]
  same_match: keep_value
  exclude_no_edge: true      # edge: none 的频道（当前 hg）不入串关
```

实测（2026-07-12~12-17 已完赛，`evaluate/backtest/calibration.py`）：
hk ★1 40.4 / ★2 52.7 / ★3 62.3 / ★4 71.8 / ★5 83.7（严格单调）；
tg ★1 62.0 / ★2 66.4 / ★3 67.8 / ★4 68.6 / ★5 70.7（覆盖概率压缩在 0.59~0.70，信噪比本身低）；
hg 温度 T=4.0 时 logloss ≈ 0.6931（≈硬币）→ `channels.yaml` 标 `edge: none`，只做参考位。

硬护栏（保留）：观望锁 ★0 独立桶不混入 ★1、深盘 ≥1.5 球观望、概率地板 `p_floor`、`min_p` 门槛、`min_star`。
**改温度必须成组改**：`cal_t` + 阈值表 + `p_floor` + `min_p`。

### 场次口径（唯一，2026-12-18 定）

| 数字 | 定义 | 现值 | 用途 |
|---|---|---|---|
| **事实层场次** | `football.db::facts` 条数（`date` = 比赛日 `match_time[:10]`，`fid` 唯一） | **10,815**（156 天，含在售日） | **唯一权威**，对外说「多少场」只报这个 |
| **基线窗口场次** | 事实层 · 比赛日截至 **D-1**（不含在售日，赔率还在动会让基线每天漂） | **10,747**（2026-07-12~12-17） | `publish/baseline/frozen.json::n_facts`，门槛 2/3 的样本 |
| 输入水位 `total_matches` | 旧仓 `results.json` 行数（含跨日/重复口径） | 10,820 | 只是 `manifest.watermarks.ingest` 的**水位戳**，不代表新仓场次 |
| `v2.meta.count` | 导出窗口内场次 | 157（12-15~12-19） | 看板只画这么多，跨窗不可比 |

- `publish/gen_baseline.py` 的窗口**不再写死**：默认取 `min(facts.date) ~ min(max(facts.date), 昨天)`；显式 `--since/--until` 才覆盖。改口径前先看这张表。
- 重冻结果（2026-12-18）：`n_facts 10,747 / n_engine_ok 10,747 / sha256 9fbfeb293240c830`；窗口内 3 场是 `--enrich` 补池后才进 DB 的，所以旧的 10,744 与新事实层已不同源。

## 6. 保留 / 下线

**保留（主干）**：快照不可变事实层、`football.db` 唯一读源、对齐三件套、Newton 反解、模块分域 + `build.mjs → engine.final.js`（待迁）、`--check` 幂等、冻结基线 4377、版本化 config、`betting_ledger / clv_close / clv_snapshot`、影子只读、覆盖率≠中奖率、命中率不跨频道合并、CLV 一级 KPI。

**下线（deprecated + 复活条件）**：

| 对象 | deprecated 日期 | 复活条件 |
|---|---|---|
| `v2.html` 之外的 3 个前端 | 2026-12-17 | 新 publish 出口无法覆盖该端 |
| `投注簿.xlsx` | 2026-12-17 | 用户明确要 Excel 对账 |
| `bjdc.html` | 2026-12-17 | 北单重新开售且需独立页 |
| `docs/sim` 推演台 | 2026-12-16（已撤） | 弹窗推演有明确需求且不阻塞主链 |
| `v2_boot.json` 派生链 | 2026-12-17 | 说明首屏 78 场口径必须保留 |
| `results.json` 38MB 双权威 | 2026-12-17 | 旧仓回放需求（只读，不再当输入） |
| `gen_light_results / bridge_to_dashboard / gen_v2 --bands` | 2026-12-17 | 有下游依赖无法重放时 |
| `sgf` 兼容分支 / `kh=0.75+0.5q` | 2026-12-17 | 只用于 diff 回放，`enabled: false` |
| `updater.py` 单体 / `engine_browser.js` 219 函数 | 2026-12-17 | 拆分后产物逐字节不变即完成 |
| 三套各自 cron / 调度 | 2026-12-17 | 无 |

**诚实代价**：失去"零后端自足"、失去细粒度补丁调试、Termux 降为查看端（384MB 库扛不住），换来数据深度 + 可回溯 + 幂等。

## 7. 验收门槛（全过才算"只留一套"）

| # | 门槛 | 现状 |
|---|---|---|
| 1 | 同 manifest 重跑 → 逐字节一致 | ✅ `--verify` 比对 predictions.json sha |
| 2 | 测试全过 + 冻结基线 diff 在阈值内 | ✅ 16 文件 1581/1581（含 engine_parity 1200 场 JS≡Python，tol lh/la 2e-4、tri/prob 2e-3；publish/evaluate 出口与只读守卫；zqdc+form+快照幂等 28 项；v2 同构导出 24 项；wc500 24 项；jcpage 21 项；lgbm 44 项；pages 出口 32 项；阈值标定 18 项） |
| 3 | 5278 场前向 Brier/LogLoss/ECE 不退化 | ⚠ 已算 logloss/ECE，未与旧基线对照 |
| 4 | 分档单调性 ★1→★5 严格递增 | ✅ hk/tg 已验证；hg 无 edge 已剔除 |
| 5 | 样本外 CLV>0 占比不显著低于旧系统 | ⚠ clv_snapshot 已落 1 份，clv_close 如实报 insufficient_history（需≥2 份，即等下一个水位） |
| 6 | 任意阶段中断续跑 ≡ 全链重跑 | ✅ stage_ok + 产物 sha |
| 7 | 只有一个 publish 出口，其余带 deprecated + 复活条件 | ✅ publish/gen_real.py 是唯一产物出口（5 产物 + 印章：config / engine.final.js / cards.json / engine_version.json / v2.json），其余按 §6 标注 |
| 8 | 每条出单可追 run_id / 水位戳 / config_version / engine_version / rule_version | ✅ 写进 predictions.json + publish_stamp.json |

**自动下线条件**（不人工找理由）：CLV 连续 N 窗口为负 / ECE 超阈值 / ★5 单调性破掉 / 前向阈值离散度超限 → 自动停该频道并出影子报告。

## 7.1 本次全链实跑（2026-12-17，窗口 12-10~12-17）

```
run_id 20261217T020152_2026-12-10_2026-12-17_fce5b3
ingest  in_window 468 / after_dedup 468 / dropped_dups 0 / dates 8
compute n_facts 468, legs_ok 713, dropped{bellow_min_p 385, star0_watch 106, gap_watch 87, no_edge_channel 8}
publish 3 产物（config.json 4,128B / engine.final.js 19,744B / product/cards.json 199,274B）+ idempotent true
evaluate ledger settled 1,104；clv_snapshot ok(n=468)；clv_close insufficient_history；shadow prod logloss 1.0022 vs T=1.0 1.0043（product 更好，无误改）
anomalies: ingest snapshot_refused_immutable ×8（12-10~12-17 快照已存在 → 拒覆写，符合事实层不可变）
```

账本（该 8 天窗口，★ 分档命中率，仅作结构验证，非结论）：hk 27.9→85.3 单调；bd ★3 49.3 / ★4 68.8 / ★5 65.0；tg 该窗口非单调（★1 69.5 > ★2 55.6，样本小，按用户口径不改规则，维持现状追踪）。

## 8. 落地阶段与进度

- **Phase 0 冻结**：旧仓 `~/football-dashboard` 只读 ✅（新仓无联动）
- **Phase 1 立权威**：快照 + db + manifest ✅（10,744 场 / 158 天 / db 3.3MB / 去重 5）
- **Phase 2 收口径**：Newton 反解 + 温度 + 阈值标定 ✅ 已回写 config（人确认）；影子双跑 2 周 ❌ 未开始
- **Phase 3 换 build**：✅ publish 出口（gen_real.py --check 幂等 / run_tests 1250 / baseline 10,744 场）
- **Phase 4 接 evaluate**：✅ ledger + clv_snapshot + clv_close + shadow 全接进管道，旁路只读
- **Phase 5 拆单体**：⚠ JS 引擎已按域拆（config/dewater/poisson/lambda/stars/predict），旧仓 121/219 函数单体未拆

## 9. 验收门槛现状（8 条）

| # | 门槛 | 状态 | 证据 |
|---|---|---|---|
| 1 | 同 manifest 重跑逐字节一致 | ✅ | `gen_real.py --check`：4 产物逐字节一致 |
| 2 | `125/125` + 冻结基线 diff 在阈值内 | ✅ | `publish/run_tests.mjs`：**15 文件 1549/1549**（engine_parity + math + config + sources + hkjc + beidan + livedetail + publish + evaluate + zqdc + wc500 24 + jcpage 21 + lgbm 44 + thresholds + v2；0 失败） |
| 3 | 5278 前向样本 Brier/LogLoss/ECE 不退化 | ✅ | 两口径都过：①全量配对双跑（10,687 场）Brier −0.0256 / LogLoss −0.0354 / ECE −0.0164；②**前向样本**（`--forward 5278` → `lambda_compare_forward.json`，按 `facts.match_time` 排序取尾部，窗口 2026-10-04 13:00 ~ 2026-12-17 07:30，重冻基线后 n=5220 用/58 跳）newton vs legacy：Brier **−0.02655**、LogLoss **−0.03643**、ECE **−0.02503**（三项全优，`auto_apply: false`） |
| 4 | ★1→★5 严格递增且 ECE 低于阈值 | ⚠️ | 全窗 hk 40.4/52.7/62.3/71.8/83.7 ✓；8 天实跑 tg 分档不单调（小样本，按用户口径不改规则） |
| 5 | 样本外 CLV>0 占比不显著低于旧系统 | 🔄 | `clv_close` 已跑通 n=74 / `mean_clv 0.0014` / 正占比 37.8%（修复前恒 0 的根因是 `generated_at` 锚点）；样本仍小，未与旧系统对比 → 继续累积 |
| 6 | 任意阶段中断续跑 ≡ 全链重跑（逐字节） | ✅ | `publish/check_resume_equiv.py --since 2026-12-15 --until 2026-12-19`：抹掉 compute/publish 标记 + dist 产物 → `--resume --verify` 续跑 → **6 个产物逐字节一致**（config/engine.final.js/engine_version/parlay/predictions/product/cards.json），与断前备份 `dist/` 比对全部 `same`；`rc=0`（续跑里 ingest 对 5 天存量快照报 `snapshot_refused_immutable` 属预期，事实层不变、产物不变） |
| 7 | 只有一个 publish 出口 | ✅ | 全部产物由 `publish/gen_real.py` 写，其余脚本只读 |
| 8 | 每条出单可追 `run_id/水位戳/config_version/engine_version/rule_version` | ✅ | `dist/product/cards.json` 每张卡带 `provenance` 五项；`engine_version = sha256(engine.final.js)[:12]` 写进 manifest |

## 10. 已知缺口

1. **LGBM v11 已迁移（Python 推理，2026-12-18）**：`compute/predict/lgbm.py`（模型资产 `models/lgbm_v11.json`，旧仓 `data/cache/lgbm_model.json` 只读副本，v11/39 特征/120 树×3 类/深度 5/lr 0.05），复刻 `extract_lgbm_features`（39 维同序）、`calc_model_probs`（联赛基准率先验 + `LEAGUE_PRIOR_LAMBDA 0.15`）与 `predict_lgbm`（纯 Python 树遍历 + softmax，与旧仓黄金值对齐 `1e-9`，fixture `publish/fixtures/lgbm_golden.json`）。只读旁路：产物 `dist/lgbm.json`，**不参与出单**（`dist/product/` 仍只由 publish 写）。特征映射：`markets.hk`(odds/open) 优先 → `markets.1x2`；`pin_*` 入的是**去水隐含概率**；缺源字段（排名/积分/近3场/xG）按约定置 `0.0` 并记 `n_filled`。全窗只读回测（`evaluate/shadow/lgbm_backtest.py`，n=10,687，`auto_apply: false`）：lgbm acc 0.4985 / logloss 1.0343 / brier 0.6211；同批 market 隐含 argmax 0.5262 / logloss 0.9760；`calc_model_probs` 0.5284。**不达标属预期**——新仓历史仅有 1x2 盘，缺旧仓训练用的 pinnacle 开收盘/排名/积分/xG（特征 filled 仅 10~13/39），故不能与旧仓 test_acc 0.4995 直接对比。JS 引擎仍是纯数学核（不含 LGBM）；改引擎/出单口径需用户拍板 + 双跑。
2. 冻结基线口径已统一（2026-12-18）：窗口改为「事实层全量 · 比赛日截至 D-1」并由 `gen_baseline.py` 自动推导，重冻 n_facts **10,747**（旧 10,744 与事实层不同源）。旧仓 4377 场 / 5278 前向样本子集未另冻。门槛 3 已双口径闭环：全量 10,687 配对 + 前向尾部 5278（n=5220）由 `lambda_compare.py --forward 5278` 复算，三项全优（重冻后重跑，结果与 10,744 基线版本一致到小数点后 5 位）。
3. CLV 采集已自动化（Hermes cron `a7ce3b3f6d86` 每 20 分钟 `7,27,47`）：`clv_snapshot --live` 用 titan007 1x2d 全公司均值抓**未开赛**场次的即时欧赔 → append-only 快照；`clv_close` 改为逐场配对（出单价 = 最贴近 `predictions.generated_at` 的快照，收盘价 = 开赛前最后一份）。已跑通 n=77（`mean_clv 0.0`，出单瞬间与快照同刻，真 CLV 要等水位动）。配套 cron `b3513658ca58`（每日 13:20/17:20）跑 `run_pipeline.py` 影子出单——事实快照不刷新就没有当期场次可采。
4. 源层：titan007 欧赔 + odds500 亚盘 + HKJC + 北单 + livedetail + **zqdc**（`bfdata_ut.js` 取赛程/北单期号/竞彩编号/比分，`f[12]` 月份 0 基两种编码都吃；`date` 记窗口日不是开球日；比分只在 `-1` 完场或 `3` 且开球+150min 后写；竞彩号只标注不加场；选集 = **北单 ∪ 竞彩池** ∪ 24h 窗口（竞彩池 = bfdata 带竞彩编号、不在北单池的场次，`source="jingcai"`、无北单号；不收则 jz 频道永远 0 覆盖 —— 实测 12-16/12-17 各 +8 场，`markets.jz` 从 0 → 8、v2 `jz` 覆盖 0 → 8）；原「北单 ∪ 24h 窗口」的窗口规则不变、窗口空退全部北单**但只在窗口日 == 页面当日(±1) 时允许回退**（bfdata 是滚动当日页，对历史日回退会把当日在售 18 场错标成历史日期 → 已实测 12-14/12-15/12-19 由 18 行变 0 行）。实测 12-17 共 18 场，与旧仓 results.json 同日重叠 18/18、字段差异 0，赔率相对差中位 0.54%（两次采样时间差））。**form 不再外取**：`ingest/align/form.py` 由本仓已完赛事实内算（近 5 场、严格早于该场日；与旧仓口径逐字一致），实测 home_gd 26/28、away_gd 22/28 与旧值完全一致，其余偏差均值 0.01/0.10（旧仓 DB 时间线覆盖略异），换算 λ 约 0.02（`form_lh_weight 0.22`）。`build_snapshot --enrich` 对 ≥今天-2 的存量 facts 做一次性真联网补齐：① 竞彩池扩容（`zqdc.fetch_day` 里带竞彩编号、facts 没有的场次按 fid 判重后补入）② `markets.hk` = HKJC 主客和 1x2（`zqdc` 的 `hk` 字段原本已抓到但被丢弃，现入 `normalize`，实测 94/110 场补齐、冲突 0、零新增请求）③ `markets.jz` 由 `odds500.attach_ah` 按竞彩编号对齐（实测 12-17 8/8 补齐）。**非确定性**：写入内容依赖运行时联网结果，统计落在 snapshot meta 的 `enrich` 键下（`pool_added` / `hk` / `jz` / `*_err`）以便审计；历史日期一个字节不动。`build_snapshot --source net` 走「zqdc → odds500 亚盘 → beidan500 北单 → form」日更链，实测 12-17：18 facts / ah 补 8 冲突 0 / bd 补 18 冲突 0 / 1x2 18 / form 18。`--source legacy` 只留存量历史。**nowscore 标 deprecated + 复活条件**（见 `titan007.SOURCES`）。**事实层幂等修复**：`writer` 的内容 sha 剔除 `created_at`（时间戳不是内容），同输入重跑才落 `unchanged`，此前永远算「变更 → refused_immutable」，续跑等价的地基失效。
5. 历史日真联网源（去 legacy 依赖）：`--source net` 对 `< 今天` 的日期走 `_net_facts_hist` → **500 完场页**（`live.500.com/wanchang.php?e=YYYY-MM-DD`，188 行/日，给 500 fid/联赛/开赛时间/主客/比分/让球文本）+ 每场 `odds.500.com/fenxi/ouzhi-{fid}.shtml` 的「平均初盘 c2 / 平均即时 j2」欧赔 + `yazhi-{fid}.shtml` 公司行**众数盘口**（页头平均值是加权值 0.977/0.795 这类非 0.25 网格，不能当盘口）+ 同盘口水位均值作 `markets.ah`。实测 12-14：188 行 → facts 188 / 欧赔 164 / 亚盘 159 / 比分 176，单日 807s（workers=4，500 并发高会返 HTTP 567 必须退避重试）。**不做跨源对齐**：titan 完场页(`overpage.py`)与 500 的 fid 空间不同、队名写法差异大（归一化后 301 场只配上 57 场、比分一致 17）→ 历史日统一用 500 fid 空间，`overpage` 降级为兜底（复活条件：500 改版/下线，或需要 titan fid 的亚让盘历史）；历史日无竞彩编号/北单期号/HKJC/欧赔缺失照实留空，不造假。同源 500 竞彩页 `?date=YYYY-MM-DD` 可取历史日竞彩（`data-matchnum`/`bet-tb-tr-end`）。
6. 旧仓三项遗留（`kh=0.75+0.5q` 4 处、`ai_analysis.py:2062` `as_completed` 无超时、`titan007_utils.fetch_url` 20s 不覆盖 DNS）**登记为不做**：`~/football-dashboard` 只读仓，口径已在新仓按定义收敛（`kh` 由 `config/lambda.yaml` 唯一给出、net 源均带 20s 超时且 DNS 写 `anomalies[]`）。复活条件：旧仓重新投产。
7. ~~全窗 compute 慢~~ 已解决：poisson 热路径向量化后全窗 10,744 场 predict 26.6s。
8. **事实层日期口径固定为「比赛日」（`match_time[:10]`）**：销售日只作取数线索。四处都按比赛日过滤（`_net_facts` 当日拉取、沉淀 `carried/restored` 循环、`new_rows` 新行、`jcpage` 回补块）。不做这层过滤会把当晚在售场次错标到当日快照（实测 12-18 快照 29 行 `match_time` 不在 12-18，其中 22 行同时出现在 12-19 → 跨天双计）。
9. **`jcpage`（竞彩销售页）**：`cp.titan007.com/buy/JingCai.aspx?typeID=101&oddstype=2`，46 行全量竞彩编号（`jingcai_no = 周X + 三位序号`，`sid == facts.fid` 精确对齐，**不做队名模糊匹配**）；页内 `spfItem` 直接带主胜/平局/客胜 SPF 欧赔（实测 42/46 覆盖、零额外请求），只有页内缺盘口的场次才回落 `titan007`。销售日分组 → `odds500.fetch_window(date, span=1)`；编号口径与官方「周五002」类不一致 → 对齐键走 `by_name`。历史日仍无竞彩编号（500 完场页不含），不可补。
10. **livedetail 已入主链**（2026-12-18）：`run_pipeline.py` 新增 `stage_livedetail`，在 ingest 阶段末尾按窗口逐日调 `livedetail.run(fids_from_db(date))`，只写派生层 `ingest/derived/livedetail/<date>.json`（`.gitignore` 已含 `ingest/derived/`，不进事实层、不进 manifest 产物）；CLI `--livedetail`，`--source net` 默认开。真联网 ⇒ 非确定性，逐日统计落在 `manifest.extra['livedetail']`（`dates/todo/fetched/skipped/has_lineup/has_xg/errors`）供审计；单日失败只写 `anomalies[]` 不阻塞主链。实测 2026-12-19：36 场 1.6s、`has_xg 36`、`has_lineup 0`（未到公布首发时刻）、`errors 0`。**尚未接入 compute**：xG 代理目前只落库，喂进 λ 会改模型输出 → 按「先保持」不动，要动需用户拍板 + 4377/5278 双跑。**只读对照已建**：`evaluate/xg_proxy/xg_check.py`（旁路，`mode=ro` 读 DB、不 import compute、不写 config）把 `livedetail/<date>.json::xg`（`xg_h3`/`xg_a3`）与 `dist/predictions.json::engine.lambda` 及实际进球做逐日对照，产出 `evaluate/xg_proxy/daily/<date>.json`（一天一档、终档不可变、`daily_drift` 只记不覆盖）+ `report.json`；verdict 四态 `proxy_better / model_better / mixed / insufficient_data`（`n_score<25` 一律 insufficient_data）。结论只作「值不值得接入」的证据，**不改 λ**。
11. **Pages 线上出口（2026-12-18 起）**：`publish/gen_pages.py` 组装 `dist/pages/`（前端静态资源 = `publish/assets/` 只读副本 `v2.html/v2.js/v2.css/index.html`；数据 = `dist/product/v2.json` 逐字节拷贝 + `data/v2_boot.json` 首屏包（`partial=true`，近 2 日场次）+ `data/v2_stamp.json`（`sha256(v2.json)[:12]`，页面靠它判缓存失效）；**候补⑨ 懒加载（2026-12-20）**：首屏只拉 `v2_stamp.json + v2_boot.json`（近 3 日 / 241 场），不再后台补 27 个日块 —— 切到某天或点日历某天才拉那一天的 `data/v2_day/<d>.json?v=<当日 sha>`（~54KB，按日独立缓存），「全部日期」才补齐（4 日一批、落盘即重画）；14 天命中率曲线与逐日战绩表改吃后端 `daily` 块（单点），日历/日期条对未加载日给 `pre` 预览行（后端 `daily` 的 `m/n/hit`），不在前端重算）；`publish/deploy_pages.py --push` 整站 force 推 `gh-pages`（建站产物分支，不进 master），推后 `git ls-remote` 复核 remote==local。**现状（2026-12-18 验线）**：Pages 已启用、源 = `gh-pages` 分支根目录（`/ (root)`，非 `docs/`）；线上 https://bily1258-design.github.io/football-core/ 已核对：`data/v2.json` 与新仓 `dist/product/v2.json` 逐字节一致（sha `a078f58c9d30…`，157 场）、`v2.html`/`index.html` 逐字节一致、`data/v2_stamp.json` = `a078f58c9d30`。`GITHUB_TOKEN` 调 API 仍 401，Pages 设置只能用户在网页手改。**同构缺口（a5-B，已补）**：新仓 v2 顶层 `meta+matches` 之外已补旧看板六块 `channels / factors / star_rule / parlay / parlay_view / today` + 第七块 **`daily`**（候补⑧，逐日战绩：`rows[{d,m,ch{hk,tg,bd,hg,jz:{n,hit,rate}}}]`，由 `v2_blocks.daily_from_matches()` 与 `channels_from_matches()` **共用 `_agg_by`** 现算，各日 n 之和恒等于 channels 块的 n；整天无已结算样本不出行；`scope` 写明 ★0 观望不计）（`publish/v2_blocks.py`，`channels` 命中率由展示窗口内 matches 现算、`display.sc` 在 pred_doc 单点兜底、`today` 锚定当日并带 `p/prob/ht`），页面无降级面板。**按日归档进度**：`evaluate/ledger/daily/<date>.json`（候补④）、`evaluate/clv_close/daily/<date>.json`（候补⑤）、`evaluate/shadow/daily/<date>.json`（候补⑦）已落；`offline/history/<date>.json` 为 ④ 阈值离散度日档。四者同构语义：**一天一档、只写一次、终档（`date < today`）不可变、不一致只记 `*_drift`、`--rebuild-daily` 才覆盖**；shadow 因 engine 重算贵，终档默认**跳过重算**（`--recheck-daily` 才比对）。**前端分日拆块（候补⑥）**：`dist/pages/data/v2_day/<date>.json`（每天一档，30 天共 30 档）+ `data/v2_days.json` 清单（场次数 + 每档 sha256[:12]，并塞进 `v2_boot.json::days`）；`v2.js::_loadDays()` 从最新日往前逐日拉、凑 4 天渲染一次、`?v=<当日 sha>` 按日独立缓存，无 `v2_day/` 时回退全量包。
