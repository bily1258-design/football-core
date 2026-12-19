// compute/engine/src/predict.mjs — 频道适配层（与 compute/predict/channels.py 一一对应）。
import { cfgGet } from "./config.mjs";
import { dewater } from "./dewater.mjs";
import { tri, topTotalGoals, handicap2way, handicap3way, round } from "./poisson.mjs";
import { solve, totalTargetFromMarket } from "./lambda.mjs";
import { calibrateTri, starOf, applyAdjust, pFloor } from "./stars.mjs";

const PICK3 = ["home", "draw", "away"];
const PICK3_CN = ["主胜", "平局", "客胜"];
const HCP_PICK = ["w", "d", "l"];
const HCP_PICK_CN = ["让胜", "让平", "让负"];

export function baseEngine(fact) {
  const m = (fact && fact.markets) || {};
  const o = (m["1x2"] || {}).odds;
  if (!o || o.length !== 3 || !o.every(Boolean)) return { err: "no 1x2 odds" };
  const { p, method, k } = dewater(o);
  const ou = m.ou || {};
  const totalTarget = totalTargetFromMarket(ou.over, ou.under, ou.line === undefined ? 2.5 : ou.line);
  const src = totalTarget != null ? "over_under" : "fallback";
  const lam = solve(p[0], p[1], p[2], totalTarget, src);
  let lh = lam.lh, la = lam.la;
  const f = (fact && fact.form) || {};
  /* 2026-12-19 对齐旧仓 engine_alt.build_lambdas：主客双向 + 场均净胜球截断 ±2.0 */
  const wl = Number(cfgGet("adjust.form_lh_weight", 0));
  const wa = Number(cfgGet("adjust.form_la_weight", wl));
  const clip = Number(cfgGet("adjust.form_clip", 0));
  const cf = (v) => {
    const x = Number(v);
    return clip > 0 ? Math.max(-clip, Math.min(clip, x)) : x;
  };
  if (f.home_gd != null) lh = Math.max(0.15, lh + wl * cf(f.home_gd));
  if (f.away_gd != null) la = Math.max(0.15, la + wa * cf(f.away_gd));
  const p3 = tri(lh, la);
  let marketFav = 0;
  for (let i = 1; i < 3; i++) if (p[i] > p[marketFav]) marketFav = i;
  return { devig: p, devig_method: method, devig_k: k, lam, lh, la, tri: p3, market_fav: marketFav };
}

function argmax3(a) {
  let idx = 0;
  for (let i = 1; i < a.length; i++) if (a[i] > a[idx]) idx = i;
  return idx;
}

export function chHk(fact, ctx) {
  const p3 = calibrateTri(ctx.tri, "hk");
  const idx = argmax3(p3);
  const prob = p3[idx];
  let [st, notes] = applyAdjust(starOf("hk", prob), { directionDivergence: idx !== ctx.market_fav });
  const fl = pFloor("hk");
  return {
    channel: "hk", status: "ok", pick: PICK3[idx], pick_cn: PICK3_CN[idx],
    prob: round(prob, 4), cover_prob: round(prob, 4), star: st,
    gap_watch: fl !== null && prob < fl, notes, probs: p3.map((x) => round(x, 4)),
  };
}

export function chTg(fact, ctx) {
  const tops = topTotalGoals(ctx.lh, ctx.la, 3);
  const cov = tops.reduce((a, t) => a + t.prob, 0);
  const arr = tops.map((t) => t.prob).concat([Math.max(0, 1 - cov)]);
  const p3 = calibrateTri(arr, "tg");
  const covCal = p3.slice(0, 3).reduce((a, x) => a + x, 0);
  const st = starOf("tg", covCal);
  return {
    channel: "tg", status: "ok", pick: "total_goals_top3",
    pick_cn: tops.map((t) => t.total_goals).join("/"),
    prob: round(covCal, 4), cover_prob: round(covCal, 4), star: st,
    gap_watch: false, notes: [], top3: tops,
  };
}

