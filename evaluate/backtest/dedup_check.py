#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""去重 + 抽水归一审计 —— 外部报告 v5/v6 核查落地（只读旁路诊断）

背景与结论（2026-12-30 核查，见 config/rules.yaml 尾部注释）：
  1) data/matches_*.json 是【每日滚动累积快照】而非按日增量 —— 同一场
     (fid, match_time) 会在多个日期文件里重复出现。任何回测必须先按
     (fid, match_time) 去重，否则样本被重复计数（实测 11,304 唯一场次中
     5,777 场重复出现）。
  2) v6 报告的审计规则 `o_book > 1.25 * o_ref` 直接照搬到自有数据会失效：
     原始赔率比 >1.25 占 4.55%，但那是 HKJC 抽水 13.4% 造成的系统性偏低，
     不是脏数据。必须先按 overround 归一（比较去水概率）再审计。
  3) 去重后同公司开盘价对漂移的 OOS R2 为负（-0.014 ~ -0.032），跨公司
     仍有 0.37~0.48 —— 单家开盘价无预测力，跨公司那部分是开盘价时序落差。

用法：
  python3 evaluate/backtest/dedup_check.py            # 默认 ~/football-core/archive/legacy-dashboard
  python3 evaluate/backtest/dedup_check.py --root /path/to/repo
