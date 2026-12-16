// compute/engine/src/dewater.mjs — 欧赔去水（与 compute/predict/dewater.py 同算法）。
import { cfgGet } from "./config.mjs";

const FLOOR_ODDS = () => Number(cfgGet("dewater.floor_odds", 1.01));

export function inv(o) {
  return 1.0 / Math.max(Number(o), FLOOR_ODDS());
}

export function power(odds) {
  const raw = odds.map(inv);
  if (raw.length === 2) return multiplicative(odds);
  let lo = 0.2, hi = 3.0;
  for (let i = 0; i < 200; i++) {
    const mid = (lo + hi) / 2;
    const s = raw.reduce((a, r) => a + Math.pow(r, mid), 0);
    if (s > 1.0) lo = mid; else hi = mid;
  }
  const k = (lo + hi) / 2;
  const q = raw.map((r) => Math.pow(r, k));
  const t = q.reduce((a, x) => a + x, 0);
  return [q.map((x) => x / t), k];
}

export function multiplicative(odds) {
  const raw = odds.map(inv);
  const t = raw.reduce((a, x) => a + x, 0);
  return [raw.map((x) => x / t), 1.0];
}

export function dewater(odds) {
  const m = String(cfgGet("dewater.method", "multiplicative"));
  if (m === "power" && odds.length === 3) {
    const [p, k] = power(odds);
    return { p, method: "power", k };
  }
  const [p, k] = multiplicative(odds);
  return { p, method: "multiplicative", k };
}
