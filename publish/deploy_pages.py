#!/usr/bin/env python3
"""publish/deploy_pages.py — 把 dist/pages/ 推到 <remote> 的 gh-pages 分支（Pages 出口）。

· gh-pages 是**纯建站产物分支**：每次整站替换（force push），不混入 master 历史。
· 推送前先自检 dist/pages（publish/gen_pages.py::check），不通过就拒绝推。
· 远端 Pages 是否启用不影响本脚本；推送后用 git ls-remote 复核 remote==local。
· 未加 --push 只做干跑：打印将要推送的文件清单与指纹。

用法：python3 publish/deploy_pages.py [--push] [--remote origin] [--branch gh-pages]
"""
from __future__ import annotations

import argparse
import json
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from publish import gen_pages as GP  # noqa: E402

PAGES = ROOT / "dist" / "pages"
SSH = "ssh -o HostKeyAlias=github.com -p 443"


def git(args: list[str], cwd: Path, check: bool = True) -> subprocess.CompletedProcess:
    return subprocess.run(["git", *args], cwd=str(cwd), capture_output=True,
                          text=True, timeout=300, check=False if not check else None)


def remote_url(name: str) -> str:
    p = git(["remote", "get-url", name], ROOT)
    return (p.stdout or "").strip()


def push(pages: Path, remote: str, branch: str) -> dict:
    url = remote_url(remote)
    if not url:
        return {"ok": False, "error": "读不到 remote %s" % remote}
    doc = json.loads((pages / "data" / "v2.json").read_text())
    stamp = json.loads((pages / "data" / "v2_stamp.json").read_text())["v"]
    tmp = Path(tempfile.mkdtemp(prefix="fcpages"))
    try:
        for p in pages.rglob("*"):
            if p.is_file():
                tgt = tmp / p.relative_to(pages)
                tgt.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(p, tgt)
        git(["init", "-q", "-b", branch], tmp)
        git(["config", "user.name", "football-core-bot"], tmp)
        git(["config", "user.email", "bot@football-core.local"], tmp)
        git(["add", "-A"], tmp)
        msg = "deploy: v2 %s count=%d" % (stamp, (doc.get("meta") or {}).get("count") or 0)
        git(["commit", "-q", "-m", msg], tmp)
        head = git(["rev-parse", "HEAD"], tmp).stdout.strip()
        r = subprocess.run(
            ["git", "-c", "core.sshCommand=%s" % SSH, "push", "--force", url,
             "%s:%s" % ("HEAD", branch)],
            cwd=str(tmp), capture_output=True, text=True, timeout=600)
        if r.returncode != 0:
            return {"ok": False, "error": (r.stderr or r.stdout)[-500:], "msg": msg}
        ls = subprocess.run(
            ["git", "-c", "core.sshCommand=%s" % SSH, "ls-remote", url, branch],
            cwd=str(tmp), capture_output=True, text=True, timeout=300)
        line = (ls.stdout or "").strip().split("\n")[0]
        rsha = line.split("\t")[0] if line else ""
        return {"ok": rsha == head, "msg": msg, "local": head, "remote": rsha,
                "url": url.replace("bily1258-design/", "bily1258-design/")}
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--push", action="store_true")
    ap.add_argument("--remote", default="origin")
    ap.add_argument("--branch", default="gh-pages")
    ap.add_argument("--pages", default=str(PAGES))
    a = ap.parse_args(argv)

    pages = Path(a.pages)
    v2 = pages / "data" / "v2.json"
    if not v2.exists():
        print(json.dumps({"error": "缺 %s（先跑 publish/gen_pages.py）" % v2}, ensure_ascii=False))
        return 2
    errs = GP.check(json.loads(v2.read_text()), pages)
    if errs:
        print(json.dumps({"refused": "gen_pages 自检未过", "errors": errs[:10]}, ensure_ascii=False))
        return 1
    files = sorted(str(p.relative_to(pages)) for p in pages.rglob("*") if p.is_file())
    info = {"pages": str(pages), "n_files": len(files), "files": files,
            "stamp": json.loads((pages / "data" / "v2_stamp.json").read_text())["v"],
            "branch": a.branch, "remote": a.remote}
    if not a.push:
        info["dry_run"] = True
        print(json.dumps(info, ensure_ascii=False))
        return 0
    res = push(pages, a.remote, a.branch)
    info.update(res)
    print(json.dumps(info, ensure_ascii=False))
    return 0 if res.get("ok") else 1


if __name__ == "__main__":
    sys.exit(main())
