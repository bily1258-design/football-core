// compute/engine/src/stars.mjs — 温度校准 + 评星（阈值全部来自内联 CFG = config/rules.yaml）。
import { cfgGet } from "./config.mjs";

export function calibrateTri(p3, channel) {
  const t = cfgGet("cal_t." + channel, null);
  if (!t) return [...p3];
  const T = Number(t);
  const q = p3.map((x) => Math.pow(x, 1 / T));
  const s = q.reduce((a, x) => a + x, 0);
  return q.map((x) => x / s);
}

export function starOfRaw(channel, prob, poolProbs = null) {
  const cfg = cfgGet("stars." + channel, null);
  if (!cfg) return 1;
  const kind = cfg.type;
  const floor = Number(cfg.floor === undefined ? 1 : cfg.floor);

  if (kind === "at_least" || kind === "at_least_cov") {
    for (const [thr, st] of cfg.table) if (prob >= Number(thr)) return Number(st);
    return floor;
  }
  if (kind === "below") {
    for (const [thr, st] of cfg.table) if (prob < Number(thr)) return Number(st);
    return floor;
  }
  if (kind === "quantile") {
    let cuts = cfg.fallback_cuts;
    if (poolProbs && poolProbs.length) {
      const arr = [...poolProbs].sort((a, b) => a - b);
      const fracBelow = arr.filter((x) => x < prob).length / arr.length;
      const q = (cfg.quantiles || []).map(Number);
      if (fracBelow >= q[0]) return 5;
      if (fracBelow >= q[1]) return 4;
      if (fracBelow >= q[2]) return 3;
      if (fracBelow >= q[3]) return 2;
      return floor;
    }
    const c = (cuts || []).map(Number);
    if (prob >= c[0]) return 5;
    if (prob >= c[1]) return 4;
    if (prob >= c[2]) return 3;
    if (prob >= c[3]) return 2;
    return floor;
  }
  throw new Error("unknown star type: " + kind);
}

// 频道星级封顶（rules.yaml stars.<ch>.star_cap）：口径与 channels.py 外层 star_of 一致。
export function starOf(channel, prob, poolProbs = null) {
  const st = starOfRaw(channel, prob, poolProbs);
  const cap = cfgGet("stars." + channel + ".star_cap", null);
  return cap === null || cap === undefined ? st : Math.min(st, Number(cap));
}

export function applyAdjust(stars, { directionDivergence = false, deepHandicapFavorite = false, handicap = null } = {}) {
  const notes = [];
  const watch = Number(cfgGet("adjust.deep_handicap_watch", 1.75));
  if (handicap !== null && Math.abs(Number(handicap)) >= watch) return [0, ["deep_handicap_watch"]];
  if (directionDivergence) { stars -= 1; notes.push("direction_divergence"); }
  if (deepHandicapFavorite) { stars -= 1; notes.push("deep_handicap_buy_favorite"); }
  return [Math.max(0, stars), notes];
}

export function pFloor(channel) {
  const v = cfgGet("p_floor." + channel, null);
  return v === null ? null : Number(v);
}

export function minP(channel) {
  const v = cfgGet("parlay.min_p." + channel, null);
  return v === null ? null : Number(v);
}
