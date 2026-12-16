// compute/engine/src/config.mjs — 口径注入点。
// 源文件里是 null；publish/gen_real.py 先落 dist/config.json，
// compute/engine/build.mjs 再把该 JSON 内联替换掉占位符 null，
// 因此 dist/engine.final.js 单文件自带口径，不读任何外部文件。
export const CFG = /*__FC_CONFIG__*/ null;

export function cfgGet(path, dflt) {
  let o = CFG;
  for (const k of String(path).split(".")) {
    if (o == null) return dflt;
    o = o[k];
  }
  return o === undefined || o === null ? dflt : o;
}

export const CFG_VERSIONS = () => (CFG && CFG._meta && CFG._meta.versions) || {};
