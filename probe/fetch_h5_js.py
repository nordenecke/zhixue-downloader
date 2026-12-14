# -*- coding: utf-8 -*-
"""抓 htmHwReport 的 JS，搜作文/点评接口名。"""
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

html = (OUT / "htmHwReport.html").read_text(encoding="utf-8") if (OUT / "htmHwReport.html").exists() else \
    s.get("https://www.zhixue.com/parentapp/htmHwReport/index.html", timeout=30).text
assets = re.findall(r'(?:src|href)=["\']?([^"\'\s>]+\.(?:js|css))', html)
print("assets:", len(assets))
texts = []
for a in assets:
    if not a.endswith(".js"):
        continue
    url = a if a.startswith("http") else "https:" + a
    try:
        r = s.get(url, timeout=60)
    except Exception as exc:  # noqa: BLE001
        print("ERR", url, exc)
        continue
    name = url.rsplit("/", 1)[-1]
    (OUT / name).write_text(r.text, encoding="utf-8", errors="ignore")
    texts.append((name, len(r.text)))
    print("  got", name, r.status_code, len(r.text))
names = []
for name, _n in texts:
    t = (OUT / name).read_text(encoding="utf-8", errors="ignore")
    for m in re.finditer(r"[\"'`]([^\"'`]*(?:composition|ppyt|zhw|zuowen|report)[^\"'`]*)[\"'`]", t, re.I):
        u = m.group(1)
        if "/" in u and len(u) < 160 and " " not in u:
            names.append(u)
seen = set()
for u in names:
    if u in seen:
        continue
    seen.add(u)
    if any(k in u.lower() for k in ("composition", "ppyt", "zhw", "zuowen", "wow", "composition", "report")):
        print("  path:", u[:150])
print("total paths:", len(seen))
