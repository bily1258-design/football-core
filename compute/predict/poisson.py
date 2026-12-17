"""compute/predict/poisson.py — 比分矩阵与玩法概率（纯 numpy，无随机数）。"""
from __future__ import annotations

from math import exp, factorial

from compute.settings import CFG

MAXG = int(CFG.poisson.max_goals)


# 1/k! 预算表（到 64 球足够，避免每次调用 math.factorial）
_INV_FACT = []
_f = 1.0
for _k in range(65):
    if _k:
        _f *= _k
    _INV_FACT.append(1.0 / _f)


def _pmf(lam: float, n: int) -> list[float]:
    """P(X=k), k=0..n —— 递推 λ^k/k!，不归一化（调用方按需归一）。"""
    e = exp(-lam)
    out = []
    pw = 1.0
    inv = _INV_FACT
    for k in range(n + 1):
        out.append(e * pw * inv[k])
        pw *= lam
    return out


def matrix(lh: float, la: float, max_goals: int = MAXG):
    """返回 (M, i_vec, j_vec)：M[i][j] = P(主进 i 球, 客进 j 球)。尾部折入末格。"""
    ph, pa = _pmf(lh, max_goals), _pmf(la, max_goals)
    sh, sa = sum(ph), sum(pa)
    ph, pa = [x / sh for x in ph], [x / sa for x in pa]
    M = [[ph[i] * pa[j] for j in range(max_goals + 1)] for i in range(max_goals + 1)]
    return M


def tri(lh: float, la: float, max_goals: int = MAXG):
    """三向概率 (主胜, 平, 客胜)。

    O(n) 而非 O(n²)：P(主胜)=Σ_i ph[i]·Σ_{j<i} pa[j]，平=Σ_i ph[i]·pa[i]，
    客胜 = 总概率 − 前两者。矩阵归一化在比值里自然抵消（三向同乘 sh·sa）。
    """
    ph = _pmf(lh, max_goals)
    pa = _pmf(la, max_goals)
    cum = 0.0
    home = 0.0
    draw = 0.0
    for i in range(max_goals + 1):
        home += ph[i] * cum
        draw += ph[i] * pa[i]
        cum += pa[i]
    s = sum(ph) * sum(pa)
    away = s - home - draw
    return home / s, draw / s, away / s


def total_goals_dist(lh: float, la: float, max_goals: int = MAXG):
    """总进球分布：{0..2*max_goals: p}（折叠累加）。"""
    M = matrix(lh, la, max_goals)
    n = max_goals + 1
    out: dict[int, float] = {}
    for i in range(n):
        for j in range(n):
            out[i + j] = out.get(i + j, 0.0) + M[i][j]
    return out


def dist8(lh: float, la: float, max_goals: int = MAXG):
    """总进球 8 档分布（0..6 各一档，7+ 折叠）：与旧看板 v2.dist 同构，和为 1。"""
    d = total_goals_dist(lh, la, max_goals)
    bins = [d.get(g, 0.0) for g in range(7)]
    bins.append(max(0.0, 1.0 - sum(bins)))
    return [round(p, 4) for p in bins]


def top_total_goals(lh: float, la: float, k: int = 3):
    d = total_goals_dist(lh, la)
    return sorted(({"total_goals": g, "prob": round(p, 4)} for g, p in d.items()),
                  key=lambda x: -x["prob"])[:k]


def cover_prob(lh: float, la: float, line: float = 2.5):
    """大球覆盖概率 P(总进球 > line)。"""
    d = total_goals_dist(lh, la)
    return sum(p for g, p in d.items() if g > line)


def handicap_3way(lh: float, la: float, handicap: float, max_goals: int = MAXG):
    """让球三向（主队让 handiciap 球，正数=主让）。返回 (让胜, 让平, 让负)。"""
    M = matrix(lh, la, max_goals)
    n = max_goals + 1
    w = d = l = 0.0
    for i in range(n):
        for j in range(n):
            p = M[i][j]
            diff = (i - j) - handicap
            if diff > 1e-9:
                w += p
            elif abs(diff) <= 1e-9:
                d += p
            else:
                l += p
    s = w + d + l
    return w / s, d / s, l / s


def _cover_half(lh: float, la: float, line: float, max_goals: int = MAXG):
    """赢面等价概率：整数盘走盘退一半，半球盘无走盘。"""
    M = matrix(lh, la, max_goals)
    n = max_goals + 1
    win = push = 0.0
    for i in range(n):
        for j in range(n):
            d = (i - j) - line
            if d > 1e-9:
                win += M[i][j]
            elif abs(d) <= 1e-9:
                push += M[i][j]
    return win + 0.5 * push


def handicap_2way(lh: float, la: float, handicap: float, max_goals: int = MAXG):
    """2way 让球（canonical：主让为正）。

    半球盘 = 直接覆盖概率；整数盘 = 赢面 + 走盘×0.5（等价赢面）；
    四分盘（0.25/0.75）= 拆成相邻两条盘口各半注，取两盘赢面等价概率均值。
    旧实现把走盘算成赢、把 0.25 盘当半球盘 → 平手盘胜率被系统性高估（★5 实际只有 46%）。
    """
    h = float(handicap)
    is_int = abs(h - round(h)) < 1e-9
    is_half = abs((h * 2) - round(h * 2)) < 1e-9
    if is_int or is_half:
        p = _cover_half(lh, la, h, max_goals)
    else:
        lo, hi = h - 0.25, h + 0.25
        p = 0.5 * (_cover_half(lh, la, lo, max_goals) + _cover_half(lh, la, hi, max_goals))
    return p, 1.0 - p
