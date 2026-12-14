# -*- coding: utf-8 -*-
"""下载 htmHwReport 的 webpack 分包（cnPpytCampusDetail/compositionReport），找接口名。"""
import re
import sys
from pathlib import Path

import requests

ROOT = Path(__file__).resolve().parent.parent
sys.stdout.reconfigure(encoding="utf-8", errors="replace")
OUT = ROOT / "out" / "h5"
s = requests.Session()
s.trust_env = False
s.headers["User-Agent"] = "Mozilla/5.0 (iPhone; CPU iPhone OS 16_0 like Mac OS X) AppleWebKit/605.1.15"

t = (OUT / "manifest.ee85ea581c393051196b.js").read_text(encoding="utf-8", errors="ignore")
# 只取 static/js 之后那张 {chunkId:"hash"} 表
i = t.find("static/js")
m = re.search(r"\{[0-9]+:\"[0-9a-f]{8,}\"[^{}]*\}", t[i:])
js_map = dict(re.findall(r'(\d+):"([0-9a-f]+)"', m.group(0))) if m else {}
print("js chunks:", len(js_map))
print("chunks in map:", len(js_map))
want = [79, 37, 59, 33, 68, 16, 10, 60, 54, 91, 2, 3, 5, 6, 7, 8, 11, 13, 17, 18, 19, 20, 21, 24, 25, 27, 28, 30, 36, 39, 41, 42, 43, 44, 45, 46, 47, 48, 50, 51, 52, 53, 55, 56, 58, 62, 63, 65, 66, 71, 74, 75, 77, 78, 82, 84, 85, 88, 90]
for cid in want:
    h = js_map.get(str(cid))
    if not h:
        continue
    url = f"https://static.zhixue.com/parentapp/htmHwReport/2.0.1343/static/js/{cid}.{h}.js"
    fp = OUT / f"chunk_{cid}.js"
    if fp.exists() and fp.stat().st_size > 100:
        continue
    try:
        r = s.get(url, timeout=60)
        if r.status_code == 200 and len(r.text) > 100:
            fp.write_text(r.text, encoding="utf-8", errors="ignore")
            print("  got", cid, len(r.text))
    except Exception as exc:  # noqa: BLE001
        print("  ERR", cid, exc)
print("done")
