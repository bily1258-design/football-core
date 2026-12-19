"""compute/predict/stars.py — 温度校准 + 评星（阈值全部来自 config/rules.yaml）。"""
from __future__ import annotations

from compute.settings import CFG

_STARS = CFG.stars
_CAL = CFG.cal_t
_ADJ = CFG.adjust


def calibrate(p: float, channel: str) -> float:
    """温度校准：对 logit 做 p^(1/T) 归一，T>1 拉平（降低过度自信）。"""
    t = _CAL.get(channel)
    if not t:
        return p
    t = float(t)
    e = p ** (1.0 / t)
    return e  # 单值口径：仅用于展示与评星，三向归一在 channels 层做


def calibrate_tri(p3, channel: str):
    t = _CAL.get(channel)
    if not t:
        return list(p3)
    t = float(t)
    q = [x ** (1.0 / t) for x in p3]
    s = sum(q)
    return [x / s for x in q]


def _star_of_raw(channel: str, prob: float, pool_probs=None) -> int:
    """按 config.stars.<channel> 定星。

    type:
      at_least  —— prob ≥ table[i][0] → table[i][1]（从高到低匹配），否则 floor
      below     —— 概率越低越好（如 hg 反向表）：prob < table[i][0] → table[i][1]，从低到高
      quantile  —— prob 在 pool_probs 里的超越分位 → 与 quantiles / fallback_cuts 比
      at_least_cov —— 同 at_least，但输入是覆盖概率
    """
    cfg = _STARS[channel]
    kind = cfg["type"]
    floor = int(cfg.get("floor", 1))

    if kind in ("at_least", "at_least_cov"):
        for thr, st in cfg["table"]:
            if prob >= float(thr):
                return int(st)
        return floor

    if kind == "below":
        for thr, st in cfg["table"]:
            if prob < float(thr):
                return int(st)
        return floor

    if kind == "quantile":
        cuts = cfg.get("fallback_cuts")
        if pool_probs:
            arr = sorted(pool_probs)
            n = len(arr)
            frac_below = sum(1 for x in arr if x < prob) / n
            cuts = cfg.get("quantiles")
            # quantiles 是「高于 X 分位 → 高星」的自适应切点
            q = [float(x) for x in cuts]
            if frac_below >= q[0]:
                return 5
            if frac_below >= q[1]:
                return 4
            if frac_below >= q[2]:
                return 3
            if frac_below >= q[3]:
                return 2
            return floor
        c = [float(x) for x in cuts]
        if prob >= c[0]:
            return 5
        if prob >= c[1]:
            return 4
        if prob >= c[2]:
            return 3
        if prob >= c[3]:
            return 2
        return floor
    raise ValueError(f"unknown star type: {kind}")


def star_of(channel: str, prob: float, pool_probs=None) -> int:
    """同 _star_of_raw，但再过一次 config.stars.<channel>.star_cap。

    star_cap 用于「该频道概率对命中率无区分度」的情形（实测各档同一水平）：
    照常给方向，但星数封顶，不占 ★2 以上名额，也不进串关高档腿。
    """
    s = _star_of_raw(channel, prob, pool_probs)
    cap = _STARS[channel].get("star_cap")
    if cap is not None:
        s = min(s, int(cap))
    return s


def apply_adjust(stars: int, *, direction_divergence=False, deep_handicap_favorite=False,
                 handicap=None) -> tuple[int, list[str]]:
    """修正项只降不升；深盘观望锁 → ★0（独立桶，不混入 ★1）。"""
    notes = []
    watch = float(_ADJ["deep_handicap_watch"])
    if handicap is not None and abs(float(handicap)) >= watch:
        return 0, ["deep_handicap_watch"]
    if direction_divergence:
        stars -= 1
        notes.append("direction_divergence")
    if deep_handicap_favorite:
        stars -= 1
        notes.append("deep_handicap_buy_favorite")
    return max(0, stars), notes


def p_floor(channel: str):
    v = CFG.p_floor.get(channel)
    return None if v is None else float(v)
