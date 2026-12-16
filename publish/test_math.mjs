// publish/test_math.mjs — 去水 / 泊松 / 盘口覆盖 / 评星的数学不变量。
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";

const HERE = dirname(fileURLToPath(import.meta.url));
const ENGINE = join(HERE, "..", "dist", "engine.final.js");

export default {
  name: "math_invariants(去水/泊松/盘口/评星)",
  async run() {
    const E = await import(ENGINE);
    const cases = [];
    const near = (a, b, t = 1e-6) => Math.abs(a - b) <= t;
    const chk = (name, ok, detail = "") => cases.push({ name, ok, detail });

    // 去水：等赔率 → 均匀
    let d = E.dewater([1.9, 1.9, 1.9]);
    chk("dewater 等赔率 → 各 1/3", d.p.every((x) => near(x, 1 / 3, 1e-6)), JSON.stringify(d.p));
    // 去水：概率和恒为 1（多种赔率形态）
    for (const o of [[1.4, 4.6, 8.2], [2.1, 3.3, 3.6], [1.05, 12, 25], [3.2, 3.2, 2.35]]) {
      const p = E.dewater(o).p;
      chk(`dewater(${o}) Σ=1`, near(p.reduce((a, x) => a + x, 0), 1, 1e-9), p.map((x) => x.toFixed(4)).join(","));
      chk(`dewater(${o}) 与赔率反序`, [[0, 1], [1, 2], [0, 2]].every(([i, j]) =>
        o[i] > o[j] ? p[i] <= p[j] + 1e-12 : (o[i] < o[j] ? p[i] >= p[j] - 1e-12 : true)));
    }
    // 泊松：三向和为 1
    for (const [lh, la] of [[1.35, 1.15], [0.6, 2.4], [2.9, 0.4]]) {
      const t = E.tri(lh, la);
      chk(`tri(${lh},${la}) Σ=1`, near(t.reduce((a, x) => a + x, 0), 1, 1e-6), t.join(","));
    }
    // 泊松：Top3 总进球概率降序
    const tops = E.topTotalGoals(1.6, 1.1, 3);
    chk("topTotalGoals 降序", tops[0].prob >= tops[1].prob && tops[1].prob >= tops[2].prob);
    chk("topTotalGoals 长度=3", tops.length === 3);
    // 半球盘 2way：和为 1
    let [w, l] = E.handicap2way(1.6, 1.1, -0.5);
    chk("handicap2way Σ=1", near(w + l, 1, 1e-6), `${w},${l}`);
    // 3way 让球：和为 1，且让平在整数盘上非零
    let p3 = E.handicap3way(1.6, 1.1, -1);
    chk("handicap3way Σ=1", near(p3.reduce((a, x) => a + x, 0), 1, 1e-6), p3.join(","));
    chk("handicap3way 整盘让平 > 0", p3[1] > 0);
    // 评星单调：概率越大星不降
    for (const ch of ["hk", "tg", "hg", "jz"]) {
      let prev = -1, mono = true;
      for (let p = 0.30; p <= 0.95; p += 0.01) {
        const s = E.starOf(ch, p);
        if (s < prev) mono = false;
        prev = s;
      }
      chk(`starOf(${ch}) 单调不降`, mono);
      chk(`starOf(${ch}) 区间 0..5`, [0.2, 0.5, 0.7, 0.9].every((p) => E.starOf(ch, p) >= 0 && E.starOf(ch, p) <= 5));
    }
    // 温度校准保持归一
    const cal = E.calibrateTri([0.5, 0.3, 0.2], "hk");
    chk("calibrateTri Σ=1", near(cal.reduce((a, x) => a + x, 0), 1, 1e-9));
    // 深盘观望：|handicap| >= 1.5 → ★0
    const [st2] = E.applyAdjust(4, { handicap: -1.75 });
    chk("深盘 ≥1.5 → ★0 观望", st2 === 0);
    // λ 反解：三向概率与去水一致（方向级一致性）
    const lam = E.solve(0.5, 0.27, 0.23, 2.6, "over_under");
    const back = E.tri(lam.lh, lam.la);
    chk("solve 反解回代三向一致", Math.abs(back[0] - 0.5) < 0.02 && Math.abs(back[2] - 0.23) < 0.02,
      `${back.map((x) => x.toFixed(4))}`);

    const passed = cases.filter((c) => c.ok).length;
    const failures = cases.filter((c) => !c.ok).map((c) => `${c.name} :: ${c.detail}`);
    return { passed, total: cases.length, failures };
  },
};
