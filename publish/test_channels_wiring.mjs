// publish/test_channels_wiring.mjs — 频道取数口守卫（防「接错盘口」复发）：
// ① bd 必须用 markets.bd.open = 北单「让球胜平负」整数让球盘（bd.handicap 是「胜负过关」半球盘）；
// ② hg 必须用 markets.bd.cur = 北单「胜负过关」2way 半球盘（水位），不是 markets.ah 亚盘；
// ③ jz 两块盘口不能是同一份数据：主盘/让球盘用让球三向，o 块用无让球三向；
// ④ 缺正确盘口时整条不输出（不拿半球盘糊弄三向、不拿亚盘糊弄胜负过关）；
// ⑤ normalize.bd_handicaps（legacy 桥）产出与 beidan500.build_bd 同形载荷（open/cur 两套）。
import { execFileSync } from "node:child_process";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";

const ROOT = join(dirname(fileURLToPath(import.meta.url)), "..");

const PY = String.raw`
import json
from compute.predict import channels as C
from ingest.align import normalize as N

fact = {
    "fid": "T1", "date": "2026-12-17",
    "markets": {
        "1x2": {"odds": [2.10, 3.30, 3.60]},
        "ou": {"line": 2.5, "over": 0.95, "under": 0.95},
        "ah": {"handicap": 0.25, "home": 0.90, "away": 0.98},
        "bd": {"handicap": 1.5, "handicap_raw": -1.5,
               "open": {"handicap": 2.0, "handicap_raw": -2.0,
                        "home": 4.5, "draw": 3.0, "away": 0.9, "push": True,
                        "odds": [5.5, 4.0, 1.9]},
               "cur": {"handicap": 1.5, "handicap_raw": -1.5,
                       "home": 0.90, "away": 0.95, "odds": [1.90, 1.95]}},
        "jz": {"handicap": 1.0, "handicap_raw": -1.0, "odds": [3.2, 3.4, 2.2]},
    },
    "form": {},
}
pred = C.predict_fact(fact)
ch = pred["channels"]
out = {}

hg = ch.get("hg") or {}
bd = ch.get("bd") or {}
jz = ch.get("jz") or {}

out["hg_uses_bd_cur"] = hg.get("handicap") == 1.5
out["hg_not_asian"] = hg.get("handicap") != 0.25
out["hg_odds"] = hg.get("odds") == [1.9, 1.95]
out["bd_uses_open_int"] = bd.get("handicap") == 2.0
out["bd_not_cur"] = bd.get("handicap") != 1.5
out["bd_three_way"] = len(bd.get("probs") or []) == 3 and (bd.get("probs") or [0, 0, 0])[1] > 0.05
out["bd_odds"] = bd.get("odds") == [5.5, 4.0, 1.9]
out["jz_plain"] = (jz.get("plain") or {}).get("pick_cn") in ("主胜", "平局", "客胜")
out["jz_p3"] = len(jz.get("p3") or []) == 3
out["jz_two_boards_differ"] = bool(jz.get("p3")) and jz.get("p3") != jz.get("probs")

# 只有半球 flat（无 open / 无 cur）→ 两条都整条不输出，绝不将就
f2 = json.loads(json.dumps(fact))
f2["markets"]["bd"] = {"handicap": 1.5, "handicap_raw": -1.5}
p2 = C.predict_fact(f2)
c2 = p2["channels"]
out["bd_skip_without_open"] = "bd" not in c2 or (c2.get("bd") or {}).get("status") == "skip"
out["hg_skip_without_cur"] = "hg" not in c2 or (c2.get("hg") or {}).get("status") == "skip"

# legacy 桥：bjdc_pool → 同形载荷
doc = {"rows": [{"date": "2026-12-17", "num": "11", "period": "1", "hit": {"fid": "900"},
                 "open": {"hcp": "-2", "text": "让2", "sp": ["5.50", "4.00", "1.90"],
                          "water": ["4.50", "3.00", "0.90"]},
                 "cur": {"hcp": "-1.5", "text": "半球", "sp": ["1.90", "1.95"],
                         "water": ["0.90", "0.95"]}}]}
pay = N.bd_handicaps(doc)["900"]
out["nz_open"] = pay["open"]["handicap"] == 2.0 and pay["open"]["draw"] == 3.0 and pay["open"]["push"] is True
out["nz_cur"] = pay["cur"]["handicap"] == 1.5 and pay["cur"]["away"] == 0.95
out["nz_head"] = pay["handicap"] == 1.5 and pay["handicap_raw"] == -1.5
print(json.dumps(out, ensure_ascii=False))
`;

export default {
  name: "channels_wiring",
  run() {
    const failures = [];
    let total = 0;
    const ok = (c, label) => { total++; if (!c) failures.push(label); };
    let res = {};
    try {
      const raw = execFileSync("python3", ["-c", PY], { cwd: ROOT, encoding: "utf8", timeout: 120000 });
      res = JSON.parse(raw.trim().split("\n").pop());
    } catch (e) {
      return { passed: 0, total: 1, failures: ["python 侧通道守卫跑不起来: " + String(e).slice(0, 300)] };
    }
    const checks = [
      ["hg_uses_bd_cur", "hg(胜负过关) 取 markets.bd.cur 半球盘"],
      ["hg_not_asian", "hg 不再读 markets.ah（亚盘四分之一盘）"],
      ["hg_odds", "hg 带上北单胜负过关 SP"],
      ["bd_uses_open_int", "bd(北单) 取 markets.bd.open 整数让球盘"],
      ["bd_not_cur", "bd 不再拿 bd.handicap(胜负过关半球盘) 当让球胜平负"],
      ["bd_three_way", "bd 三向概率齐全且让平不为 0"],
      ["bd_odds", "bd 带上开盘 SP"],
      ["jz_plain", "jz.o 用无让球三向（主胜/平局/客胜）"],
      ["jz_p3", "jz.p3 三向概率齐全"],
      ["jz_two_boards_differ", "竞足两个盘口不是同一份数据"],
      ["bd_skip_without_open", "bd 无 open 盘口时整条不输出"],
      ["hg_skip_without_cur", "hg 无 cur 盘口时整条不输出"],
      ["nz_open", "legacy 桥 bd_handicaps 产出 open(整数让球+让平+走盘)"],
      ["nz_cur", "legacy 桥产出 cur(胜负过关半球盘+水位)"],
      ["nz_head", "legacy 桥顶层 handicap 仍为即时盘（兼容旧读法）"],
    ];
    for (const [k, label] of checks) ok(res[k] === true, label);
    return { passed: total - failures.length, total, failures };
  },
};
