// compute/engine/src/poisson.mjs — 比分矩阵与玩法概率（与 compute/predict/poisson.py 同算法）。
import { cfgGet } from "./config.mjs";

export const MAXG = () => Number(cfgGet("poisson.max_goals", 10));

function pmf(lam, n) {
  const out = [];
  const e = Math.exp(-lam);
  let f = 1;
  for (let k = 0; k <= n; k++) {
    if (k > 0) f *= k;
    out.push((e * Math.pow(lam, k)) / f);
  }
  return out;
}

export function matrix(lh, la, maxGoals = MAXG()) {
  let ph = pmf(lh, maxGoals), pa = pmf(la, maxGoals);
  const sh = ph.reduce((a, x) => a + x, 0), sa = pa.reduce((a, x) => a + x, 0);
  ph = ph.map((x) => x / sh);
  pa = pa.map((x) => x / sa);
  const M = [];
  for (let i = 0; i <= maxGoals; i++) {
    const row = [];
    for (let j = 0; j <= maxGoals; j++) row.push(ph[i] * pa[j]);
    M.push(row);
  }
  return M;
}

export function tri(lh, la, maxGoals = MAXG()) {
  const M = matrix(lh, la, maxGoals);
  let home = 0, draw = 0, away = 0;
  for (let i = 0; i <= maxGoals; i++) {
    for (let j = 0; j <= maxGoals; j++) {
      const p = M[i][j];
      if (i > j) home += p; else if (i === j) draw += p; else away += p;
    }
  }
  const s = home + draw + away;
  return [home / s, draw / s, away / s];
}

export function totalGoalsDist(lh, la, maxGoals = MAXG()) {
  const M = matrix(lh, la, maxGoals);
  const out = new Map();
  for (let i = 0; i <= maxGoals; i++) {
    for (let j = 0; j <= maxGoals; j++) {
      const g = i + j;
      out.set(g, (out.get(g) || 0) + M[i][j]);
    }
  }
  return out;
}

export function topTotalGoals(lh, la, k = 3) {
  const d = totalGoalsDist(lh, la);
  const rows = [...d.entries()].map(([g, p]) => ({ total_goals: g, prob: round(p, 4) }));
  rows.sort((a, b) => b.prob - a.prob || a.total_goals - b.total_goals);
  return rows.slice(0, k);
}

export function handicap3way(lh, la, handicap, maxGoals = MAXG()) {
  const M = matrix(lh, la, maxGoals);
  let w = 0, d = 0, l = 0;
  for (let i = 0; i <= maxGoals; i++) {
    for (let j = 0; j <= maxGoals; j++) {
      const p = M[i][j];
      const diff = i - j - handicap;
      if (diff > 1e-9) w += p; else if (Math.abs(diff) <= 1e-9) d += p; else l += p;
    }
  }
  const s = w + d + l;
  return [w / s, d / s, l / s];
}

function coverHalf(lh, la, line, maxGoals = MAXG()) {
  const M = matrix(lh, la, maxGoals);
  let win = 0, push = 0;
  for (let i = 0; i <= maxGoals; i++) {
    for (let j = 0; j <= maxGoals; j++) {
      const d = i - j - line;
      if (d > 1e-9) win += M[i][j]; else if (Math.abs(d) <= 1e-9) push += M[i][j];
    }
  }
  return win + 0.5 * push;
}

export function handicap2way(lh, la, handicap, maxGoals = MAXG()) {
  const h = Number(handicap);
  const isInt = Math.abs(h - Math.round(h)) < 1e-9;
  const isHalf = Math.abs(h * 2 - Math.round(h * 2)) < 1e-9;
  let p;
  if (isInt || isHalf) p = coverHalf(lh, la, h, maxGoals);
  else p = 0.5 * (coverHalf(lh, la, h - 0.25, maxGoals) + coverHalf(lh, la, h + 0.25, maxGoals));
  return [p, 1.0 - p];
}

export function round(x, nd = 4) {
  const f = Math.pow(10, nd);
  return Math.round(x * f) / f;
}
