# -*- coding: utf-8 -*-
"""看 zzclass / 静态资源域名抓到的路径，找中文作文相关页面。"""
import glob
import re
import sys
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.stdout.reconfigure(encoding="utf-8", errors="replace")
PAT = re.compile(r"https?://([A-Za-z0-9.\-:]+)(/[^\s\"'\\<>)}\]]*)?")
c = Counter()
for fp in glob.glob(str(ROOT / "probe" / "cap" / "*" / "flows" / "*.json")):
    try:
        s = open(fp, encoding="utf-8", errors="ignore").read()
    except OSError:
        continue
    for m in PAT.finditer(s):
        h = m.group(1).lower()
        if not any(k in h for k in ("zzclass", "static.zhixue", "h5.", "www.zhixue.com/parentapp")):
            continue
        p = (m.group(2) or "").split("?")[0]
        c[(h, p[:120])] += 1
for (h, p), n in c.most_common(80):
    print(f"{n:4d} {h}{p}")