// 令球盘口取值：与 compute/predict/channels.py::_hc_cap 一一对应。
// hg（胜负过关）读 markets.bd.cur.handicap —— 半球盘水位；
// bd（北单让球胜平负）读 markets.bd.open.handicap，兜底才用 flat handicap 且须为整数。
function hcCap(key, mk) {
  mk = mk || {};
  if (key === "bd") {
    const op = mk.open || {};
    if (op.handicap != null) return Number(op.handicap);
    if (mk.handicap == null) return null;
    const h = Number(mk.handicap);
    return Math.abs(h - Math.round(h)) < 1e-9 ? h : null;
  }
  return mk.handicap == null ? null : Number(mk.handicap);
}

export function chHg(fact, ctx) {
  const bd = ((fact && fact.markets) || {}).bd || {};
  const hcap = hcCap("hg", bd.cur || {});
  if (hcap == null) return { channel: "hg", status: "skip", reason: "no bd cur (胜负过关) handicap" };
  const [w, l] = handicap2way(ctx.lh, ctx.la, hcap);
  const p2 = calibrateTri([w, l], "hg");
  const idx = p2[0] >= p2[1] ? 0 : 1;
  const prob = p2[idx];
  const [st, notes] = applyAdjust(starOf("hg", prob), { handicap: hcap });
  const fl = pFloor("hg");
  const homeTxt = hcap > 0 ? `主队让${hcap}` : (hcap < 0 ? `主队受让${-hcap}` : "主队平手");
  const awayTxt = hcap < 0 ? `客队让${-hcap}` : (hcap > 0 ? `客队受让${hcap}` : "客队平手");
  return {
    channel: "hg", status: "ok", pick: idx === 0 ? "home" : "away",
    pick_cn: idx === 0 ? homeTxt : awayTxt,
    prob: round(prob, 4), cover_prob: round(prob, 4), star: st, handicap: hcap,
    gap_watch: fl !== null && prob < fl, notes,
  };
}

function handicapChannel(ch, fact, ctx, key) {
  const mk = ((fact && fact.markets) || {})[key] || {};
  const hcap = hcCap(key, mk);
  if (hcap == null) return { channel: ch, status: "skip", reason: `no ${key} handicap` };
  const p3raw = handicap3way(ctx.lh, ctx.la, hcap);
  const p3 = calibrateTri(p3raw, ch);
  const idx = argmax3(p3);
  const prob = p3[idx];
  const [st, notes] = applyAdjust(starOf(ch, prob), { handicap: hcap });
  const fl = pFloor(ch);
  return {
    channel: ch, status: "ok", pick: HCP_PICK[idx], pick_cn: HCP_PICK_CN[idx],
    prob: round(prob, 4), cover_prob: round(prob, 4), star: st, handicap: hcap,
    gap_watch: fl !== null && prob < fl, notes, probs: p3.map((x) => round(x, 4)),
  };
}

export function chBd(fact, ctx) { return handicapChannel("bd", fact, ctx, "bd"); }
export function chJz(fact, ctx) { return handicapChannel("jz", fact, ctx, "jz"); }

export const CHANNELS = { hk: chHk, tg: chTg, hg: chHg, bd: chBd, jz: chJz };

export function predictFact(fact, channels = ["hk", "tg", "hg", "bd", "jz"]) {
  const ctx = baseEngine(fact);
  if (ctx.err) return { fid: fact && fact.fid, engine: { status: "skip", reason: ctx.err }, channels: {} };
  const out = {}, skipped = {};
  for (const ch of channels) {
    const r = CHANNELS[ch](fact, ctx);
    if (r.status === "skip") { skipped[ch] = r.reason; continue; }
    out[ch] = r;
  }
  return {
    fid: fact && fact.fid, date: fact && fact.date,
    engine: {
      status: "ok", lh: ctx.lh, la: ctx.la,
      lsum: round(ctx.lh + ctx.la, 4),
      devig: ctx.devig.map((x) => round(x, 4)),
      devig_method: ctx.devig_method, devig_k: round(ctx.devig_k, 4),
      lambda: ctx.lam, tri: ctx.tri.map((x) => round(x, 4)),
    },
    channels: out, skipped,
  };
}
