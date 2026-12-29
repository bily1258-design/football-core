/* 赛事推演 v2 — 前端只渲染后端字段，不做概率/阈值/净值计算
   骨架与样式 1:1 对齐样板页《赛事推演_响应式正式版》：
   .app(grid) = aside.rail + .stage > header.topbar + .wrap(overview/channels/dates/toolbar/main.grid)
   浮层: scrim / drawer(d-head+d-body) / modal / toast / cal-pop
   唯一允许的前端算术: 串关组合概率 = 各腿后端概率相乘；概览图表仅做计数聚合与像素缩放 */
'use strict';

const $ = (s, r) => (r || document).querySelector(s);
const esc = s => String(s == null ? '' : s).replace(/[&<>"']/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
/* 后端给「0.537」的用 pct，给「53.7」的用 pf */
const pct = v => (v == null || isNaN(v)) ? '—' : (Number(v) * 100).toFixed(1) + '%';
const pf = v => (v == null || isNaN(v)) ? '—' : Number(v).toFixed(1) + '%';
const num = v => (v == null || isNaN(v)) ? '—' : Number(v).toFixed(2);
/* 让球数：主队视角，正数=主队受让、负数=主队让球（后端 hg.h/bd.h/jz.hcp.h 同口径）。
   2026-12-09 用户要求「加一个让球数」：卡片上要能直接看到本频道押的是哪条让球线，
   不前端换算，只把后端给的数值签名后展示。 */
/* 2026-12-19 盘口符号对齐官方口径：内部「主让为正」→ 展示取负（主让 1 球显示 -1）；数据层不变 */
const hcTxt = v => { if (v == null || isNaN(v)) return ''; const n = -Number(v); return (n > 0 ? '+' : '') + (n % 1 === 0 ? n.toFixed(0) : String(n)); };
const WD = ['周日', '周一', '周二', '周三', '周四', '周五', '周六'];
/* 2026-12-21 编号槽位跨频道合并：同一场在 bd/jz 各有自己的号（bn=北单号、jzno=竞彩编号
   周一001 由后端 sales_day 12:00 分界算出）。槽位只出一个：
   竞足 tab 出竞彩编号（旧取值先 bn 后 jn，会让竞足行显示北单号）；
   概览(ov) 一行含全部频道 → 两个号合并成一个槽位；其它频道按 北单号 → 竞彩编号 兜底。
   2026-12-22 用户拍板：HKJC(自身只抓赔率、无编号)与总进球页编号槽留空，
   不再兜底显示同一场的北单号/竞彩编号（.no:empty 由 CSS 隐藏，不留空药丸）。 */
function noOf(r) {
  const bn = r.bn || '', jz = r.jzno || r.jn || '';
  if (ST.ch === 'hk' || ST.ch === 'tg') return '';
  if (ST.ch === 'jz') return jz;
  if (ST.ch === 'ov') return [bn, jz].filter(Boolean).join(' / ');
  return bn || jz;
}

const CH = {
  bd: { key: 'bd', name: '北单', label: '北单让球胜平负', note: '北单三向盘 · 主赢盘 / 走盘 / 客赢盘（后端换算）', dirs: ['主', '走', '客'] },
  hg: { key: 'hg', name: '胜负过关', label: '胜负过关', note: '胜负过关两向 · 主赢盘 / 客赢盘（水位源，无赔率）', dirs: ['主', '客'] },
  jz: { key: 'jz', name: '竞足', label: '竞足让球', note: '让球胜平负 · 亚盘盘口整数化后跑泊松三向（让平=走盘）', dirs: ['让胜', '让平', '让负'] },
  tg: { key: 'tg', name: '总进球', label: '总进球', note: '总进球八档 · 取概率前三档为一注（不判方向）', dirs: [] },
  hk: { key: 'hk', name: 'HKJC', label: 'HKJC 主客和', note: 'HKJC 固定赔率三向 · 主胜 / 平 / 客胜（自身赔率跑泊松，派彩 = 赔率连乘 × 2，不扣返奖）', dirs: ['主', '平', '客'] }
};
const CHANNELS = [
  { key: 'ov', name: '概览' }, { key: 'bd', name: '北单' }, { key: 'hg', name: '胜负过关' },
  { key: 'jz', name: '竞足' }, { key: 'hk', name: 'HKJC' }, { key: 'tg', name: '总进球' }, { key: 'par', name: '串关' }
];
const DIRKEYS = ['ov', 'bd', 'hg', 'jz', 'hk', 'tg', 'par'];
const PAGE = 48;
const FOCUS_MIN_STARS = 4;
/* 版本号唯一来源：标题、侧栏 fingerprint 都读这里，HTML/CSS 里不要再各写一份 */
const APP_VER = 'v2';

/* 本机存储：配额满 / 隐私模式下统一降级为「本轮有效」，并挂常驻细条（toast 一闪而过看不见） */
const LS = {
  warned: false,
  get(k, d) { try { const v = localStorage.getItem(k); return v == null ? d : JSON.parse(v); } catch (e) { return d; } },
  set(k, v) { try { localStorage.setItem(k, JSON.stringify(v)); } catch (e) { lsBarShow(e); } },
  probe() {
    try { localStorage.setItem('__v2_probe', '1'); localStorage.removeItem('__v2_probe'); return true; }
    catch (e) { lsBarShow(e); return false; }
  }
};
function lsBarShow(e) {
  const el = document.getElementById('lsBar');
  if (!el || LS.warned) return;
  LS.warned = true;
  const quota = !!e && (e.name === 'QuotaExceededError' || e.code === 22 || /quota/i.test(String(e.message || '')));
  el.innerHTML = quota
    ? '<b>本机存储已满</b>：关注 / 主题 / 筛选本轮有效，刷新后可能丢失。浏览器设置里清掉本站站点数据即可恢复。'
    : '<b>本机存储不可用</b>（隐私模式或浏览器限制）：关注与筛选本轮有效。';
  el.classList.add('on');
  document.documentElement.dataset.lsfail = '1';
}

const ST = {
  data: null, ch: (qs('ch') || 'bd'), date: (qs('date') || 'today'), sort: 'time', rank: true, favOnly: false,
  pageSize: PAGE, minStar: 0, watch: new Set(LS.get('v2_watch', [])),
  showWatch: LS.get('v2_showWatch', 1) === 1,   // 观望场次默认显示(取消原「回避=隐藏」功能, 只作标注), 可手动收起
  par: { chan: 'hg', n: 4, sel: [], view: '' },
  pvSnap: {},
  partial: false,   // true = 历史日块还没补齐（首屏只吃了近 2 日）
  dayLoad: null,    // {total, loaded, fail} 按日分块进度（候补⑥）
  openId: null
};
let _calMonth = null;
let _hiddenWatch = 0;   // 本轮列表被隐藏的观望场次数, 用于在计数旁给「显示」开关

/* ───────── 数据取值（后端字段原样，不重算） ───────── */
/* meta.today 是「最后一个有结算结果的日子」，不是「运行日」（gen_v2 里
   anchor = generated_at[:10]，隔天看就是旧值）。所以：
     · dateOf('today') 仍锚 meta.today —— 默认落点必须在「有场次的那天」，
       否则数据过期时首屏直接空白（无场次）。
     · 但 今天/明天/昨天 这三个**相对词**必须按真实系统时钟算，否则隔天打开
       会把 12-29 印成「明天」——在投注看板上日期标签写错就是下错日子。 */
function todayStr() {                       // 相对词的锚：真实今天
  const p = n => String(n).padStart(2, '0');
  const d = new Date();
  return d.getFullYear() + '-' + p(d.getMonth() + 1) + '-' + p(d.getDate());
}
const dataDay = () => (ST.data.meta && ST.data.meta.today) || todayStr();
function shiftDate(s, k) {
  const t = new Date(s + 'T12:00:00');
  t.setDate(t.getDate() + k);
  const p = n => String(n).padStart(2, '0');
  return t.getFullYear() + '-' + p(t.getMonth() + 1) + '-' + p(t.getDate());
}
function dateOf(key) {
  const t = dataDay();
  if (key === 'today') return t;
  if (key === 'tomorrow') return shiftDate(t, 1);
  if (key === 'yesterday') return shiftDate(t, -1);
  return key;
}
const isAll = () => ST.date === 'all';
function dLabel(iso) {
  if (iso === 'all') return '全部';
  const t = todayStr();
  if (iso === t) return '今天';
  if (iso === shiftDate(t, 1)) return '明天';
  if (iso === shiftDate(t, -1)) return '昨天';
  return iso.slice(5);
}
function chOf(r, ch) { return r[ch] || null; }
/* 概览(ov)没有 r.ov 块: 卡片只能靠「有判定的频道块」兜底, 否则概览下不挂命中/未中章、
   星级恒 0、方向恒显示观望 —— 历史场次只有 hk/tg 块时尤其明显(命中章整片消失) */
function ovSynth(r) {
  const bs = ['hk', 'bd', 'hg', 'jz', 'tg'].map(k => r && r[k]).filter(Boolean);
  const star = bs.reduce((m, b) => Math.max(m, Number(b.star) || 0), 0);
  const hitB = bs.find(b => b.hit != null);
  const dirB = bs.find(b => b.d);
  return { hit: hitB ? hitB.hit : (r.hit == null ? null : r.hit), star: star, d: (dirB && dirB.d) || r.pred || '', p: (dirB && dirB.p) || r.pp, _ov: 1 };
}
function probOf(ch, b) {
  if (!b) return null;
  if (ch === 'tg') return b.cov != null ? b.cov : (b.g && b.g[0] ? b.g[0][1] : null);
  if (ch === 'jz') return b.p;
  if (!b.p) return null;
  const i = ((CH[ch] || {}).dirs || []).indexOf(b.d);
  return i >= 0 && b.p[i] != null ? b.p[i] : null;
}
function dirTxt(ch, d) {
  if (!d) return '观望';
  if (ch === 'bd') return d === '走' ? '走盘' : '让' + (d === '主' ? '胜' : d === '客' ? '负' : d);
  if (ch === 'hg') return d === '主' ? '主胜' : d === '客' ? '客胜' : d;
  if (ch === 'hk') return d === '主' ? '主胜' : d === '平' ? '平局' : d === '客' ? '客胜' : d;
  return d;
}
const scoreTxt = r => (typeof r.sc === 'string' ? r.sc : (Array.isArray(r.sc) ? r.sc.join('-') : ''));
function scoreParts(r) {
  const m = scoreTxt(r).match(/(\d+)\s*[-:]\s*(\d+)/);
  return m ? [+m[1], +m[2]] : null;
}
const isFin = r => !!scoreParts(r);
function badgeOf(b) {
  if (!b || b.hit == null) return 'wait';
  return b.hit === true || b.hit === 1 ? 'hit' : 'miss';
}
/* 已完场却没有判定 = ★0 观望（深盘/低置信按口径不判），不是数据缺失 → 单独一个章 */
function isObs(r, b) { return !!b && b.hit == null && isFin(r) && !(Number(b.star || 0) >= 1); }
function sorted(rows) {
  const ch = ST.ch === 'par' ? ST.par.chan : ST.ch;
  const out = rows.slice();
  if (ST.sort === 'time') out.sort((a, b) => (a.d + ' ' + a.t).localeCompare(b.d + ' ' + b.t));
  else out.sort((a, b) => {
    const sa = chOf(a, ch) ? (chOf(a, ch).star || 0) : 0, sb = chOf(b, ch) ? (chOf(b, ch).star || 0) : 0;
    if (sb !== sa) return sb - sa;
    return (probOf(ch, chOf(b, ch)) || 0) - (probOf(ch, chOf(a, ch)) || 0);
  });
  // 观望场次沉底(后端按频道各自 cns 门槛判定的方向冲突场), 保留在各频道内不删
  const wOf = r => { const b = chOf(r, ch); return (b && b.watch) ? 1 : 0; };
  out.sort((a, b) => wOf(a) - wOf(b));
  return out;
}
function rowsFor(ch) {
  const ms = ST.data.matches || [];
  /* 概览频道=全部场次：卡片自带四频道分块，没有 r.ov 块，不能按块过滤(否则计数恒为 0、日期条误报「无场次」) */
  if (ch === 'ov') return ms;
  return ms.filter(r => chOf(r, ch));
}
function listFor() {
  const want = dateOf(ST.date);
  let list = rowsFor(ST.ch).filter(r => isAll() || r.d === want);
  if (ST.favOnly) list = list.filter(r => ST.watch.has(r.id));
  if (ST.minStar > 0 && ST.ch !== 'par' && ST.ch !== 'ov') list = list.filter(r => { const b = chOf(r, ST.ch); return b && (b.star || 0) >= ST.minStar; });
  // 观望场次: 后端判定「本频道方向与其他频道冲突 -> 不推荐、不成票」, 列表默认整条隐藏, 不占分页
  if (ST.showWatch) _hiddenWatch = 0;
  else {
    const before = list.length;
    list = list.filter(r => !((chOf(r, ST.ch) || {}).watch));
    _hiddenWatch = before - list.length;
  }
  return sorted(list);
}
/* 后端 daily 块（逐日战绩，口径 = channels 同一遍历）：未加载的日子只用它做预览，前端不算数 */
function dailyRow(iso) {
  const rows = ((ST.data.daily || {}).rows) || [];
  for (const r of rows) if (r && r.d === iso) return r;
  return null;
}
function dayCount(iso) {
  const ch = ST.ch === 'par' ? ST.par.chan : ST.ch;
  const k = rowsFor(ch).filter(r => r.d === iso).length;
  if (k) return k;
  const dr = dailyRow(iso);                       // 未加载：后端 daily / 清单给「那天有没有场次」
  if (dr) return dr.m || 0;
  const mf = ((ST.data && ST.data.days) || []).find(x => x && x.d === iso);
  return mf ? (mf.n || 0) : 0;
}
const dayStatCache = {};
function dayStat(iso) {
  // 串关视图没有单场行, 落到它自己的频道计数; 否则日历每天 n=0 -> 格子无 data-d -> 点了没反应
  const ch = ST.ch === 'par' ? ST.par.chan : ST.ch;
  if (dayStatCache[ch + iso]) return dayStatCache[ch + iso];
  const rows = rowsFor(ch).filter(r => r.d === iso);
  let o;
  if (!rows.length) {
    /* 懒加载（候补⑨）：这天明细还没拉，先用后端 daily 块预览（pre=1），点进去才拉该日块现算 */
    const dr = dailyRow(iso);
    const cc = (dr && ch !== 'ov' && dr.ch) ? (dr.ch[ch] || null) : null;
    // daily 没有这天的行 = 当天还没结算完；这时场次回落到日清单 days[].n（与 dayCount 同源），
    // 否则日历格会因为 n=0 被画成「无场次」——有场次却点不出东西。
    const mf = ((ST.data && ST.data.days) || []).find(x => x && x.d === iso);
    const mn = mf ? (mf.n || 0) : 0;
    if (dr && cc && cc.n) o = { n: dr.m || cc.n, hit: cc.hit || 0, miss: cc.n - (cc.hit || 0), jd: cc.n, pre: 1, w: 'lz' };
    else if (mn) o = { n: Math.max(mn, dr ? (dr.m || 0) : 0), hit: 0, miss: 0, jd: 0, pre: 1, w: 'uns' };
    else o = { n: dr ? (dr.m || 0) : 0, hit: 0, miss: 0, jd: 0, pre: 1, w: 'none' };
  } else {
    let hit = 0, miss = 0;
    rows.forEach(r => { const b = chOf(r, ch); if (!b || b.hit == null) return; if (badgeOf(b) === 'hit') hit++; else miss++; });
    o = { n: rows.length, hit, miss, jd: hit + miss };
  }
  dayStatCache[ch + iso] = o;
  return o;
}

/* ───────── 小组件 ───────── */
/* 星级用内联 SVG：Unicode ★ 的字形宽度 / 基线在各平台不一致，且暗色下对比度不可控 */
const STAR_D = 'M12 2.6l2.94 5.96 6.58.96-4.76 4.64 1.12 6.55L12 17.62l-5.88 3.09 1.12-6.55L2.48 9.52l6.58-.96z';
function starIcoRow(n) {
  n = Math.max(0, Math.min(5, n || 0));
  let s = '';
  for (let i = 0; i < 5; i++) {
    s += `<svg class="st${i < n ? '' : ' off'}" viewBox="0 0 24 24" aria-hidden="true" focusable="false"><path d="${STAR_D}"/></svg>`;
  }
  return s;
}
function starInline(n) { return `<span class="stars sm" aria-label="信心 ${n || 0} 星">${starIcoRow(n)}</span>`; }
function starHTML(n) {
  n = Math.max(0, Math.min(5, n || 0));
  return `<span class="stars" aria-label="信心 ${n} 星">${starIcoRow(n)}</span>`;
}
// 命中/未中统一成 48px 透明底圆章(样式见 v2.css .badge)；观望不挂右上角角标
function badgeHTML(b) {
  if (b === 'obs') return '<span class="badge wait" title="★0 观望 · 不计判定">观望</span>';
  if (b !== 'hit' && b !== 'miss') return '';
  const x = b === 'hit' ? ['hit', '命中'] : ['miss', '未中'];
  return `<span class="badge ${x[0]}" title="${x[1]}">${x[1]}</span>`;
}
const statusHTML = fin => fin ? '<span class="status">完</span>' : '<span class="status pre">未</span>';
function scoreHTML(r) {
  const p = scoreParts(r);
  return p ? `<span class="score tabular">${p[0]}<span class="sep">:</span>${p[1]}</span>` : '<span class="score pre">vs</span>';
}
function dispTime(t) { const s = String(t == null ? '' : t).trim(); return /^\d{1,2}:\d{2}$/.test(s) ? s : '—'; }
function sgnHcap(v) { const n = -Number(v); if (v == null || v === '' || !isFinite(Number(v))) return String(v == null ? '' : v); return n > 0 ? '+' + n : '' + n; }
function triBar(parts) {
  const bar = parts.map((p, i) => `<i class="p${i + 1}" style="flex-basis:${p.v}%" title="${esc(p.label)} ${p.v}%">${p.v >= 14 ? p.v + '%' : ''}</i>`).join('');
  const leg = parts.map((p, i) => `<span class="l${i + 1}"><b>${esc(p.label)}</b> ${p.v}%</span>`).join('');
  return `<div class="pbar">${bar}</div><div class="plegend">${leg}</div>`;
}
function triBlock(title, sub, arr, labels) {
  if (!arr || !arr.length) return '';
  const parts = arr.length === 3
    ? [{ label: (labels && labels[0]) || '主胜', v: Math.round(arr[0] * 100) },
       { label: (labels && labels[1]) || '平', v: Math.round(arr[1] * 100) },
       { label: (labels && labels[2]) || '客胜', v: Math.round(arr[2] * 100) }]
    : [{ label: (labels && labels[0]) || '胜', v: Math.round(arr[0] * 100) },
       { label: (labels && labels[1]) || '负', v: Math.round(arr[1] * 100) }];
  /* 2026-12-11 用户要求去噪：HKJC 分段标题与「自身赔率跑泊松 · 派彩不扣返奖」不显示，只留概率条 */
  return `<div class="prob">${(title || sub) ? `<div class="phead"><span>${esc(title || '')}</span><em>${esc(sub || '')}</em></div>` : ''}${triBar(parts)}</div>`;
}
function distBlock(dist, pick) {
  if (!dist || !dist.length) return '';
  const labels = ['0', '1', '2', '3', '4', '5', '6', '7+'];
  const pcts = dist.map(v => Math.round(v * 100));
  const bars = pcts.map((v, i) => `<i class="${pick && pick.indexOf(i) >= 0 ? 'pick' : ''}" style="flex-basis:${v}%" title="${labels[i]}球 ${v}%"></i>`).join('');
  const leg = pcts.map((v, i) => `<span class="${pick && pick.indexOf(i) >= 0 ? 'pick' : ''}">${labels[i]}球 <b>${v}%</b></span>`).join('');
  return `<div class="prob"><div class="phead"><span>总进球八档</span><em>蓝框 = 8 选 3</em></div><div class="dist">${bars}</div><div class="dist-legend">${leg}</div></div>`;
}

/* ───────── toast / 浮层 ───────── */
let toastT = null;
function toast(msg) {
  const t = $('#toast');
  t.textContent = msg; t.classList.add('on');
  clearTimeout(toastT);
  toastT = setTimeout(() => t.classList.remove('on'), 2200);
}
function closeAll() {
  $('#scrim').classList.remove('on');
  $('#drawer').classList.remove('on');
  $('#drawer').setAttribute('aria-hidden', 'true');
  $('#modal').classList.remove('on');
  $('#modal').setAttribute('aria-hidden', 'true');
  closeCal();
  ST.openId = null;
}

/* ───────── 日历 ───────── */
function renderCal() {
  const pop = $('#calPop'); if (!pop) return;
  if (!_calMonth) _calMonth = (dateOf(ST.date) === 'all' ? todayStr() : dateOf(ST.date)).slice(0, 7);
  const [Y, M] = _calMonth.split('-').map(Number);
  const first = new Date(Y, M - 1, 1), startDow = (first.getDay() + 6) % 7, daysIn = new Date(Y, M, 0).getDate();
  const dow = ['一', '二', '三', '四', '五', '六', '日'];
  let cells = '';
  for (let s = 0; s < startDow; s++) cells += '<div class="cal-cell muted"></div>';
  for (let d = 1; d <= daysIn; d++) {
    const iso = Y + '-' + ('0' + M).slice(-2) + '-' + ('0' + d).slice(-2);
    const st = dayStat(iso);
    // 三态：明细已拉（实算）/ 预览（有后端 daily 行，明细没拉=虚线格）/ 有场次但当天还没出结果（空心点）
    const wcl = st.pre ? (st.w === 'lz' ? ' lz' : (st.w === 'uns' ? ' uns' : '')) : '';
    // 悬停即见命中/未中：实算格用明细现算的 hit/miss，预览格用后端 daily 的同一组数（不重算）
    const wtit = [
      st.n ? ' · ' + st.n + ' 场' : '',
      st.jd ? ' · 命中 ' + st.hit + ' / 未中 ' + st.miss : (st.n ? ' · 未出结果' : ''),
      st.pre && st.w === 'lz' ? ' · 预览（点开拉当天明细）' : ''
    ].join('');
    const cls = 'cal-cell' + (st.n ? ' has' : ' muted') + wcl + (iso === ST.date ? ' sel' : '');
    let inner = '<span>' + d + '</span>';
    if (st.n) {
      const k = Math.min(5, Math.max(1, Math.ceil(st.n / 2)));
      let dots = '';
      for (let i = 0; i < 5; i++) dots += '<i class="' + (i < k ? 'on' : '') + '"></i>';
      inner += '<span class="den">' + dots + '</span>';
      if (st.jd) inner += '<span class="hitdot ' + (st.hit > st.miss ? 'g' : (st.miss > st.hit ? 'r' : 'n')) + '"></span>';
    }
    // 每一天都给 data-d：无场次的日子只是淡显，仍可点（点了看到空态），避免「日历点了没反应」
    cells += '<div class="' + cls + '" data-d="' + iso + '"' + ' title="' + esc(iso + wtit) + '">' + inner + '</div>';
  }
  pop.innerHTML = `<div class="cal-head"><button class="cal-nav" data-cal="prev" aria-label="上个月">‹</button><b>${Y} 年 ${M} 月</b><button class="cal-nav" data-cal="next" aria-label="下个月">›</button></div>`
    + `<div class="cal-grid">${dow.map(x => '<div class="cal-dow">' + x + '</div>').join('')}${cells}</div>`
    + `<div style="padding:8px 10px"><button class="cal-nav" data-d="all" style="width:100%;justify-content:center">全部日期（近 ${(ST.data.meta || {}).days || 40} 天）</button></div>`;
}
function openCal() {
  const pop = $('#calPop'), btn = $('#calBtn'); if (!pop) return;
  renderCal(); pop.classList.add('show'); pop.setAttribute('aria-hidden', 'false');
  try {
    const r = btn ? btn.getBoundingClientRect() : { left: 12, bottom: 90 };
    const w = Math.min(window.innerWidth * 0.94, 340);
    pop.style.left = Math.max(8, Math.min(r.left, window.innerWidth - w - 8)) + 'px';
    pop.style.top = (r.bottom + 8) + 'px';
  } catch (e) { }
}
function closeCal() { const pop = $('#calPop'); if (pop) { pop.classList.remove('show'); pop.setAttribute('aria-hidden', 'true'); } }

/* ───────── 导航 + 日期条 ───────── */
function renderNav() {
  const ch = ST.ch === 'par' ? ST.par.chan : ST.ch;
  $('#channels').innerHTML = CHANNELS.map(c => `<button class="chip" role="tab" id="ch-tab-${c.key}" data-ch="${c.key}" aria-selected="${c.key === ST.ch}" aria-controls="grid">${c.name}</button>`).join('');
  const n = isAll() ? rowsFor(ch).length : dayCount(dateOf(ST.date));
  $('#railNav').innerHTML = CHANNELS.map(c => `<button data-ch="${c.key}" aria-selected="${c.key === ST.ch}">${c.name}<span class="n">${c.key === 'ov' ? '—' : (c.key === 'par' ? '—' : (c.key === ch || c.key === ST.ch ? n : ''))}</span></button>`).join('');
  $('#grid').setAttribute('aria-labelledby', 'ch-tab-' + ST.ch);
  const m = ST.data.meta || {};
  $('#railVer').textContent = `${(m.generated || '').slice(5)} · ${APP_VER}`;
}
function renderDates() {
  const box = $('#dates'); if (!box) return;
  const quick = ['tomorrow', 'today', 'yesterday'];
  let html = quick.map(k => {
    const iso = dateOf(k), has = dayCount(iso) > 0, lab = dLabel(iso);
    // 顶部日期条只做「哪天」的定位：副行印 MM.DD，不再印场次数（场次在概览里看，数字天天变会显得跳）
    return `<button class="date-quick" data-d="${iso}" aria-pressed="${ST.date === k || ST.date === iso}"><b>${lab}</b><small>${iso.slice(5).replace('-', '.')}${has ? '' : ' · 无场次'}</small></button>`;
  }).join('');
  // 「全部 / 近 40 天」这一格撤掉：跨日汇总不是常用口径，需要时走日历里的「全部日期」
  // 额外 chip 只在「当前所选日期不等于上面三格中任何一个」时出现，
  // 否则会和某一格同 ISO 同标签重复显示（round-3 F1）。
  const quickIso = quick.map(dateOf);
  const selIso = isAll() ? '' : dateOf(ST.date);
  if (selIso && quickIso.indexOf(selIso) < 0) {
    html += `<button class="date-quick" data-d="${esc(selIso)}" aria-pressed="true"><b>${esc(dLabel(selIso))}</b><small>${esc(selIso.slice(5).replace('-', '.'))}</small></button>`;
  }
  html += `<button class="cal-btn" id="calBtn" aria-label="打开日历选日期"><svg viewBox="0 0 24 24"><rect x="3" y="4.5" width="18" height="16" rx="2"/><path d="M3 9h18M8 2.5v4M16 2.5v4"/></svg>日历</button>`;
  // 「全部日期」补齐期间给进度：ST.dayLoad 由 _loadAll 维护（loaded==total 时自动消失）
  const dl = ST.dayLoad;
  if (dl && dl.total > 1 && dl.loaded < dl.total) {
    const pc = Math.round((dl.loaded / dl.total) * 100);
    html += `<span class="day-prog" aria-live="polite"><b class="trk"><i style="width:${pc}%"></i></b>载入 ${dl.loaded}/${dl.total} 天${dl.fail ? ` · 失败 ${dl.fail}` : ''}</span>`;
  }
  box.innerHTML = html;
}

/* ───────── 概览 ───────── */
function wilsonCI(h, n) {
  const z = 1.96, p = h / n, dd = 1 + z * z / n, cc = (p + z * z / (2 * n)) / dd;
  const hw = z * Math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / dd;
  return [Math.round(Math.max(0, cc - hw) * 100), Math.round(Math.min(1, cc + hw) * 100)];
}
function cumLine() {
  const ch = ST.ch;
  if (ch === 'par') return '<div class="cum-line">组票视图不做跨频道合并命中率——各频道全库累积请切到对应频道页看</div>';
  const c = (ST.data.channels || {})[ch];
  if (!c || c.rate == null) return '<div class="cum-line">全库累积：本频道暂无可判定完场</div>';
  const wt = (c.watch && c.watch.n)
    ? `<div class="cum-line" style="opacity:.85">观望过滤 ${c.watch.n} 场（本频道方向冲突 一致度 &lt; ${c.cns_th}，若推只中 <b>${pf(c.watch.rate)}</b>）<small>——已从中剔除，不计入上方命中率</small></div>`
    : '';
  return `<div class="cum-line">全库累积 <b>${pf(c.rate)}</b>（${c.hit}/${c.n} 场判定）<small>——单日样本小，长期水平看这行</small></div>` + wt;
}
function ydayLine() {
  const ch = ST.ch === 'par' ? ST.par.chan : ST.ch;
  if (ch === 'ov') return '';
  const PV = ST.data.parlay_view || {};
  const R = ((PV.review || {}).ch || {})[ch];
  if (!R) return '';
  const d = (PV.review || {}).date || '';
  const attr = ` class="cum-line yday-link" data-yday="${esc(d)}" role="button" tabindex="0" style="cursor:pointer" title="点击切到 ${esc(d)}"`;
  if (!R.decided) return `<div${attr}>昨日(${esc(d.slice(5))})复盘：判定 0 · 观望 ${R.wait || 0} · 完场 ${R.done || 0}（无方向判定）</div>`;
  const ci = R.ci ? `（${pf(R.rate)} · 95%CI ${R.ci[0]}~${R.ci[1]}%）` : pf(R.rate);
  return `<div${attr}>昨日(${esc(d.slice(5))})复盘 <b>${R.hit}/${R.decided}</b> 判定${ci} · 观望 ${R.wait || 0} · 完场 ${R.done || 0}</div>`;
}
function ovChartHTML() {
  const ch = ST.ch;
  if (ch === 'ov' || ch === 'par' || ch === 'tg') {
    return '<div class="ov-chart-head"><b>近 14 天</b><small>该频道无方向判定，命中率曲线只在北单 / 胜负过关 / 竞足 下有</small></div>';
  }
  const dyRows = ((ST.data.daily || {}).rows) || [];
  if (!dyRows.length) {
    return '<div class="ov-chart-head"><b>近 14 天命中率</b><small>后端 daily 逐日战绩块未到位 · 下拉刷新重试</small></div>';
  }
  /* 数据源 = 后端 daily 块（候补⑨）：首屏就能画，不必等历史日块；前端不重算 */
  const dyBy = {};
  dyRows.forEach(r => { if (r && r.d) dyBy[r.d] = r; });
  // 图表窗口锚「有数据的那天」（meta.today），不用系统时钟：
  // 否则隔天打开会把最后一个有结算的日推到窗口最左、右端多出一格空点。
  const t = dataDay(), days = [];
  for (let i = 13; i >= 0; i--) days.push(shiftDate(t, -i));
  const pts = days.map(iso => {
    const c = (((dyBy[iso] || {}).ch) || {})[ch] || null;
    const n = (c && c.n) || 0, hit = (c && c.hit) || 0;
    return { iso, n, jd: n, hit, rate: (c && c.rate != null) ? Math.round(c.rate) : null };
  });
  const W = 560, H = 140, pad = 24, iw = W - pad * 2, ih = H - pad * 2;
  const maxN = Math.max(1, Math.max.apply(null, pts.map(p => p.jd || p.n || 0)));
  const x = i => pad + (pts.length <= 1 ? 0 : (i / (pts.length - 1)) * iw);
  const yRate = r => pad + ih - (r / 100) * ih;
  let line = '', lastX = null;
  pts.forEach((p, i) => { if (p.rate == null) return; line += (lastX == null ? 'M' : 'L') + x(i).toFixed(1) + ' ' + yRate(p.rate).toFixed(1) + ' '; lastX = x(i); });
  let bars = '', dots = '', hitareas = '';
  pts.forEach((p, i) => {
    const bw = iw / pts.length * 0.62, bh = (p.jd / maxN) * ih * 0.5, bx = x(i) - bw / 2, by = H - pad - bh;
    if (p.jd) bars += `<rect x="${bx.toFixed(1)}" y="${by.toFixed(1)}" width="${bw.toFixed(1)}" height="${bh.toFixed(1)}" rx="2" fill="oklch(0.86 0.055 258 / .5)"/>`;
    if (p.rate != null) dots += `<circle cx="${x(i).toFixed(1)}" cy="${yRate(p.rate).toFixed(1)}" r="2.6" fill="var(--blue)"/>`;
    const cw = iw / pts.length, cx = pad + i * cw;
    hitareas += `<rect x="${cx.toFixed(1)}" y="${pad}" width="${cw.toFixed(1)}" height="${ih}" fill="transparent" data-d="${p.iso}" style="cursor:pointer"><title>${p.iso}${p.rate != null ? ' · 命中率 ' + p.rate + '%' : ''}</title></rect>`;
  });
  const nh = pts.reduce((a, p) => a + p.hit, 0), nj = pts.reduce((a, p) => a + p.jd, 0);
  const tot = nj ? Math.round(nh / nj * 100) : null;
  return `<div class="ov-chart-head"><b>近 14 天命中率</b><small>${nj ? '判定 ' + nh + '/' + nj + ' · ' + tot + '%' : '近 14 天无可判定完场'}　柱=当日判定样本量</small></div>`
    + `<svg viewBox="0 0 ${W} ${H}" preserveAspectRatio="none">`
    + `<line x1="${pad}" y1="${pad + ih}" x2="${W - pad}" y2="${pad + ih}" stroke="var(--line)" stroke-width="1"/>`
    + `<line x1="${pad}" y1="${pad}" x2="${W - pad}" y2="${pad}" stroke="var(--line)" stroke-width=".5" stroke-dasharray="3 4"/>`
    + bars + (line ? `<path d="${line}" fill="none" stroke="var(--blue)" stroke-width="2" stroke-linejoin="round" stroke-linecap="round"/>` : '') + dots + hitareas
    + `<text class="lbl" x="${pad}" y="${H - pad + 12}">${days[0].slice(5)}</text>`
    + `<text class="lbl" x="${W - pad}" y="${H - pad + 12}" text-anchor="end">${days[days.length - 1].slice(5)}</text>`
    + `<text class="lbl" x="${pad}" y="${pad - 6}">100%</text>`
    + `<text class="lbl" x="${pad}" y="${pad + ih}">0%</text></svg>`;
}
function dailyHTML() {
  const dy = ST.data.daily || null;
  const rows = (dy && dy.rows) || [];
  if (!rows.length) return '';
  const chKey = ST.ch;
  const head = t => `<div class="ov-chart-head"><b>近 ${rows.length} 天逐日战绩</b><small>${t}</small></div>`;
  if (chKey === 'ov' || chKey === 'par' || chKey === 'tg') {
    return head('该频道不统计单频道命中率 · 切 北单 / 胜负过关 / 竞足 看逐日明细');
  }
  const cur = dateOf(ST.date);
  let N = 0, H = 0;
  const body = rows.map(r => {
    const c = (r.ch || {})[chKey] || {};
    const n = c.n || 0, hit = c.hit || 0;
    N += n; H += hit;
    const rate = n ? Math.round(hit / n * 100) : null;
    const on = (cur && cur !== 'all' && r.d === cur) ? ' on' : '';
    return `<button class="dy-row${on}" data-d="${esc(r.d)}" title="${esc(r.d)} · 场次 ${r.m || 0} · 判定 ${n} · 命中 ${hit}">`
      + `<span class="dy-d tabular">${esc(r.d.slice(5))}</span>`
      + `<span class="dy-n tabular">${n || '—'}</span>`
      + `<span class="dy-h tabular">${hit || '—'}</span>`
      + `<span class="dy-p tabular">${rate == null ? '—' : rate + '%'}</span>`
      + `<span class="dy-bar"><i style="width:${rate || 0}%"></i></span></button>`;
  }).join('');
  const tot = N ? Math.round(H / N * 100) : null;
  return head(`${esc((CH[chKey] || {}).name || chKey)} · ★1~★5 已结算 · 判定 ${N} · 命中 ${H}${tot == null ? '' : ' · 合计 ' + tot + '%'} · 点某天看当日场次`)
    + `<div class="dy-list"><div class="dy-row dy-head"><span class="dy-d">日期</span><span class="dy-n">判定</span>`
    + `<span class="dy-h">命中</span><span class="dy-p">命中率</span><span class="dy-bar"></span></div>${body}</div>`;
}
function focusHTML() {
  const t = ST.data.today || {};
  const top = (t.top || []).filter(x => (x.star || 0) >= FOCUS_MIN_STARS).slice(0, 5);
  const tDate = t.date || '';
  const selD = dateOf(ST.date);
  const offFocus = !!(selD && selD !== 'all' && tDate && selD !== tDate);   // 所选日期 ≠ 重点锚定日
  const offTag = offFocus ? `　<span style="color:var(--warn,#b45309);font-weight:600">实时重点 · 与所选日期 ${esc(selD.slice(5))} 无关</span>` : '';
  const head = `<div style="display:flex;align-items:baseline;gap:8px;margin:12px 0 8px;flex-wrap:wrap"><b style="font-size:.92rem">今日重点</b><small style="color:var(--ink-3);font-size:.72rem">${esc(tDate.slice(5))} · 已剔除观望 · ≥${FOCUS_MIN_STARS}星 · 概率优先 Top ${top.length}${offTag}</small></div>`;
  const noteOff = offFocus ? `<p style="margin:-4px 0 6px;color:var(--ink-3);font-size:.72rem">这块锚定真实「今天」（${esc(tDate)}）的实时重点，不随上方所选日期切换；看某历史日的场次请用下面列表。</p>` : '';
  if (!top.length) return head + noteOff + `<div style="color:var(--ink-3);font-size:.8rem;padding:8px 2px">今日暂无高星明确场次（已剔除观望场）· 可切日期或看下方列表。</div>`;
  const rows = top.map(it => {
    const chName = (CH[it.ch] || {}).name || it.ch;
    const p = it.p || [];
    const cov = it.ch === 'hg' ? (it.dir === '主' ? p[0] : p[1]) : (it.ch === 'jz' ? null : null);
    return `<button class="focus-item" style="display:grid;grid-template-columns:44px 1fr auto;gap:10px;align-items:center;width:100%;text-align:left;padding:8px 10px;border:1px solid var(--line);border-radius:10px;background:transparent;cursor:pointer;font:inherit" data-fid="${esc(it.id)}" data-fch="${esc(it.ch)}">`
      + `<span style="font-size:.72rem;color:var(--ink-3)">${esc(dispTime(it.t))}</span>`
      + `<span style="min-width:0"><b style="font-weight:700">${esc(it.h)}</b> <span style="color:var(--ink-3)">vs</span> <b style="font-weight:700">${esc(it.a)}</b>`
      + `<span style="display:block;color:var(--ink-3);font-size:.72rem;margin-top:2px">${esc(chName)} · ${esc(dirTxt(it.ch, it.dir))}${it.ht ? ' · 盘口 ' + esc(it.ht) : ''} · ${esc(it.lg || '')}${it.pend ? ' · 待结算' : ''}</span></span>`
      + `<span style="white-space:nowrap;font-size:.8rem">${starInline(it.star || 0)}</span></button>`;
  }).join('');
  return head + noteOff + `<div id="focusList" style="display:grid;gap:6px">${rows}</div>`
    + `<p style="margin:8px 0 0;color:var(--ink-3);font-size:.72rem">点任一场跳到该频道并打开 AI 推演；仅列非观望、≥${FOCUS_MIN_STARS} 星；第一条为最高概率（单关首选）。</p>`;
}

/* 2026-12-29 round-3 F10：星级刻度不解释，缺档看着像数据缺失 → 展开态给档位图例 */
function starLegendHTML() {
  const chKey = ST.ch === 'par' ? ST.par.chan : ST.ch;
  const chSum = ((ST.data || {}).channels || {})[chKey] || {};
  const st = chSum.stars || {};
  const row = [5, 4, 3, 2, 1].map(n => {
    const o = st[String(n)] || {};
    const nTxt = (o.n == null || o.n === 0) ? '<b>不出档</b>' : `<b>${o.n}</b> 场 · ${o.rate == null ? '—' : o.rate + '%'}`;
    return `<div class="stlg-row${(o.n == null || o.n === 0) ? ' off' : ''}"><span class="stlg-star">${'★'.repeat(n)}</span><span class="stlg-n">${nTxt}</span></div>`;
  }).join('');
  const rule = ((ST.data || {}).star_rule || {}).text || '';
  return `<div class="stlg"><div class="stlg-head">本频道星级刻度（<b>${esc((CH[chKey] || {}).name || chKey)}</b>）</div>${row}`
    + `<div class="stlg-note">「不出档」= 当前规则下该档位阈值高于地板且区间为空，或整档被撤回（不是数据缺失）；★ 是赛前信息刻度，不是命中率承诺。</div>`
    + (rule ? `<div class="stlg-rule">${esc(rule)}</div>` : '') + `</div>`;
}

function renderOverview() {
  const chKey = ST.ch;
  const isDirCh = chKey === 'bd' || chKey === 'hg' || chKey === 'jz';
  const d = dateOf(ST.date);
  const list = isAll() ? rowsFor(chKey === 'par' ? ST.par.chan : chKey) : rowsFor(chKey === 'par' ? ST.par.chan : chKey).filter(r => r.d === d);
  const done = list.filter(isFin).length;
  const chObj = CH[chKey] || CH.bd;
  const isPar = chKey === 'par';
  /* 2026-12-29 round-3 F12/F11：折叠态只写场次数等于没有信息，命中率又只在展开后才可见
     → 摘要行带「本频道累计命中率」与「当日最高星」，折叠也能读到关键结论 */
  const chSum = ((ST.data || {}).channels || {})[chKey === 'par' ? ST.par.chan : chKey] || {};
  const sumTxt = (chSum.rate != null)
    ? ` · 累计命中 ${chSum.rate}% (${chSum.hit}/${chSum.n})` : ' · 累计命中 —';
  const maxStar = list.reduce((mx, r) => { const b = chOf(r, chKey === 'par' ? ST.par.chan : chKey); return (b && b.star > mx) ? b.star : mx; }, 0);
  $('#ovMini').textContent = `${isAll() ? '近 ' + ((ST.data.meta || {}).days || 40) + ' 天' : (d || '').slice(5)} · ${list.length} 场 · 完场 ${done}${maxStar ? ' · 最高 ★' + maxStar : ''}${sumTxt}`;
  $('#ovLead').innerHTML = isPar
    ? `串关是<b>视图层组票</b>：按各频道独立引擎算出的方向取腿成串（后端 parlay_view），<b>不统计单频道命中率</b>，也不会把四个频道的腿合在一起算准确率；要看命中率请切 北单 / 胜负过关 / 竞足。`
    : `当前频道 <b>${esc(chObj.name)}</b>：${esc(chObj.note)} 切频道会按该引擎<b>重新计算</b>，不复用其它频道结论；各频道命中率独立统计，不合并。`;
  $('#ovTags').innerHTML = isPar
    ? `<span class="tag neutral">视图层组票 · 独立口径</span><span class="tag">观望场次不入串关</span><span class="tag neutral">后端算 · 前端只展示</span><span class="tag">覆盖概率 ≠ 中奖率</span>`
    : `<span class="tag neutral">${esc(chObj.name)} · 独立口径</span><span class="tag">观望场次不入串关</span><span class="tag neutral">后端算 · 前端只展示</span><span class="tag">覆盖概率 ≠ 中奖率</span>`;
  let hits = 0, miss = 0, watch = 0, avoidN = 0;
  if (isDirCh) {
    list.forEach(r => {
      const b = chOf(r, chKey); if (!b) return;
      const bd = badgeOf(b);
      if (b.watch) { if (isFin(r)) avoidN++; return; }   // 后端判定的观望场次: 不计入当日命中率
      if (b.hit == null) { if (isFin(r)) watch++; return; }
      if (bd === 'hit') hits++; else miss++;
    });
  }
  const judged = hits + miss;
  const pctCell = judged < 10 ? '—' : Math.round(hits / judged * 100) + '%';
  const pctNote = !judged ? (isDirCh ? '本频道命中率' : '本频道无方向判定') : (judged < 10 ? '判定<10 · 样本不足' : '命中率 · 95%CI ' + wilsonCI(hits, judged).join('~') + '%');
  $('#metrics').innerHTML = isPar
    ? `<div class="metric hi"><b class="tabular">${list.length}</b><small>${isAll() ? '全部场次' : '当日场次'} · ${esc((CH[ST.par.chan] || {}).name || ST.par.chan)}</small></div>`
      + `<div class="metric"><b class="tabular">${done}</b><small>已完场</small></div>`
      + `<div class="metric"><b class="tabular">—</b><small>视图层组票 · 不统计单频道命中</small></div>`
      + `<div class="metric"><b class="tabular">—</b><small>命中率只在 北单 / 胜负过关 / 竞足 下统计</small></div>`
      + cumLine() + ydayLine()
    : `<div class="metric hi"><b class="tabular">${list.length}</b><small>${isAll() ? '全部场次' : '当日场次'}</small></div>`
      + `<div class="metric"><b class="tabular">${done}</b><small>已完场</small></div>`
      + `<div class="metric"><b class="tabular">${hits}</b><small>${esc(chObj.name)}命中 / 判定 ${judged}${isDirCh ? ' · 待定 ' + watch + ' · 观望 ' + avoidN : ''}</small></div>`
      + `<div class="metric"><b class="tabular">${pctCell}</b><small>${pctNote}</small></div>`
      + cumLine() + ydayLine();
  $('#ovChart').innerHTML = ovChartHTML();
  let lgBox = $('#starLegendBox');
  if (!lgBox) { lgBox = document.createElement('div'); lgBox.id = 'starLegendBox'; const a = $('#ovChart'); a.parentNode.insertBefore(lgBox, a.nextSibling); }
  lgBox.innerHTML = starLegendHTML();
  const anchor = $('#ovChart');
  let box = $('#focusBox');
  if (!box) { box = document.createElement('div'); box.id = 'focusBox'; anchor.parentNode.insertBefore(box, anchor.nextSibling); }
  box.innerHTML = focusHTML();
  let dyBox = $('#dailyBox');
  if (!dyBox) { dyBox = document.createElement('div'); dyBox.id = 'dailyBox'; box.parentNode.insertBefore(dyBox, box.nextSibling); }
  dyBox.innerHTML = dailyHTML();
  $('#ovToggle').innerHTML = ($('#overview').classList.contains('open') ? '收起' : '展开') + ' <span class="arw">▾</span>';
}

/* ───────── 卡片 ───────── */
function probBlocks(r) {
  const ch = ST.ch, b = chOf(r, ch);
  if (!b) return '';
  if (ch === 'tg') {
    const pick = (b.g || []).map(g => g[0]);
    return distBlock(r.dist, pick);
  }
  if (ch === 'bd') {
    const p = (b.p || []).slice(0, 3);
    const twoWay = p.length === 3 && Math.round((p[1] || 0) * 100) === 0;
    const hcv = hcTxt(b.h);
    return triBlock('让球胜平负（北单' + (hcv ? ' ' + hcv : '') + '）', '', twoWay ? [p[0], p[2]] : p, twoWay ? ['让胜', '让负'] : ['让胜', '让平', '让负']);
  }
  if (ch === 'hg') {
    const hcv = hcTxt(b.h);
    return triBlock('胜负过关' + (hcv ? '（' + hcv + '）' : ''), '', b.p || [], ['主胜', '客胜']);
  }
  if (ch === 'hk') {
    const od = (b.odds || []).map(num).join(' / ');
    return triBlock('', '', b.p || [], ['主胜', '平', '客胜']);
  }
  if (ch === 'jz') {
    const hc = b.hcp || {};
    /* 2026-12-11 用户要求去噪：竞足只留标题与概率条，「LGBM 头部差 …」「亚盘…整数化 → 泊松三向」不显示 */
    /* 2026-12-19 竞彩官方赔率（后端 markets.jz.odds/odds_rq）：标题右侧标注，缺则留空 */
    const fmtOd = a => {
      const v = (a || []).map(Number).filter(x => x > 1);
      return v.length === 3 ? '竞彩官方 ' + v.map(x => x.toFixed(2)).join(' / ') : '';
    };
    const sv = (hc.p && hc.p.length === 3)
      ? triBlock('让球胜平负（' + hcTxt(hc.h) + '）', fmtOd(b.jrd), hc.p, ['让胜', '让平', '让负'])
      : '';
    return triBlock('竞足胜平负', fmtOd(b.jod), b.p3 || [], ['主胜', '平', '客胜']) + sv;
  }
  return triBlock('竞足三向', '', b.p3 || [], ['主胜', '平', '客胜']);
}
function cardHTML(r) {
  const b = chOf(r, ST.ch) || (ST.ch === 'ov' ? ovSynth(r) : {});
  const rkH = (ST.rank && r.hr != null) ? `<span class="rk">[${r.hr}]</span>` : '';
  const rkA = (ST.rank && r.ar != null) ? `<span class="rk">[${r.ar}]</span>` : '';
  const favOn = ST.watch.has(r.id) ? 'on' : '';
  const badge = isObs(r, b) ? 'obs' : badgeOf(b);
  const cov = probOf(ST.ch, b);
  const dchip = ST.ch === 'tg' ? ('首推 ' + (b.d || '8 选 3')) : dirTxt(ST.ch, b.d);
  const neg = ST.ch !== 'tg' && (String(b.d || '').indexOf('客') >= 0 || b.d === '让负');
  /* 2026-12-08 用户要求: 卡片不再显示 盘口/λ/欧赔/LGBM原始概率(0.454,0.285,0.261)/数据源;
     HKJC 固定赔率也有波动、同样不上面板 → 卡片这一行彻底置空, 全部数据都在「AI 推演」抽屉里看。
     metaline 变量保留给模板用, 恒为空串即不产出 div。 */
  const metaline = '';
  const watched = !!b.watch;
  return `<article class="card${watched ? ' watch' : ''}" data-id="${esc(r.id)}" data-badge="${badge}"${watched ? ` data-watch="1" title="观望：本频道与其他频道胜负方向矛盾(一致度 ${r.cns})，本次不推荐、不成票"` : ''} tabindex="0" role="button" aria-label="${esc(r.h)} 对 ${esc(r.a)}，查看 AI 推演">
    <div class="card-top">
      <button class="fav ${favOn}" data-fav="${esc(r.id)}" aria-label="关注">★</button>
      <span class="no">${esc(noOf(r))}</span>
      <span class="league">${esc(r.lg || '')}</span>
      ${watched ? '<span class="wtag">观望</span>' : ''}
      ${statusHTML(isFin(r))}
      <span class="time">${dispTime(r.t)}</span>
      ${starHTML(b.star || 0)}
    </div>
    ${badgeHTML(badge)}
    <div class="fixture">
      <div class="side home">${rkH}<b>${esc(r.h)}</b></div>
      ${scoreHTML(r)}
      <div class="side away"><b>${esc(r.a)}</b>${rkA}</div>
    </div>
    ${metaline}
    ${probBlocks(r)}
    <div class="card-foot">
      <span class="dir-chip ${badge === 'wait' ? 'wait' : (neg ? 'away' : '')}">${esc(dchip)}</span>
      ${cov != null ? `<span class="cover" title="模型对该方向给出的概率，不是市场隐含概率">模型概率 <b>${pct(cov)}</b></span>` : ''}
      <!-- 2026-12-07 体检: 下线「市价 xx」chip。alt 的历史 alpha 是 form_gd 前视造的假象 —
           污染口径 ROI +9.3%±2.1, 按比赛日重算干净口径 −3.3%±2.1 (star5 −1.9% / star3 −5.1%),
           即市场抽水水平, 无 alpha。不再给用户看第二意见方向。 -->
      <button class="ai-btn ai-link" data-ai="${esc(r.id)}">AI 推演 →</button>
    </div>
  </article>`;
}
const SRC_TXT = { beidan_jingcai: '北单·竞彩', jingcai: '竞彩', beidan: '北单', hkjc: '香港马会', titan007: '球探', pin: '平博' };

/* ───────── 列表 ───────── */
let _listSig = '';
/* 观望场次开关: 默认隐藏(观望=不推荐不成票), 但复盘要逐场核对时能一键展开 */
function renderWatchToggle() {
  const anchor = $('#countPill');
  if (!anchor || !anchor.parentNode) return;
  let btn = $('#watchToggle');
  if (!btn) {
    btn = document.createElement('button');
    btn.id = 'watchToggle';
    btn.className = 'chip';
    btn.style.marginLeft = '6px';
    btn.addEventListener('click', () => {
      ST.showWatch = !ST.showWatch;
      LS.set('v2_showWatch', ST.showWatch ? 1 : 0);
      _listSig = '';
      if (typeof render === 'function') render();
    });
    anchor.parentNode.insertBefore(btn, anchor.nextSibling);
  }
  if (!_hiddenWatch && !ST.showWatch) { btn.style.display = 'none'; return; }
  btn.style.display = '';
  btn.textContent = ST.showWatch ? '收起观望场次' : `显示 ${_hiddenWatch} 场观望`;
  btn.title = ST.showWatch
    ? '观望场次已展开：这些场次本频道不推荐、不进串关票，仅供核对'
    : `本频道另有 ${_hiddenWatch} 场因方向与其他频道冲突被判观望，已从列表剔除（点这里展开查看）`;
}

/* 增量渲染：卡片按 id 缓存 DOM + 内容签名，签名没变直接复用节点、只对变化的卡做 HTML 解析。
   整网格 innerHTML 重建在 48~96 张卡时会把所有节点重新解析一遍并重放动画，切主题/切排序明显掉帧。 */
const _cardEls = new Map();
function _mkCardEl(html) {
  const t = document.createElement('template');
  t.innerHTML = html.trim();
  return t.content.firstElementChild;
}
function _patchGrid(grid, items, tailHTML) {
  if (_cardEls.size > 1200) _cardEls.clear();          // 长时间开着页面时防止缓存无限涨
  const keep = new Set();
  const seq = [];
  for (let i = 0; i < items.length; i++) {
    const it = items[i];
    keep.add(it.id);
    const c = _cardEls.get(it.id);
    if (c && c.sig === it.sig) { c.el.style.animation = 'none'; seq.push(c.el); continue; }
    const el = _mkCardEl(it.html);
    _cardEls.set(it.id, { sig: it.sig, el: el });
    seq.push(el);
  }
  Array.from(_cardEls.keys()).forEach(k => { if (!keep.has(k)) _cardEls.delete(k); });
  for (let i = 0; i < seq.length; i++) {
    if (grid.children[i] !== seq[i]) grid.insertBefore(seq[i], grid.children[i] || null);
  }
  while (grid.children.length > seq.length) grid.removeChild(grid.lastChild);
  if (tailHTML) grid.insertAdjacentHTML('beforeend', tailHTML);
}

function renderList() {
  const grid = $('#grid');
  const list = listFor();
  $('#countPill').textContent = `${list.length} 场`;
  renderWatchToggle();
  if (!list.length) {
    _cardEls.clear();
    grid.innerHTML = `<div class="empty"><div class="glyph">${ST.favOnly ? '☆' : '◷'}</div><b>${ST.favOnly ? '还没有关注的场次' : '这天没有场次'}</b><p>${ST.favOnly ? '点卡片左上角的星标关注感兴趣的对阵，再打开「仅看关注」集中查看。' : '切个日期看看，或用日历选一天。'}</p></div>`;
    return;
  }
  const sig = ST.ch + '|' + ST.date + '|' + ST.sort + '|' + (ST.favOnly ? '1' : '0') + (ST.showWatch ? 'w' : '');
  if (sig !== _listSig) { _listSig = sig; ST.pageSize = PAGE; }
  const shown = Math.min(list.length, ST.pageSize || PAGE);
  const more = shown < list.length ? `<button class="load-more" id="btnMore">加载更多（还有 ${list.length - shown} 场）</button>` : '';
  const items = list.slice(0, shown).map(r => { const html = cardHTML(r); return { id: r.id, sig: html, html: html }; });
  _patchGrid(grid, items, more);
}

/* 历史销售日: 按需拉取该日「按当前引擎重算」的票面文件, 前端只渲染不重算 */
async function pvLoadSnap(d) {
  if (!d || ST.pvSnap[d]) return ST.pvSnap[d] || null;
  try {
    const res = await fetch('data/parlay_hist/' + encodeURIComponent(d) + '.json?v=' + Date.now(), { cache: 'no-store' });
    if (res.ok) ST.pvSnap[d] = await res.json();
  } catch (e) { /* 拉不到则回落最新票面 */ }
  return ST.pvSnap[d] || null;
}

async function pvPick(d) {
  ST.par.view = d || '';
  ST.date = d || 'today';       // 反向同步：选历史销售日 → 顶部日期条跟着走
  ST.pageSize = PAGE;
  if (d) await pvLoadSnap(d);
  render();
  try {
    const u = new URL(location.href);
    if (d) u.searchParams.set('pdate', d); else u.searchParams.delete('pdate');
    history.replaceState(null, '', u.toString());
  } catch (e) {}
}

/* 统一写 URL：date(卡片列表日期) 与 pdate(组票销售日) 各自独立，谁在用谁就带上，互不覆盖 */
function urlQS(extra) {
  const u = new URLSearchParams();
  u.set('tab', ST.ch);
  u.set('date', ST.date);
  if (ST.ch === 'par') {
    u.set('pchan', ST.par.chan); u.set('pn', ST.par.n);
    if (ST.par.view) u.set('pdate', ST.par.view);
  }
  for (const k in (extra || {})) u.set(k, extra[k]);
  return '?' + u.toString();
}

/* 进组票页 / 切串关频道：组票销售日自动对齐顶部日期条（历史日就读该日重算快照），
   用户在别的频道页选了 12-08，切到组票不该还显示今天最新票面。 */
async function syncParDate() {
  if (ST.ch !== 'par') return;
  const dv = dateOf(ST.date);
  const pick = (!dv || dv === 'all' || dv === dataDay()) ? '' : dv;
  if (pick === (ST.par.view || '')) return;
  ST.par.view = pick;
  if (pick) await pvLoadSnap(pick);
}

/* 顶部日期条 → 组票视图跟随: 选历史销售日则读该日重算快照, 选今天/全部则回最新票面 */
function parFollowDate() {
  const dv = dateOf(ST.date);
  const pick = (!dv || dv === 'all' || dv === dataDay()) ? '' : dv;
  ST.par.view = pick;
  const done = () => {
    render();
    try {
      const u = new URL(location.href);
      u.searchParams.set('tab', ST.ch);
      u.searchParams.set('date', ST.date);
      if (pick) u.searchParams.set('pdate', pick); else u.searchParams.delete('pdate');
      history.replaceState(null, '', u.toString());
    } catch (e) {}
  };
  if (pick && !ST.pvSnap[pick]) pvLoadSnap(pick).then(done); else done();
}

/* ───────── 串关（各频道各自成串 · 全部来自后端 parlay_view） ───────── */
function renderParlay() {
  const grid = $('#grid');
  const PVraw = ST.data.parlay_view || {};
  const viewD = ST.par.view || '';
  const vsnap = viewD ? ST.pvSnap[viewD] : null;
  // 历史销售日: 用后端已重算好的当日票面整体替换(前端不做任何计算)
  const PV = vsnap ? Object.assign({}, PVraw, {
    ch: vsnap.ch || {}, base_date: vsnap.date || viewD,
    hist_at: vsnap.generated_at || '',
    base_pending: vsnap.base_pending != null ? vsnap.base_pending : null,
    base_total: vsnap.base_total != null ? vsnap.base_total : null,
    live: false, review: null, replay: [], parlay_hist_view: true
  }) : PVraw;
  const CHN = { jz: '竞足', bd: '北单', hg: '胜负过关', hk: 'HKJC' };
  const ch = CHN[ST.par.chan] ? ST.par.chan : 'hg';
  const nLab = n => n === 5 ? '5串3' : n + '串1';
  const size = [3, 4, 5].indexOf(+ST.par.n) >= 0 ? +ST.par.n : 4;
  const node = (PV.ch || {})[ch] || {};
  const S = (node.sizes || {})[String(size)] || {};
  const T5 = (node.top5 && node.top5.legs && node.top5.legs.length) ? node.top5 : null;
  const R = ((PV.review || {}).ch || {})[ch] || null;
  const revDate = (PV.review || {}).date || '';
  const today = PV.today || '';
  const _baseD = PV.base_date || '';                  // 销售日(分界 12:00)
  const _nodeD = node.date || '';                     // 票面开球日(凌晨场会落在销售日次日)
  const _offD = !!(_baseD && _nodeD && _nodeD > _baseD);
  const dayLab = _nodeD && _nodeD === today ? '今天'
    : (_offD ? `销售日 ${_baseD.slice(5)}（含 ${_nodeD.slice(5)} 凌晨场）` : (_nodeD || ''));
  const chTabs = [...['jz', 'bd', 'hg', 'hk'].map(k => `<button class="parlay-ch${k === ch ? ' on' : ''}" data-pchan="${k}">${CHN[k]}</button>`)].join('');
  const nTabs = [3, 4, 5].map(n => `<button class="parlay-n${n === size ? ' on' : ''}" data-pn="${n}">${nLab(n)}</button>`).join('');
  const gateTxt = node.relaxed ? `门槛 ≥${node.gate_base_p}% · 今日不足 3 腿，已下调至 ${node.min_p}% 取腿`
    : (node.min_p ? `每腿 ≥${node.min_p}% · 星级→概率 · Top5 出 5串3` : `不设概率门槛 · 按概率取顶层 · Top5 出 5串3`);
  $('#countPill').textContent = '组票视图';

  const rsCls = h => h == null ? 'wait' : (h === 1 || h === true ? 'ok' : 'no');
  const rsTxt = h => h == null ? '待结算' : (h === 1 || h === true ? '✓ 命中' : '✗ 未中');
  // 参考页口径：让球盘腿显示「让胜/让负」，不让球腿显示「主胜/客胜」（只做标签，不改数据方向）
  const isHcpLeg = L => !!L.ht && !/^(平手|0|—)$/.test(String(L.ht).trim());
  const legDir = L => {
    const d = String(L.dir == null ? '' : L.dir);
    if (d === '走') return '走盘';
    if (d.charAt(0) === '让') return d;            // 后端已给「让胜/让负」口径，原样显示，不再补「让」
    if (isHcpLeg(L) && (d === '主' || d === '客')) return d === '主' ? '让胜' : '让负';
    return dirTxt(ch, d);
  };
  const legHTML = L => `<div class="leg" data-parleg="${esc(L.id)}" style="cursor:pointer" title="点击查看 AI 推演">
      <div class="lg"><b>${esc(L.h)} vs ${esc(L.a)}</b><small>${esc(L.lg || '')}${L.t ? ' · ' + esc(L.t) : ''}${L.no ? ' · ' + esc(L.no) : ''}${L.ht ? ' · <span class="nw">' + esc(L.ht) + '</span>' : ''}</small></div>
      <span class="pd"><b>${esc(legDir(L))} ${pf(L.cover)}</b>${(L.sp || L.sc) ? `<i>${L.sp ? '@' + num(L.sp) : ''}${L.sp && L.sc ? ' · ' : ''}${L.sc ? esc(L.sc) : ''}</i>` : ''}</span>
      <span class="rs ${rsCls(L.hit)}">${rsTxt(L.hit)}</span>
      <span class="aiarw">›</span>
    </div>`;

  const sdLab = PV.base_date ? (() => {
    // 单一真值：live 时 base_pending 是「未开赛场次」；历史重算时池子收了当日全部场次(=已开赛)，
    //   旧文案把两者混在一句里，才会出现「未开赛 64/64 · 已全部开赛」的自相矛盾。
    const pend = PV.base_pending, tot = PV.base_total;
    let st = '';
    if (tot != null) {
      if (PV.live) st = ` · 未开赛 <b>${pend != null ? pend : tot}</b>/${tot} 场`;
      else st = ` · 该销售日 <b>${tot}</b> 场全部入池（当天已开赛，事后按当前引擎重算回填）`;
    }
    const kick = _offD ? ` · 票面场次开球在 <b>${esc(_nodeD)}</b> 凌晨（归本销售日）` : '';
    return `<div class="pvline">销售日 <b>${esc(PV.base_date)}</b>（分界 ${PV.sales_cutoff != null ? PV.sales_cutoff : 12}:00，此前开球归前一日）${st}${kick}</div>`;
  })() : '';
  const hist = (PVraw.hist || []).slice().reverse();
  const nLg = s => Object.keys(s.legs || {}).reduce((a, k) => a + (+(s.legs[k]) || 0), 0);
  const nTk = s => Object.keys(s.n || {}).reduce((a, k) => a + (+(s.n[k]) || 0), 0);
  // 2026-12-09 用户要求：撤掉「日期条所选 ≠ 组票销售日」提示（组票已自动跟日期，提示冗余）
  const histSel = '';
  const hdr = [sdLab];
  if (!viewD && isAll()) hdr.push(`<div class="pvline">ℹ️ 组票按单个销售日算，日期条选「全部」时下面显示最新销售日（${esc(PVraw.base_date || '—')}）；回看某日点「昨天」或日历里的具体日期</div>`);
  if (viewD && !vsnap) hdr.push(`<div class="pvline warn">⚠️ 销售日 ${esc(viewD)} 没有重算快照，下面显示的是最新票面；点日期条「今天」回最新</div>`);
  // 2026-12-09 用户要求：撤掉「今日组票方案」摘要行（张数/联合概率见下方票面脚注）
  if (S.n) {
    // 摘要行已按用户要求取消，信息由下方票面承担
  } else if (node.rest && size !== 5) {
    hdr.push(`<div class="pvline">${esc(dayLab)}【${CHN[ch]}】其余 ${node.rest} 腿凑不出 ${nLab(size)}</div>`);
  } else if (size !== 5) {
    hdr.push(`<div class="pvline">${esc(dayLab)}【${CHN[ch]}】本频道当日无可成票的腿（空仓）</div>`);
  }
  if (node.relaxed) hdr.push(`<div class="pvline warn">⚠️ ${esc(dayLab)}【${CHN[ch]}】达 ${node.gate_base_p}% 门槛的腿只有 ${node.gate_n != null ? node.gate_n : 0} 条，已下调门槛至 ${node.min_p}% 取前 ${node.legs} 条成票（低于原门槛补位，非达标票）</div>`);
  if (R) {
    hdr.push(`<div class="pvline">昨日(${esc(revDate)})复盘 · 腿级 ${R.hit}/${R.decided} 判定（${pf(R.rate)}${R.ci ? ` · 95%CI ${R.ci[0]}~${R.ci[1]}%` : ''}）· 观望 ${R.wait} 腿 · 当日完场 ${R.done} 场</div>`);
    const marks = (R.tickets || []).map(t => t.ok === true ? '✓' : t.ok === false ? `✗${t.hit_legs}/${t.size}` : '⏳').join(' ');
    hdr.push(`<div class="pvline">该日(${esc(revDate)})按当日规则重放：${R.t_n} 张 ${R.size}串1 · 全中 ${R.t_win}/${R.t_n}${marks ? ' · ' + esc(marks) : ''}——按当日规则重算，非实际票面</div>`);
  }
  // 2026-12-09 用户要求：撤掉「近 7 天模型重放」整行（空仓/全黑太多，占屏）
  const rp = '';

  let t5html = '';
  if (T5 && size === 5) {
    const res5 = T5.ok === true ? '<span class="badge hit">✓ 全中</span>' : T5.ok === false ? '<span class="badge miss">✗ 未中</span>' : '<span class="badge wait">待结算</span>';
    t5html = `<div class="ticket" style="margin-top:12px">
        <div class="ticket-h"><b><span class="tag-pin">置顶</span>【${CHN[ch]}】5 串 ${T5.size}</b><span title="本频道 Top5 复式 ${T5.bets} 注 · ${esc(dayLab)}">Top5 · ${T5.bets} 注</span></div>
        ${T5.legs.map(legHTML).join('')}
        <div class="ticket-f"><b>命中 ${T5.win || 0}/${T5.bets} 注</b> · 已废 ${T5.loss || 0} 注 · 待结算 ${T5.pend || 0} 注 · 每注 2 元，共 ${T5.bets * 2} 元；组合为各注命中腿概率相乘，<b>不是中奖率</b>。</div>
      </div>`;
  }
  const cur = ch === 'hk' ? 'HK$' : '¥';
  const bonusNote = ch === 'jz' ? '（竞足让球为估赔 1/p×0.9，非市场价）' : (ch === 'hk' ? '（HKJC 固定赔率派彩，不另扣返奖）' : ' × 65%（返奖率）');
  const tickets = (S.tickets || []).map((t, i) => {
    // 卡头右侧按参考页口径压短：MM-DD · N 腿；销售日细节放 title，不在卡头挤长句
    const td = t.date || '';
    // 卡头右侧只留「MM-DD · N 腿」；凌晨场等细节走 title，避免窄屏省略号
    const own = `${esc((_baseD || td).slice(5))} · ${t.size} 腿`;
    const ownTip = (td && _baseD && td !== _baseD)
      ? `销售日 ${_baseD}（含 ${td.slice(5)} 凌晨场）`
      : `销售日 ${_baseD || td || ''}`;
    return `<div class="ticket">
      <div class="ticket-h"><b>【${CHN[ch]}】${nLab(t.size)}</b>${S.n > 1 ? `<i class="tkidx">${i + 1}/${S.n}</i>` : ''}<span title="${esc(ownTip)}">${own}</span></div>
      ${(t.legs || []).map(legHTML).join('')}
      <div class="ticket-f"><b>组合覆盖 ${pf(t.cover)}</b> ＝ 各腿概率相乘（假设独立，<b>不是中奖率</b>）<br><b>奖金预估 ${t.bonus != null ? cur + t.bonus : '—（有腿缺 SP）'}</b> ＝ 各腿赔率相乘 × 2${bonusNote}</div>
    </div>`;
  }).join('');
  const body = (t5html + tickets) || `<div class="empty"><div class="glyph">🎟️</div><b>${size === 5 ? '本频道无 5串3' : (T5 && node.rest === 0 && (node.legs || 0) >= size ? '腿已归 5串3' : (node.legs ? '腿不够凑票' : '今日空仓'))}</b><p>${esc(dayLab)}【${CHN[ch]}】${size === 5 ? '没有凑够 5 条够格的腿做 Top5 复式。'
      : (T5 && node.rest === 0 && (node.legs || 0) >= size ? `本频道 ${node.legs} 条腿已被「5串3」置顶卡全部占用，${nLab(size)} 今日没有额外腿可组；切到「5串3」可看那张复式。`
        : '没有够格的腿可组票；可换组票频道或串法。')}</p></div>`;
  grid.innerHTML = `<div class="parlay-head">
      <h3>串关 · 视图层组票（后端 parlay_engine 计算）</h3>
      <p>每场按该频道独立引擎算方向入票；<b>观望不入串、北单让0平手盘已排除</b>；${esc(gateTxt)}。组合概率是各腿概率乘积，<b>不是中奖率</b>。</p>
      <div class="parlay-ctl"><span class="pl-lbl">组票频道</span>${chTabs}<span class="pl-lbl">串法</span>${nTabs}${node.min_p ? `<span class="tag-gate">门槛 ≥${node.min_p}%${node.relaxed ? ' · 已下调' : ''}</span>` : '<span class="tag-gate">不设门槛</span>'}</div>
      <p class="pin-note">7 个视图随时切换：4 个组票频道 × 3 种串法（3串1 / 4串1 / 5串3）。5串3 是本频道 Top5 的复式（10 注），单独一屏。票面奖金为按返奖率折算的预估，<b>不含派奖细则</b>。</p>
    </div>
    <div class="verdict ${node.relaxed ? '' : 'ok'}">${hdr.join('')}</div>
    ${body}`;
}

/* ───────── 概览页的跨频道对照表 ───────── */
function renderOverviewTable() {
  const grid = $('#grid');
  const want = dateOf(ST.date);
  let rows = (ST.data.matches || []).filter(r => isAll() || r.d === want);
  rows = sorted(rows);
  $('#countPill').textContent = `${rows.length} 场`;
  if (!rows.length) {
    /* 懒加载（候补⑨）：那天明细正在拉 → 不报「没有场次」，给一句载入提示 */
    if (ST.dayPending && ST.dayPending === want) {
      grid.innerHTML = `<div class="empty" role="status" aria-live="polite"><div class="glyph">⏳</div><b>该日明细载入中…</b><p>只拉这一天的小块（约 54KB），马上就好。</p></div>`;
      return;
    }
    grid.innerHTML = `<div class="empty"><div class="glyph">◷</div><b>这天没有场次</b><p>切个日期看看，或用日历选一天。</p></div>`;
    return;
  }
  const shown = Math.min(rows.length, ST.pageSize || PAGE);
  const body = rows.slice(0, shown).map(r => {
    const bd = chOf(r, 'bd'), hg = chOf(r, 'hg'), jz = chOf(r, 'jz'), hk = chOf(r, 'hk');
    const OVN = { bd: '北单', hg: '胜负过关', jz: '竞足', hk: 'HKJC' };
    const cell = (ch, b) => {
      /* 2026-12-10 概览四格：内框拆 2×2 小格；让球数挂在频道名后面（如「北单 -1」），下行只放方向+星级 */
      if (!b) return `<div class="ovc"><span class="ovk">${OVN[ch]}</span><span class="ovv"><span style="color:var(--ink-3)">—</span></span></div>`;
      /* 2026-12-09 「加一个让球数」：概览行也在玩法前标出该频道押的让球线（后端值，不换算） */
      const hv = ch === 'jz' ? hcTxt((b.hcp || {}).h) : hcTxt(b.h);
      return `<div class="ovc"><span class="ovk">${OVN[ch]}${hv ? ' <i class="ovh">' + esc(hv) + '</i>' : ''}</span><span class="ovv">`
        + `<span class="dir-chip ${badgeOf(b) === 'wait' ? 'wait' : (String(b.d || '').indexOf('客') >= 0 ? 'neg' : '')}">${esc(dirTxt(ch, b.d))}</span>`
        + (b.star != null ? `<span class="ovs">${starInline(b.star)}</span>` : '')
        + `</span></div>`;
    };
    return `<article class="card ov-row" data-id="${esc(r.id)}" tabindex="0" role="button" aria-label="${esc(r.h)} 对 ${esc(r.a)}，查看 AI 推演" style="padding:12px 14px">
      <div class="card-top"><span class="no">${esc(noOf(r))}</span><span class="league">${esc(r.lg || '')}</span>${statusHTML(isFin(r))}<span class="time">${dispTime(r.t)}</span></div>
      <div class="fixture"><div class="side home"><b>${esc(r.h)}</b></div>${scoreHTML(r)}<div class="side away"><b>${esc(r.a)}</b></div></div>
      <div class="ov-grid">
        ${cell('bd', bd)}${cell('hg', hg)}${cell('jz', jz)}${cell('hk', hk)}
      </div>
    </article>`;
  }).join('');
  const more = shown < rows.length ? `<button class="load-more" id="btnMore">加载更多（还有 ${rows.length - shown} 场）</button>` : '';
  grid.innerHTML = body + more;
}

/* ───────── 抽屉 ───────── */
function factorRow(lab, f, note) {
  const rate = f && f.rate != null ? pf(f.rate) : '—';
  const n = f && f.n != null ? f.n + ' 场' : '无样本';
  return `<div class="kv"><b>${esc(lab)}</b><span>${rate} <span style="color:var(--ink-3)">· ${esc(n)}${note ? ' · ' + esc(note) : ''}</span></span></div>`;
}
function drawerHTML(r) {
  const rowsCh = Object.keys(CH).filter(k => r[k]);
  const cur = rowsCh.indexOf(ST.ch) >= 0 ? ST.ch : rowsCh[0];
  const b = r[cur] || {};
  const F = ST.data.factors || {};
  const others = rowsCh.filter(k => k !== cur).map(k => {
    const ob = r[k];
    const p = probOf(k, ob);
    let extra = '';
    if (k === 'tg' && ob.g) extra = ob.g.map(g => `${g[0]}球 ${pct(g[1])}`).join(' / ');
    else extra = `${dirTxt(k, ob.d)} ${p != null ? pct(p) : ''}`;
    const obStar = ob.star != null ? ' · ' + starInline(ob.star) : '';
    return `<div class="kv"><b>${esc((CH[k] || {}).name || k)}</b><span>${esc(extra)}${obStar}</span></div>`;
  }).join('');
  const sim = (r.sim || []).slice(0, 5).map(s => `<div class="sim-row"><b>${esc(s.h)}</b><span>vs</span><span>${esc(s.a)}</span><span style="flex:1"></span><span>${esc(s.sc || '')}</span>${s.sim != null ? `<span>相似 ${(s.sim * 100).toFixed(0)}%</span>` : ''}</div>`).join('');
  const p = probOf(cur, b);
  const score = scoreParts(r);
  const chObj = CH[cur] || {};
  const badge = badgeOf(b);
  const wnote = b.watch
    ? `<div class="cum-line" style="color:#8a6d3b">观望场次：本频道与其他频道胜负方向矛盾（一致度 ${r.cns}，低于本频道门槛），该频道<b>不推荐、不进串关票</b>；实测该子集命中率显著低于频道均值，故仅留档核对。</div>`
    : '';
  let body = `<div class="d-fixture">${esc(r.h)} <span>${score ? score[0] + '-' + score[1] : 'vs'}</span> ${esc(r.a)}</div>
    <div class="d-sub">${esc(r.lg || '')}${(cur === 'hk' || cur === 'tg') ? '' : (r.bn ? ' · 北单 ' + esc(r.bn) : '') + (r.jn ? ' · 竞彩 ' + esc(r.jn) : '')} · ${esc(r.d || '')} ${dispTime(r.t)} · ${isFin(r) ? '已完场' : '待开赛'} · ${esc(chObj.name || '')}独立口径</div>
    ${wnote}
    <div class="detail-meta">${b.ht ? '盘口 ' + esc(b.ht) : (b.h != null ? '盘口 ' + sgnHcap(b.h) : '无盘口')}${r.lam != null ? ' · λ ' + num(r.lam) : ''}${r.od && r.od.length === 3 ? ' · 欧赔 ' + r.od.map(num).join(' / ') : ''}</div>

    <div class="d-sec"><h4>模型结论</h4>
      <div class="kv"><b>方向</b><span>${esc(dirTxt(cur, b.d))}${p != null ? ' · 覆盖概率 <em>' + pct(p) + '</em>' : ''} <span style="color:var(--ink-3)">（规则估计值，不是中奖率）</span></span></div>
      ${b.star != null ? `<div class="kv"><b>信心星级</b><span>${starInline(b.star)} · ${b.star}/5（赛前信息刻度，不是命中率）</span></div>` : ''}
      <div class="kv"><b>命中核对</b><span>${badge === 'hit' ? '<em>✓ 落在覆盖档内</em>' : (badge === 'miss' ? '<span style="color:var(--miss);font-weight:700">✗ 未覆盖</span>' : (isObs(r, b) ? '★0 观望 · 不计判定（不计入战绩）' : '待开赛 / 待核对 · 不判定'))}</span></div>
      ${b.gap != null ? `<div class="kv"><b>LGBM 头部差</b><span>${num(b.gap)}（竞足评星口径）</span></div>` : ''}
      ${b.odds ? `<div class="kv"><b>${cur === 'hk' ? '固定赔率' : '赔率'}</b><span>${b.odds.map(num).join(' / ')} <span style="color:var(--ink-3)">${cur === 'hk' ? 'HKJC 自身赔率，随行情波动' : '仅展示有效值'}</span></span></div>` : ''}
      ${b.water != null ? `<div class="kv"><b>水位</b><span>${num(b.water)} <span style="color:var(--ink-3)">非赔率</span></span></div>` : ''}
      ${b.up ? `<div class="kv"><b>升水方向</b><span>${esc(b.up)}</span></div>` : ''}
    </div>

    <div class="d-sec"><h4>${esc(chObj.name || '')} 概率分布（后端原值）</h4>${probBlocks(r) || '<div style="color:var(--ink-3);font-size:.8rem">本频道无分布字段</div>'}</div>

    <div class="d-sec"><h4>因子历史命中率（后端净值）</h4>
      ${factorRow('LGBM 三向同向', F.lgbm_on, '')}
      ${factorRow('LGBM 三向反向', F.lgbm_off, '')}
      ${factorRow('深盘(≥1.5)买上盘', F.depth_fav, '半球基准偏高，深盘需降级')}
      ${F.gap_lt05 ? factorRow('竞足头部差 <0.05', F.gap_lt05, '') : ''}
      <div class="warn" style="margin-top:9px">星级和「净值 / 来源」全部由后端算好写进 JSON，前端不重算泊松、不设阈值。</div>
    </div>

    ${others ? `<div class="d-sec"><h4>同场其他频道口径</h4>${others}</div>` : ''}
    <!-- 2026-12-07 体检: 下线「相似历史场次」块。团队相似比赛对赛果无单调信号 —
         相似度 1.0 档同向率 42.8%(全档最低), 各档无趋势, 纯装饰。
    <div class="d-sec"><h4>相似历史场次</h4>${sim}</div>
    -->
    ${r.warn ? `<div class="d-sec"><h4>提示</h4><div class="warn">${esc(r.warn)}</div></div>` : ''}
    <div class="d-sec"><h4>操作</h4>
      <button class="icon-btn" data-watch="${esc(r.id)}" style="${ST.watch.has(r.id) ? 'border-color:var(--blue);color:var(--blue)' : ''}">${ST.watch.has(r.id) ? '★ 已关注' : '☆ 关注这场'}</button>
    </div>`;
  return body;
}
function openDrawer(id) {
  ST.openId = id;
  const r = (ST.data.matches || []).find(x => x.id === id);
  if (!r) return;
  const chObj = CH[ST.ch] || CH.bd;
  $('#dTitle').textContent = (ST.ch === 'ov' || ST.ch === 'par' ? 'AI 模型推演' : chObj.name + ' · AI 推演');
  $('#dBody').innerHTML = drawerHTML(r);
  $('#scrim').classList.add('on');
  $('#drawer').classList.add('on');
  $('#drawer').setAttribute('aria-hidden', 'false');
  history.replaceState(null, '', urlQS({ id: id }));
}

/* ───────── 导入 / 导出（只影响关注与筛选，不动模型数据） ───────── */
function openModal() {
  const dump = JSON.stringify({
    v: 2, exported: todayStr(), watch: Array.from(ST.watch),
    filters: { tab: ST.ch, date: ST.date, sort: ST.sort, rank: ST.rank, favOnly: ST.favOnly }
  }, null, 1);
  $('#mBody').innerHTML = `<textarea id="impText" placeholder="粘贴之前导出的 JSON" style="width:100%;min-height:180px;font:inherit;font-size:.8rem;padding:10px;border-radius:10px;border:1px solid var(--line);background:transparent;color:var(--ink)">${esc(dump)}</textarea>
    <div style="display:flex;gap:8px;flex-wrap:wrap;margin-top:10px">
      <button class="icon-btn" id="impApply" style="border-color:var(--blue);color:var(--blue)">应用导入</button>
      <button class="icon-btn" id="impCopy">复制当前</button>
      <button class="icon-btn" id="impReset">清空关注</button>
    </div>
    <div class="warn" style="margin-top:10px">导入内容只影响「关注列表」和筛选条件，不改任何模型数据。关注列表存在本机浏览器里。</div>`;
  $('#scrim').classList.add('on');
  $('#modal').classList.add('on');
  $('#modal').setAttribute('aria-hidden', 'false');
}
function applyImport(txt) {
  let o;
  try { o = JSON.parse(txt); } catch (e) { toast('JSON 解析失败，检查格式'); return; }
  const ids = Array.isArray(o) ? o : (o.watch || []);
  ST.watch = new Set(ids.map(String));
  LS.set('v2_watch', Array.from(ST.watch));
  const f = o.filters || {};
  if (f.tab && DIRKEYS.indexOf(f.tab) >= 0) ST.ch = f.tab;
  if (f.date) ST.date = f.date;
  if (f.sort) ST.sort = f.sort;
  if (f.rank != null) ST.rank = !!f.rank;
  if (f.favOnly != null) ST.favOnly = !!f.favOnly;
  ST.pageSize = PAGE;
  toast(`已导入：关注 ${ST.watch.size} 场`);
  closeAll();
  render();
}

/* ───────── 吸顶三层高度同步 ─────────
   topbar / 频道Tab / 日期条 三层都是 position:sticky，靠 --stick-top / --channels-h / --dates-h
   依次叠加。高度随内容变化（换频道、换日期后 chip 数量变），所以用 ResizeObserver 实时量，
   不能只在初始化/resize 时算一次，否则层叠会互相盖住。 */
function syncStick() {
  const de = document.documentElement;
  const H = el => (el ? Math.round(el.getBoundingClientRect().height) : 0);
  de.style.setProperty('--stick-top', H(document.querySelector('.topbar')) + 'px');
  de.style.setProperty('--channels-h', H(document.getElementById('channels')) + 'px');
  de.style.setProperty('--dates-h', H(document.getElementById('dates')) + 'px');
}
let _roStick = null;
function watchStick() {
  if (typeof ResizeObserver !== 'function') {
    window.addEventListener('resize', syncStick);
    window.addEventListener('orientationchange', syncStick);
    return;
  }
  if (_roStick) return;
  _roStick = new ResizeObserver(syncStick);
  ['.topbar', '#channels', '#dates'].forEach(s => { const el = document.querySelector(s); if (el) _roStick.observe(el); });
}

/* ───────── 渲染总入口 ───────── */
function render() {
  renderNav();
  renderOverview();
  renderDates();
  if (ST.ch === 'par') renderParlay();
  else if (ST.ch === 'ov') renderOverviewTable();
  else renderList();
  $('#rankSw').setAttribute('aria-pressed', ST.rank ? 'true' : 'false');
  $('#favSw').setAttribute('aria-pressed', ST.favOnly ? 'true' : 'false');
  $('#denseSw').setAttribute('aria-pressed', document.documentElement.dataset.dense === '1' ? 'true' : 'false');
  Array.from(document.querySelectorAll('#seg [data-sort]')).forEach(x => x.setAttribute('aria-pressed', x.dataset.sort === ST.sort ? 'true' : 'false'));
  $('#grid').classList.toggle('compact', document.documentElement.dataset.dense === '1');
  if (ST.openId) { const r = (ST.data.matches || []).find(x => x.id === ST.openId); if (r) $('#dBody').innerHTML = drawerHTML(r); }
  // 日历弹层开着时跟着重画：懒加载把虚线格变实算后，弹层里不能还挂着旧态（三态只有 renderCal 知道）
  const _cp = $('#calPop');
  if (_cp && _cp.classList.contains && _cp.classList.contains('show')) renderCal();
  syncStick();          // 内容变化后重算吸顶高度：三层错位必须紧跟渲染
}

/* ───────── 事件 ───────── */
function bind() {
  document.addEventListener('click', e => {
    const t = e.target, cl = n => t.closest(n);
    /* 主题只由显式按钮切换：写成 [data-theme] 会向上命中 <html data-theme>，任何点击都会换主题 */
    if (cl('#themeBtn') || cl('#railThemeBtn')) return toggleTheme();
    if (cl('#addBtn')) return openModal();
    if (t.id === 'scrim' || cl('#dClose') || cl('#mClose')) return closeAll();
    if (cl('#calBtn')) { openCal(); return; }
    const calNav = cl('[data-cal]');
    if (calNav) {
      const [Y, M] = _calMonth.split('-').map(Number);
      const d = new Date(Y, M - 1 + (calNav.dataset.cal === 'next' ? 1 : -1), 1);
      _calMonth = d.getFullYear() + '-' + ('0' + (d.getMonth() + 1)).slice(-2);
      renderCal();
      return;
    }
    if (!cl('#calPop') && !cl('#calBtn')) closeCal();
    const chip = cl('[data-ch]');
    if (chip) {
      ST.ch = chip.dataset.ch;
      ST.minStar = 0;  /* 切频道一律清星级筛选: par/ov 分支 chOf 取不到 star, 残留 minStar 会把列表清空 */
      ST.pageSize = PAGE; ST.openId = null;
      /* 各频道串关跟日期：进组票页先把组票销售日对齐日期条，再渲染 */
      if (ST.ch === 'par') {
        syncParDate().then(() => { render(); history.replaceState(null, '', urlQS()); });
        return;
      }
      render();
      history.replaceState(null, '', urlQS());
      return;
    }
    if (cl('#ovHead')) {
      const ov = $('#overview');
      ov.classList.toggle('open');
      const open = ov.classList.contains('open');
      $('#ovHead').setAttribute('aria-expanded', open ? 'true' : 'false');
      LS.set('v2_ov', open ? '1' : '0');
      $('#ovToggle').innerHTML = (open ? '收起' : '展开') + ' <span class="arw">▾</span>';
      return;
    }
    const dd = cl('[data-d]');
    if (dd) {
      const v = dd.dataset.d;
      ST.date = v === dataDay() ? 'today' : v;
      ST.pageSize = PAGE;
      closeCal();
      const _done = () => {
        if (ST.ch === 'par') { parFollowDate(); return; }
        render();
        history.replaceState(null, '', urlQS());
      };
      /* 懒加载（候补⑨）：那天明细还没拉就先拉再画；「全部日期」= 补齐所有日块；已有数据直接画 */
      if (v === 'all') { if (ST.loadAll) ST.loadAll().then(_done); else _done(); }
      else if (ST.haveDay && !ST.haveDay(v)) { if (ST.ensureDay) ST.ensureDay(v).then(_done); else _done(); }
      else _done();
      return;
    }
    if (cl('[data-pfollow]')) { parFollowDate(); return; }   // 组票跟到日期条所选的销售日
    const yl = cl('[data-yday]');
    if (yl) {
      ST.date = yl.dataset.yday; ST.pageSize = PAGE;
      if (ST.ch === 'par') { parFollowDate(); return; }
      render(); return;
    }
    const fi = cl('.focus-item');
    if (fi) {
      const id = fi.dataset.fid, ch = fi.dataset.fch;
      if (ch && DIRKEYS.indexOf(ch) >= 0) ST.ch = ch;
      render();
      openDrawer(id);
      return;
    }
    if (t.id === 'rankSw') { ST.rank = !ST.rank; LS.set('v2_rank', ST.rank); render(); return; }
    if (t.id === 'favSw') { ST.favOnly = !ST.favOnly; ST.pageSize = PAGE; render(); return; }
    if (t.id === 'denseSw') {
      const d = document.documentElement.dataset.dense === '1' ? '0' : '1';
      document.documentElement.dataset.dense = d;
      LS.set('v2_dense', d);
      render();
      return;
    }
    const srt = cl('#seg [data-sort]');
    if (srt) { ST.sort = srt.dataset.sort; render(); return; }
    const fav = cl('[data-fav]');
    if (fav) {
      e.stopPropagation();
      const id = fav.dataset.fav;
      if (ST.watch.has(id)) { ST.watch.delete(id); toast('已取消关注'); }
      else { ST.watch.add(id); toast('已关注'); }
      LS.set('v2_watch', Array.from(ST.watch));
      render();
      return;
    }
    const wt = cl('[data-watch]');
    if (wt) {
      e.stopPropagation();
      const id = wt.dataset.watch;
      if (ST.watch.has(id)) { ST.watch.delete(id); toast('已取消关注'); } else { ST.watch.add(id); toast('已关注'); }
      LS.set('v2_watch', Array.from(ST.watch));
      render();
      return;
    }
    if (t.id === 'btnMore') { ST.pageSize += PAGE; if (ST.ch === 'ov') renderOverviewTable(); else renderList(); return; }
    const pch = cl('[data-pchan]');
    if (pch) { ST.par.chan = pch.dataset.pchan; ST.par.sel = []; renderParlay(); history.replaceState(null, '', urlQS()); return; }
    const pn = cl('[data-pn]');
    if (pn) { ST.par.n = +pn.dataset.pn; ST.par.sel = []; renderParlay(); history.replaceState(null, '', urlQS()); return; }
    const pleg = cl('[data-parleg]');
    if (pleg) return openDrawer(pleg.dataset.parleg);
    if (t.id === 'impApply') return applyImport($('#impText').value);
    if (t.id === 'impCopy') {
      const tx = $('#impText');
      tx.select();
      try { document.execCommand('copy'); toast('已复制，可粘贴到别处'); } catch (err) { toast('长按文本框手动复制'); }
      return;
    }
    if (t.id === 'impReset') { ST.watch = new Set(); LS.set('v2_watch', []); toast('已清空关注'); closeAll(); render(); return; }
    const card = cl('.card');
    if (card && card.dataset.id) return openDrawer(card.dataset.id);
    if (cl('.ai-btn')) return;
  });

  document.addEventListener('keydown', e => {
    if (e.key === 'Escape') closeAll();
    if ((e.key === 'Enter' || e.key === ' ') && document.activeElement === $('#ovHead')) { e.preventDefault(); $('#ovHead').click(); }
  });
}

function toggleTheme() {
  const cur = document.documentElement.dataset.theme === 'light' ? 'dark' : 'light';
  document.documentElement.dataset.theme = cur;
  LS.set('v2_theme', cur);
  toast(cur === 'light' ? '亮色主题' : '暗色主题');
}

/* ───────── 启动 ───────── */
function qs(k) { return new URLSearchParams(location.search).get(k); }

async function boot() {
  LS.probe();                                   // 先探一次：配额满 / 隐私模式直接挂常驻提示条
  document.title = document.title + ' · ' + APP_VER;
  document.documentElement.dataset.theme = LS.get('v2_theme', 'dark');
  document.documentElement.dataset.dense = LS.get('v2_dense', '0');
  ST.rank = LS.get('v2_rank', true);
  if (LS.get('v2_ov', '0') === '1') { $('#overview').classList.add('open'); $('#ovHead').setAttribute('aria-expanded', 'true'); }

  // 两级加载（2026-12-08）：
  //   ① data/v2_boot.json —— 完整 meta + 近 2 日场次（100~200KB），下来就先画，不等大包；
  //   ② data/v2.json 全量 3MB —— 随后静默拉，复访吃浏览器缓存；指纹 v2_stamp.json（no-store）
  //      只用来判断数据有没有更新，变了才带新 ?v= 重下一次。指纹与大包都不挡首屏。
  $('#grid').innerHTML = '<div class="empty" id="loadPH" role="status" aria-live="polite"><div class="glyph">⏳</div><b>载入数据…</b><p>读取本机 results.json / v2.json，通常 1 秒内；数据未更新时再开会直接秒开。</p></div>';
  let _sv = '';
  try { _sv = LS.get('v2_stamp', '') || ''; } catch (e) {}
  const _fetchStamp = async () => {
    try { const r0 = await fetch('data/v2_stamp.json', { cache: 'no-store' }); if (r0 && r0.ok) return (await r0.json()).v || ''; } catch (e) {}
    return '';
  };
  const pStamp = _fetchStamp();                 // 与首屏小包并行，不占首屏时间

  let booted = false;
  try {
    const bj = await (window.__V2BOOT || fetch('data/v2_boot.json').then(r => r.ok ? r.json() : null).catch(() => null));
    if (bj) { ST.data = bj; ST.partial = true; booted = true; }
  } catch (e) {}

  // 全量包：复访走浏览器缓存（命中零流量），指纹变了才带新 ?v= 重下一次
  const _loadFull = async () => {
    const sd = await pStamp;
    const changed = !!(sd && sd !== _sv);
    let r = null;
    try { r = await fetch('data/v2.json' + (changed ? '?v=' + sd : '')); } catch (e) {}
    if (sd) { _sv = sd; try { LS.set('v2_stamp', sd); } catch (e) {} }
    if (!r || !r.ok) return null;
    try { return await r.json(); } catch (e) { return null; }
  };

  // 按日懒加载（候补⑨）：boot 只带近 2 日场次 + 后端 daily 块（近 30 天逐日战绩），
  // 切到某天 / 日历某天才拉 data/v2_day/<d>.json?v=<sha>（~54KB，按日独立缓存）；
  // 「全部日期」才补齐所有日块。老出口没有 days 清单 → 回退全量包（仅兼容保底）。
  const _man = () => (((ST.data && ST.data.days) || []).filter(x => x && x.d));
  const _haveDay = (d) => (ST.data.matches || []).some(m => m.d === d);
  const _dayN = () => _man().filter(x => _haveDay(x.d)).length;
  const _mergeDay = (arr) => {
    const ms = ST.data.matches || (ST.data.matches = []);
    for (const m of arr) ms.push(m);
    ms.sort((a, b) => (a.d < b.d ? -1 : a.d > b.d ? 1 : (a.t < b.t ? -1 : a.t > b.t ? 1 : 0)));
    if (ms.length && ST.data.meta) ST.data.meta.count = ms.length;
    for (const k in dayStatCache) delete dayStatCache[k];
  };
  const _dayPro = {};
  const _loadOne = (d) => {
    if (!d || d === 'all' || _haveDay(d)) return Promise.resolve(true);
    const x = _man().find(y => y.d === d);
    if (!x) return Promise.resolve(false);
    if (_dayPro[d]) return _dayPro[d];
    _dayPro[d] = (async () => {
      try {
        const r = await fetch('data/v2_day/' + encodeURIComponent(d) + '.json?v=' + (x.sha || ''), { cache: 'force-cache' });
        if (!r || !r.ok) return false;
        const j = await r.json();
        _mergeDay((j && j.matches) || []);
        ST.dayLoad = { total: _man().length, loaded: _dayN(), fail: 0 };
        return true;
      } catch (e) { return false; }
    })();
    return _dayPro[d];
  };
  // 「全部日期」才补齐：4 日一批，落盘即重画、保持滚动位置
  const _loadAll = async () => {
    const todo = _man().filter(x => !_haveDay(x.d));
    ST.dayLoad = { total: _man().length, loaded: _dayN(), fail: 0 };
    const BATCH = 4;
    for (let i = 0; i < todo.length; i += BATCH) {
      const part = todo.slice(i, i + BATCH);
      const got = await Promise.all(part.map(x => _loadOne(x.d)));
      for (let k = 0; k < part.length; k++) if (!got[k]) ST.dayLoad.fail++;
      ST.dayLoad.loaded = _dayN();
      const _y = window.scrollY;
      try { render(); } catch (e) {}
      if (_y) window.scrollTo(0, _y);
    }
    return ST.dayLoad;
  };
  ST.haveDay = (d) => _haveDay(d);            // 点击处理器在 bind() 作用域里，走 ST 挂出去
  ST.ensureDay = (d) => _ensureDay(d);
  ST.loadAll = () => _loadAll();
  // 切日：那天还没拉就先拉再画（失败按预览态画，不卡页面）
  const _ensureDay = (d) => {
    if (!d || d === 'all' || _haveDay(d)) return Promise.resolve(true);
    const _y = window.scrollY;
    ST.dayPending = d;                          // 让空态显示「该日明细载入中…」而不是「这天没有场次」
    try { render(); } catch (e) {}
    return _loadOne(d).then((ok) => {
      ST.dayPending = null;
      try { render(); } catch (e) {}
      if (_y) window.scrollTo(0, _y);
      return ok;
    });
  };

  const _failLoad = () => {
    $('#grid').innerHTML = '<div class="empty" role="alert"><div class="glyph">⚠</div><b>数据加载失败</b><p>数据文件是本机生成的 docs/data/v2.json；可重试，仍失败请检查数据是否已生成。</p><p><button type="button" onclick="location.reload()">重新加载</button></p></div>';
  };
  const firstPaint = async () => {
    applyQS();
    bind();
    watchStick();
    if (ST.par.view) await pvLoadSnap(ST.par.view);
    render();
    window.__V2READY = true;   // 首屏内容已落到 DOM（页尾 watchdog 与自动化测试都用它）
  };

  function applyQS() {
    const t = qs('tab');
    if (t && DIRKEYS.indexOf(t) >= 0) ST.ch = t;
    const d = qs('date');
    if (d) ST.date = d === dataDay() ? 'today' : d;
    const s = qs('star');
    if (s != null) ST.minStar = +s || 0;
    const psc = qs('scope'); if (psc === 'all') ST.date = 'all';
    const pch = qs('pchan'); if (pch && ['bd', 'hg', 'jz', 'hk'].indexOf(pch) >= 0) ST.par.chan = pch;
    const pn = qs('pn'); if (pn != null && [3, 4, 5].indexOf(+pn) >= 0) ST.par.n = +pn;
    const pdate = qs('pdate'); if (pdate) ST.par.view = pdate;   // 深链指定历史销售日 → 读该日快照
    if (ST.ch === 'par' && !pdate && ST.date !== 'all' && ST.date !== 'today') {
      const dIso = dateOf(ST.date);
      if (dIso && dIso !== dataDay()) ST.par.view = dIso;        // 组票页直接带日期 → 组票跟随该销售日
    }
    if (ST.ch === 'par') ST.par.chan = ST.par.chan || 'hg';
  }

  // ① 首屏小包到位就先画（不等全量大包）
  if (booted) await firstPaint();

  // ② 首屏即完整可读（候补⑨ 懒加载 2026-12-20）：boot 带近 2 日场次 + 后端 daily 块（近 30 天逐日战绩）
  //    → 14 天曲线 / 逐日战绩表 / 日历预览都不缺，历史明细改成**按需**：切到某天或日历某天才拉
  //    data/v2_day/<d>.json?v=<sha>（~54KB，按日独立缓存），「全部日期」才补齐所有日块。
  //    老出口没有 days 清单 → 回退全量包（仅兼容保底，不是并行分支）。
  if (booted && _man().length) {
    ST.partial = false;
    ST.dayLoad = { total: _man().length, loaded: _dayN(), fail: 0 };
    try { render(); } catch (e) {}
    const w = dateOf(ST.date);                  // 直链 / 复访带具体日期 → 只拉那一天
    if (w === 'all') await _loadAll();
    else if (w && !_haveDay(w)) await _ensureDay(w);
  } else {
    // ②' 老全量包路径（出口没有 v2_day/ 时的兜底）
    const full = await _loadFull();
    if (full) {
      ST.data = full;
      ST.partial = false;
      for (const k in dayStatCache) delete dayStatCache[k];       // 首屏只算过近 2 日，缓存要作废
      if (!booted) await firstPaint();
      else { const _y = window.scrollY; render(); if (_y) window.scrollTo(0, _y); }
    } else if (!booted) {
      _failLoad();
      return;
    } else {
      ST.partial = false;
      ST.fullFail = true;
      try { render(); } catch (e) {}
    }
  }

  const id = qs('id');
  if (id) openDrawer(id);
}

/* 2026-12-11 队名自适应：卡片内居中 + 一行放不下时逐步缩字号(最小 8.5px)，缩到底才走省略号 */
function fitNames() {
  const root = document.getElementById('grid');
  if (!root) return;
  const list = root.querySelectorAll('.fixture .side b');
  for (let i = 0; i < list.length; i++) {
    const b = list[i];
    b.style.fontSize = '';
    const base = parseFloat(getComputedStyle(b).fontSize) || 12;
    let fs = base;
    let guard = 0;
    /* 2026-12-29 round-3 F7：缩字号下限从 8.5px 提到 11px（1440 宽下实测最小 6.4→9.9px，仍 <12）
       超长队名不再无限缩，落到 ellipsis 兜底（.side b 已有 overflow:hidden;text-overflow:ellipsis） */
    while (b.scrollWidth > b.clientWidth + 1 && fs > 11 && guard++ < 20) {
      fs = Math.max(11, fs - 0.4);
      b.style.fontSize = fs.toFixed(1) + 'px';
    }
  }
}
window.__fitNames = fitNames;

/* 只读调试钩子：自动化测试/人工排查用来断言状态，不参与渲染逻辑 */
window.__V2ST = ST;

boot();

/* 渲染/换页/横竖屏变化后都重排一次队名 */
(function () {
  const root = document.getElementById('grid');
  if (root && window.MutationObserver) {
    new MutationObserver(function () { requestAnimationFrame(fitNames); })
      .observe(root, { childList: true, subtree: true });
  }
  let rt = 0;
  window.addEventListener('resize', function () {
    clearTimeout(rt);
    rt = setTimeout(function () { requestAnimationFrame(fitNames); }, 120);
  });
  window.addEventListener('orientationchange', function () { setTimeout(fitNames, 260); });
  setTimeout(fitNames, 300);
})();
