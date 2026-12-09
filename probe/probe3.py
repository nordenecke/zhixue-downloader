"""抓取学生端 SPA 入口与 JS 包，搜索接口路径关键字。"""
import json
import os
import re

import requests

requests.packages.urllib3.disable_warnings()
UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) "
      "Chrome/132.0.0.0 Safari/537.36")
OUT = os.path.join(os.path.dirname(__file__), "js")
os.makedirs(OUT, exist_ok=True)

pages = [
    "https://mhw.zhixue.com/zhixuestudent/",
    "https://mhw.zhixue.com/zhixuestudent/views/homeworkReport/homework-report.html",
    "https://www.zhixue.com/middlehomework/web-student/views/",
]
for url in pages:
    r = requests.get(url, headers={"User-Agent": UA}, verify=False, timeout=25)
    r.encoding = "utf-8"
    html = r.text
    print(f"\n=== {url} -> {r.status_code} len={len(html)}")
    # 内嵌 js 里的资源引用
    assets = re.findall(r'(?:src|href)="([^"]+\.(?:js|css))"', html)
    more = re.findall(r'["\'](/[^"\']*?\.js)["\']', html)
    print("assets:", assets)
    print("inline js refs:", more[:20])
    base = re.match(r"(https://[^/]+)", url).group(1)
    for a in set(assets + more):
        if a.startswith("//"):
            a = "https:" + a
        elif a.startswith("/"):
            a = base + a
        elif not a.startswith("http"):
            continue
        name = re.sub(r"[^\w.-]", "_", a.split("?")[0].rsplit("/", 1)[-1])
        path = os.path.join(OUT, name)
        if os.path.exists(path):
            continue
        try:
            rr = requests.get(a, headers={"User-Agent": UA}, verify=False, timeout=30)
            rr.encoding = "utf-8"
            open(path, "w", encoding="utf-8", errors="replace").write(rr.text)
            print(f"  saved {name} {len(rr.content)}B")
        except Exception as e:
            print("  fail", a, e)
    if "<app-root" in html or "id=\"app\"" in html:
        print("  (looks like SPA shell)")
