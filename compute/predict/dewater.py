"""compute/predict/dewater.py — 欧赔去水（赔率 → 概率）。"""
from __future__ import annotations

from compute.settings import CFG


def _inv(o):
    fl = float(CFG.dewater.floor_odds)
    return 1.0 / max(float(o), fl)


def power(odds):
    """幂法去水：找 k 使 Σ(1/o_i)^k = 1。抗长赔率偏差，长赔率不会被过度压缩。"""
    raw = [_inv(o) for o in odds]
    if len(raw) == 2:
        return shin_2way(odds)
    lo, hi = 0.2, 3.0
    for _ in range(200):
        mid = (lo + hi) / 2
        s = sum(r ** mid for r in raw)
        if s > 1.0:
            lo = mid
        else:
            hi = mid
    k = (lo + hi) / 2
    q = [r ** k for r in raw]
    t = sum(q)
    return [x / t for x in q], k


def multiplicative(odds):
    raw = [_inv(o) for o in odds]
    t = sum(raw)
    return [x / t for x in raw], 1.0


def shin_2way(odds):
    raw = [_inv(o) for o in odds]
    t = sum(raw)
    return [x / t for x in raw], 1.0


def shin(odds):
    """Shin 方法（含内幕交易者 proportion z）：Σ p_i = 1, p_i = (sqrt(z^2+4(1-z) q_i^2)-z)/(2(1-z))。"""
    q = [_inv(o) for o in odds]
    lo, hi = 0.0, 0.5
    for _ in range(200):
        z = (lo + hi) / 2
        s = 0.0
        for qi in q:
            s += ((z * z + 4 * (1 - z) * qi * qi) ** 0.5 - z) / (2 * (1 - z))
        if s > 1.0:
            lo = z
        else:
            hi = z
    z = (lo + hi) / 2
    p = [((z * z + 4 * (1 - z) * qi * qi) ** 0.5 - z) / (2 * (1 - z)) for qi in q]
    t = sum(p)
    return [x / t for x in p], z


def dewater(odds):
    """返回 (概率列表, 方法名, 参数)。方法由 config/lambda.yaml dewater.method 决定。"""
    m = str(CFG.dewater.method)
    if m == "power" and len(odds) == 3:
        p, k = power(odds)
        return p, "power", k
    if m == "shin":
        p, z = shin(odds)
        return p, "shin", z
    p, k = multiplicative(odds)
    return p, "multiplicative", k
