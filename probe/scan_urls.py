# -*- coding: utf-8 -*-
"""扫描抓包里的 URL（含日志体），找作文/点评相关的域名与路径。"""
import glob
import json
import re
import sys
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.stdout.reconfigure(encoding="utf-8", errors="replace")

PAT = re.compile(r"https?://([A-Za-z0-9.\-:]+)(/[^\s\"'\\<>)}\]]*)?")
HOSTS = Counter()
PATHS = Counter()
KEYS = ("compos", "zuowen", "zhw", "writ", "essay", "ppyt", "report")
for fp in glob.glob(str(ROOT / "probe" / "cap" / "*" / "flows" / "*.json")):
    try:
        s = open(fp, encoding="utf-8", errors="ignore").read()
    except OSError:
        continue
    for m in PAT.finditer(s):
        h = m.group(1).lower()
        if not any(k in h for k in ("zhixue", "iflytek", "zzclass")):
            continue
        HOSTS[h] += 1
        p = (m.group(2) or "")
        if any(k in p.lower() for k in KEYS):
            PATHS[(h, p.split("?")[0][:90])] += 1
print("hosts:")
for h, c in HOSTS.most_common(30):
    print(f"  {c:5d} {h}")
print("paths:")
for (h, p), c in PATHS.most_common(60):
    print(f"  {c:4d} {h}{p}")
