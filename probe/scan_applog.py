# -*- coding: utf-8 -*-
"""在抓包的 app 日志流（appRunLog / userActionLog）里找作文相关请求 URL。"""
import glob
import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.stdout.reconfigure(encoding="utf-8", errors="replace")
KEYS = ("composition", "ppyt", "zhw", "zuowen", "wow/", "report", "aireport", "essay", "writing")

for fp in sorted(glob.glob(str(ROOT / "probe" / "cap" / "*" / "flows" / "*.json"))):
    try:
        d = json.loads(Path(fp).read_text(encoding="utf-8", errors="ignore"))
    except Exception:
        continue
    url = str(d.get("url", ""))
    if not any(k in url for k in ("appRunLog", "userActionLog")):
        continue
    body = str(d.get("response_body", ""))
    hits = set()
    for m in re.finditer(r"https?://[^\s\"'\\<>]+", body):
        u = m.group(0)
        if any(k in u.lower() for k in KEYS):
            hits.add(u[:200])
    print(Path(fp).name, "len", len(body), "hits", len(hits))
    for h in sorted(hits)[:40]:
        print("   ", h)
