// compute/engine/src/lambda.mjs — λ 反解（method: newton_inverse），与 lambda_solver.py 同算法。
import { CFG, cfgGet } from "./config.mjs";
import { tri } from "./poisson.mjs";
import { round } from "./poisson.mjs";

const INIT = () => [Number(cfgGet("lambda.init.lh", 1.35)), Number(cfgGet("lambda.init.la", 1.05))];
const ITERS = () => Number(cfgGet("lambda.iters", 60));
const TOL = () => Number(cfgGet("lambda.tol", 1e-8));
const LMIN = () => Number(cfgGet("lambda.min_lambda", 0.05));
const LMAX = () => Number(cfgGet("lambda.max_lambda", 6.0));

function clamp(x, lo = LMIN(), hi = LMAX()) {
  return Math.max(lo, Math.min(hi, x));
}

export function solveRatio(pHome, pDraw, pAway) {
  let [lh, la] = INIT();
  const eps = 1e-5;
  for (let it = 0; it < ITERS(); it++) {
    const [h, , a] = tri(lh, la);
    const f1 = h - pHome, f2 = a - pAway;
    if (Math.abs(f1) < TOL() && Math.abs(f2) < TOL()) break;
    const [h1, , a1] = tri(lh + eps, la);
    const [h2, , a2] = tri(lh, la + eps);
    const j11 = (h1 - h) / eps, j12 = (h2 - h) / eps;
    const j21 = (a1 - a) / eps, j22 = (a2 - a) / eps;
    const det = j11 * j22 - j12 * j21;
    if (Math.abs(det) < 1e-14) break;
    const dlh = -(f1 * j22 - f2 * j12) / det;
    const dla = -(f1 * j21 - f2 * j11) / det;
    let step = 1.0;
    let moved = false;
    while (step > 0.05) {
      const nLh = clamp(lh + step * dlh), nLa = clamp(la + step * dla);
      const [nh, , na] = tri(nLh, nLa);
      if (Math.abs(nh - pHome) + Math.abs(na - pAway) <= Math.abs(f1) + Math.abs(f2)) {
        lh = nLh; la = nLa; moved = true; break;
      }
      step /= 2;
    }
    if (!moved) break;
  }
  return [lh, la];
}

export function solveSplit(lsum, pHome, lo = 0.05) {
  let a = Math.max(lo, LMIN()), b = Math.min(lsum - lo, lsum - LMIN());
  for (let i = 0; i < 80; i++) {
    const mid = (a + b) / 2;
    const [h] = tri(mid, lsum - mid);
    if (h < pHome) a = mid; else b = mid;
  }
  const lh = (a + b) / 2;
  return [lh, lsum - lh];
}

export function totalTargetFromMarket(overOdds, underOdds, line = 2.5) {
  if (!overOdds || !underOdds) return null;
  const pOver = (1 / overOdds) / (1 / overOdds + 1 / underOdds);
  let lo = 0.5, hi = 6.0;
  const kmax = Math.trunc(line);
  for (let i = 0; i < 80; i++) {
    const lam = (lo + hi) / 2;
    let cum = 0, f = 1;
    for (let k = 0; k <= kmax; k++) {
      if (k > 0) f *= k;
      cum += (Math.exp(-lam) * Math.pow(lam, k)) / f;
    }
    if (1 - cum < pOver) lo = lam; else hi = lam;
  }
  return (lo + hi) / 2;
}

export function solve(pHome, pDraw, pAway, totalTarget = null, totalSource = "fallback") {
  const [lh0, la0] = solveRatio(pHome, pDraw, pAway);
  const lsum0 = lh0 + la0;
  let lsum;
  if (totalTarget != null && String(totalSource) !== "fallback") lsum = Number(totalTarget);
  else lsum = lsum0 * Number(cfgGet("lambda.total_goals.fallback_scale", 1.1));
  const [cLo, cHi] = cfgGet("lambda.total_goals.clamp", [1.4, 4.6]);
  lsum = Math.max(Number(cLo), Math.min(Number(cHi), lsum));
  let [lh, la] = solveSplit(lsum, pHome);
  lh = clamp(lh); la = clamp(la);
  const [h, d, a] = tri(lh, la);
  return {
    lh: round(lh, 4),
    la: round(la, 4),
    lsum: round(lh + la, 4),
    lsum_from_threeway: round(lsum0, 4),
    source: totalTarget != null ? String(totalSource) : "fallback",
    resid: round(Math.max(Math.abs(h - pHome), Math.abs(d - pDraw), Math.abs(a - pAway)), 5),
    method: String(cfgGet("lambda.method", "newton_inverse")),
  };
}
