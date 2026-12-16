"""compute/predict/lambda_solver.py — λ 反解（method: newton_inverse）。

不再用 kh=0.75+0.5q 这类经验缩放（会把热门系统性压低）。三道工序：
  1) 去水后的三向概率 → 2 维 Newton 反解 (λh, λa)，使泊松隐含三向 == 市场概率；
  2) λΣ 不由概率决定，而由大小球盘 / 总进球盘指定；都缺时按
     config/lambda.yaml → lambda.total_goals.fallback_scale 缩放（120 天 logloss 最优）；
  3) 固定 λΣ 后只剩 1 个自由度（分配比例），用二分让主胜概率贴近市场。
"""
from __future__ import annotations

from compute.settings import CFG
from compute.predict import poisson

_L = CFG["lambda"]
MAXG = int(CFG.poisson.max_goals)
INIT = (_L["init"]["lh"], _L["init"]["la"])
ITERS = int(_L["iters"])
TOL = float(_L["tol"])
LMIN, LMAX = float(_L["min_lambda"]), float(_L["max_lambda"])
TG = _L["total_goals"]


def _clamp(x, lo=LMIN, hi=LMAX):
    return max(lo, min(hi, x))


def _tri(lh, la):
    return poisson.tri(lh, la, MAXG)


def solve_ratio(p_home, p_draw, p_away):
    """2 维 Newton：解 (λh, λa) 使 P(主胜), P(客胜) 匹配市场。"""
    lh, la = INIT
    eps = 1e-5
    for _ in range(ITERS):
        h, d, a = _tri(lh, la)
        f1, f2 = h - p_home, a - p_away
        if abs(f1) < TOL and abs(f2) < TOL:
            break
        # 数值雅可比
        h1, _, a1 = _tri(lh + eps, la)
        h2, _, a2 = _tri(lh, la + eps)
        j11, j12 = (h1 - h) / eps, (h2 - h) / eps
        j21, j22 = (a1 - a) / eps, (a2 - a) / eps
        det = j11 * j22 - j12 * j21
        if abs(det) < 1e-14:
            break
        dlh = -(f1 * j22 - f2 * j12) / det
        dla = -(f1 * j21 - f2 * j11) / det
        # 阻尼，避免越界
        step = 1.0
        while step > 0.05:
            n_lh, n_la = _clamp(lh + step * dlh), _clamp(la + step * dla)
            nh, _, na = _tri(n_lh, n_la)
            if abs(nh - p_home) + abs(na - p_away) <= abs(f1) + abs(f2):
                lh, la = n_lh, n_la
                break
            step /= 2
        else:
            break
    return lh, la


def solve_split(lh_fixed_sum, p_home, lo=0.05):
    """λΣ 固定，二分分配比例，使 P(主胜) 贴近市场。"""
    lsum = lh_fixed_sum
    a, b = max(lo, LMIN), min(lsum - lo, lsum - LMIN)
    for _ in range(80):
        mid = (a + b) / 2
        h, _, _ = _tri(mid, lsum - mid)
        if h < p_home:
            a = mid
        else:
            b = mid
    lh = (a + b) / 2
    return lh, lsum - lh


def total_target_from_market(ou_over_odds=None, ou_under_odds=None, line=2.5):
    """从大小球盘反推 λΣ（覆盖概率 → 均值）。返回 None 表示拿不到。"""
    if not (ou_over_odds and ou_under_odds):
        return None
    p_over = (1.0 / float(ou_over_odds)) / (1.0 / float(ou_over_odds) + 1.0 / float(ou_under_odds))
    lo, hi = 0.5, 6.0
    for _ in range(80):
        mid = (lo + hi) / 2
        # 简化：总进球均值 mid，泊松 λ=mid 的覆盖概率
        lam = mid
        import math
        p = 1.0 - sum(math.exp(-lam) * lam ** k / math.factorial(k) for k in range(0, int(line) + 1))
        if p < p_over:
            lo = mid
        else:
            hi = mid
    return (lo + hi) / 2


def solve(p_home, p_draw, p_away, total_target=None, total_source="fallback"):
    """主入口。返回 dict: lh / la / lsum / source / resid（三向最大偏差）。"""
    lh, la = solve_ratio(p_home, p_draw, p_away)
    lsum0 = lh + la

    if total_target is not None and str(total_source) != "fallback":
        lsum = float(total_target)
    else:
        lsum = lsum0 * float(TG["fallback_scale"])
    c_lo, c_hi = TG["clamp"]
    lsum = max(float(c_lo), min(float(c_hi), lsum))

    lh, la = solve_split(lsum, p_home)
    lh, la = _clamp(lh), _clamp(la)
    h, d, a = _tri(lh, la)
    return {
        "lh": round(lh, 4),
        "la": round(la, 4),
        "lsum": round(lh + la, 4),
        "lsum_from_threeway": round(lsum0, 4),
        "source": str(total_source) if total_target is not None else "fallback",
        "resid": round(max(abs(h - p_home), abs(d - p_draw), abs(a - p_away)), 5),
        "method": str(_L["method"]),
    }
