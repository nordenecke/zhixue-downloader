# -*- coding: utf-8 -*-
"""看学情报告 H5 页面引用的 JS，找中文作文的详情接口名。"""
import re
import sys
from pathlib import Path

import requests

ROOT = Path(__file__).resolve().parent.parent
sys.stdout.reconfigure(encoding="utf-8", errors="replace")
OUT = ROOT / "out" / "h5"
OUT.mkdir(parents=True, exist_ok=True)
s = requests.Session()
s.trust_env = False
s.headers["User-Agent"] = "Mozilla/5.0 (iPhone; CPU iPhone OS 16_0 like Mac OS X) AppleWebKit/605.1.15"

for page in ("https://www.zhixue.com/parentapp/htmHwReport/index.html",
             "https://www.zhixue.com/parentapp/htmExamReport/index.html"):
    try:
        r = s.get(page, timeout=30)
    except Exception as exc:  # noqa: BLE001
        print("ERR", page, exc)
        continue
    print("=" * 30, page, r.status_code, len(r.text))
    (OUT / (page.rsplit("/", 2)[-2] + ".html")).write_text(r.text, encoding="utf-8")
    for m in re.finditer(r'(?:src|href)=["\']?([^"\'\s>]+\.(?:js|css))', r.text):
        print("  asset:", m.group(1)[:160])