"""
import argparse
import glob
import json
import os
import sys

import numpy as np

try:
    import lightgbm as lgb
except Exception:  # pragma: no cover
    lgb = None

DASH = os.path.expanduser('~/football-core/archive/legacy-dashboard')
HK_OPEN = ('odds_hkjc_open_win', 'odds_hkjc_open_draw', 'odds_hkjc_open_loss')
HK_CLOSE = ('odds_hkjc_win', 'odds_hkjc_draw', 'odds_hkjc_loss')
PN_OPEN = ('odds_pinnacle_open_win', 'odds_pinnacle_open_draw', 'odds_pinnacle_open_loss')
PN_CLOSE = ('odds_pinnacle_win', 'odds_pinnacle_draw', 'odds_pinnacle_loss')


def ok3(o):
    """三边报价都可用（赔率 >1.01）"""
    return all(isinstance(x, (int, float)) and x > 1.01 for x in o)


def overround(o):
    return sum(1.0 / x for x in o) - 1.0


def devig(o):
    """去水概率向量"""
    inv = [1.0 / x for x in o]
    s = sum(inv)
    return [x / s for x in inv]


def res_of(score):
    try:
        h, a = [int(x) for x in str(score).split('-')]
    except Exception:
        return None
    return 0 if h > a else (1 if h == a else 2)


def r2(t, p):
    t = np.asarray(t, dtype=float)
    p = np.asarray(p, dtype=float)
    return 1.0 - ((t - p) ** 2).sum() / ((t - t.mean()) ** 2).sum()


def feats(ps):
    out = []
    for p in ps:
        lg = [np.log(max(x, 1e-6)) for x in p]
        ent = -sum(x * np.log(max(x, 1e-6)) for x in p)
        out.append(lg + [ent, max(p) - min(p), p[0] - p[2]])
    return np.array(out, dtype=float)


def load(root):
    files = sorted(glob.glob(os.path.join(root, 'data', 'matches_*.json')))
    seen = {}
    dup = 0
    for f in files:
        with open(f) as fh:
            for m in json.load(fh).get('matches', []):
                fid = m.get('fid')
                if not fid:
                    continue
                key = (fid, m.get('match_time'))
                if key in seen:
                    dup += 1
                seen[key] = m
    return files, seen, dup


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--root', default=DASH)
    args = ap.parse_args()
    root = os.path.expanduser(args.root)

    files, uniq, dup = load(root)
    print('=' * 64)
    print('数据源: %s' % root)
    print('每日快照文件: %d 个' % len(files))
    print('唯一 (fid, match_time): %d 场   重复出现: %d 条' % (len(uniq), dup))

    # 配对样本（HKJC + 平博 开盘均可用）
    pair = {}
    full = {}
    for k, m in uniq.items():
        ho = [m.get(x) for x in HK_OPEN]
        po = [m.get(x) for x in PN_OPEN]
        if ok3(ho) and ok3(po):
            pair[k] = (ho, po)
        hc = [m.get(x) for x in HK_CLOSE]
        pc = [m.get(x) for x in PN_CLOSE]
        if ok3(ho) and ok3(po) and ok3(hc) and ok3(pc):
            full[k] = (ho, hc, po, pc, res_of(m.get('score')), m.get('match_time'))

    print('开盘双边配对: %d 场    四价齐全且有比分: %d 场' % (len(pair), len(full)))

    # ── 抽水与临界 CLV ─────────────────────────────────────────────
    print('\n' + '=' * 64)
    print('【抽水与临界 CLV】  EV_true=(1+vig)*CLV-vig=0  =>  CLV > vig/(1+vig)')
    vig = {}
    for nm, idx in [('HKJC 1X2 开盘', 0), ('平博 1X2 开盘', 1)]:
        v = [overround(p[idx]) for p in pair.values()]
        vig[nm] = float(np.mean(v))
    comb = [overround([max(a[i], b[i]) for i in range(3)]) for a, b in pair.values()]
    vig['两公司单边取 max'] = float(np.mean(comb))
    for nm, v in vig.items():
        print('  %-18s vig = %6.2f%%   ->  临界 CLV > %5.2f%%' % (nm, v * 100, v / (1 + v) * 100))
    print('  通道切换价值 (HKJC -> 平博) = %.2f pp' % ((vig['HKJC 1X2 开盘'] - vig['平博 1X2 开盘']) * 100))

    # ── 抽水归一后的审计异常率 ─────────────────────────────────────
    print('\n' + '=' * 64)
    print('【审计：去水概率比 p_pinnacle/p_hkjc】v6 用原始赔率比 1.25x 会误杀')
    raw = []
    byo = {0: [], 1: [], 2: []}
    for ho, po in pair.values():
        ph, pp = devig(ho), devig(po)
        for i in range(3):
            raw.append(po[i] / ho[i])
            byo[i].append(pp[i] / max(ph[i], 1e-9))
    raw = np.array(raw)
    print('  原始赔率比 >1.25: %.2f%%   (含 HKJC 抽水系统偏低造成的假异常)' % (100 * (raw > 1.25).mean()))
    for i, nm in [(0, '主胜'), (1, '平局'), (2, '客胜')]:
        a = np.array(byo[i])
        print('  %s 去水概率比 中位 %.3f  >1.25: %5.2f%%  >1.50: %5.2f%%'
              % (nm, np.median(a), 100 * (a > 1.25).mean(), 100 * (a > 1.5).mean()))

    # ── 阈值标定：δ(A,B) = max(1.25, p99.5 of p_B/p_A) ──────────────
    # 1.25 不能写死：公司对的抽水差、盘口类型（1X2 vs 直盘）都会改变分布宽度。
    # 1X2 三向去水尾部更厚，须单独标定；不同方向（主/平/客）也要分开标。
    print('\n' + '=' * 64)
    print('【阈值标定】delta(A,B) = max(1.25, p99.5 of p_B/p_A)   A=HKJC  B=平博')
    per_dir = {}
    for i, nm in [(0, '主胜'), (1, '平局'), (2, '客胜')]:
        a = np.array(byo[i])
        p = float(np.percentile(a, 99.5))
        per_dir[i] = max(1.25, p)
        print('  %s   n=%d  p99=%.3f  p99.5=%.3f  ->  delta=%s'
              % (nm, len(a), np.percentile(a, 99), p,
                 ('%.3f' % per_dir[i]) + ('  (p99.5 生效)' if p > 1.25 else '  (地板 1.25 生效)')))
    # 前后半段稳定性（按比赛时间排序）
    order = sorted([(k[1], v[0], v[1]) for k, v in pair.items()], key=lambda x: str(x[0]))
    n2 = len(order) // 2
    for i, nm in [(0, '主胜'), (1, '平局'), (2, '客胜')]:
        lo = [devig(kv[2])[i] / max(devig(kv[1])[i], 1e-9) for kv in order[:n2]]
        hi = [devig(kv[2])[i] / max(devig(kv[1])[i], 1e-9) for kv in order[n2:]]
        print('  %s 前后半段 p99.5: %.3f / %.3f  (稳定性)' % (nm, np.percentile(lo, 99.5), np.percentile(hi, 99.5)))
    drop = tot = 0
    for kv in order:
        h = devig(kv[1]); d = devig(kv[2])
        for i in range(3):
            tot += 1
            if d[i] / max(h[i], 1e-9) > per_dir[i]:
                drop += 1
    print('  标定后剔除率 %.2f%%   (固定 1.25 时为 %.2f%%)'
          % (100 * drop / tot, 100 * (raw > 1.25).mean()))
    print('  [直盘] 自有数据无 AH 报价字段 -> 直盘阈值无法标定，暂不可用')

    # ── 去重后漂移可预测性 ─────────────────────────────────────────
    if lgb is None:
        print('\n[skip] 未安装 lightgbm，跳过 R2 复现')
        return 0
    rows = sorted(full.values(), key=lambda x: x[5])
    n = len(rows)
    if n < 300:
        print('\n[skip] 样本不足 (%d)' % n)
        return 0
    print('\n' + '=' * 64)
    print('【去重后 漂移可预测性】 n=%d   %s ~ %s' % (n, rows[0][5], rows[-1][5]))
    XH = feats([r[0] for r in rows])
    XP = feats([r[2] for r in rows])
    XB = np.hstack([XH, XP])
    PAR = dict(objective='regression', learning_rate=0.05, num_leaves=15,
               min_data_in_leaf=50, verbose=-1, seed=42, num_threads=2)
    step = n // 3
    folds = [(0, step), (step, 2 * step), (2 * step, n)]

    def oos(X, y):
        out = []
        for a, b in folds:
            tr = [i for i in range(n) if not (a <= i < b)]
            te = list(range(a, b))
            bst = lgb.train(PAR, lgb.Dataset(X[tr], label=y[tr]), num_boost_round=120)
            out.append(r2(y[te], bst.predict(X[te])))
        return float(np.mean(out))

    for idx, nm in [(0, '主胜'), (1, '平局'), (2, '客胜')]:
        yh = np.array([r[1][idx] - r[0][idx] for r in rows])
        yp = np.array([r[3][idx] - r[2][idx] for r in rows])
        print('  %s  同公司HKJC %+.4f   同公司平博 %+.4f   跨公司->平博 %+.4f'
              % (nm, oos(XH, yh), oos(XP, yp), oos(XB, yp)))
    print('\n判据：同公司开盘价 R2 <= 0 -> 单家开盘价对漂移无预测力；')
    print('      跨公司 0.26~0.37 来自两家开盘价时序落差，不构成可执行 edge。')
    return 0


if __name__ == '__main__':
    sys.exit(main())
