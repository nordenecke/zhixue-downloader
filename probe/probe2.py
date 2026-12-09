"""探测 newToken 所需 cookie，并抓取学生端页面脚本清单。"""
import json
import re

import requests

requests.packages.urllib3.disable_warnings()
CFG = json.load(open(r"D:\workspace\zhixue-downloader\zhixue_config.json", encoding="utf-8"))
UID, SESSION, TOKEN = CFG["uid"], CFG["tlsysSessionId"], CFG["token"]

UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) "
      "Chrome/132.0.0.0 Safari/537.36")


def new_token(cookie):
    h = {
        "Accept": "application/json, text/plain, */*",
        "Accept-Language": "zh-CN,zh;q=0.9",
        "Referer": "https://www.zhixue.com/middlehomework/web-student/views/",
        "User-Agent": UA,
        "appName": "com.iflytek.zxzy.web.zx.stu",
        "Host": "www.zhixue.com",
        "Cookie": cookie,
    }
    r = requests.get("https://www.zhixue.com/middleweb/newToken", headers=h, verify=False, timeout=20)
    try:
        j = r.json()
    except Exception:
        return None, r.text[:300]
    return j.get("result", {}).get("token"), j


print("uid from config:", repr(UID))
for label, cookie in [
    ("session only", f"tlsysSessionId={SESSION}"),
    ("ui+session", f"ui={UID.strip()}; tlsysSessionId={SESSION}"),
]:
    tk, raw = new_token(cookie)
    print(f"[{label}] token={'OK ' + tk[:24] if tk else 'NULL'}")
    if not tk:
        print("   raw:", json.dumps(raw, ensure_ascii=False)[:300])

# --- 页面脚本清单 ---
for url in ["https://mhw.zhixue.com/zhixuestudent/views/homeworkReport/homework-report.html",
            "https://www.zhixue.com/middlehomework/web-student/views/"]:
    try:
        r = requests.get(url, headers={"User-Agent": UA}, verify=False, timeout=25)
        print(f"\n=== {url} -> {r.status_code} len={len(r.content)}")
        r.encoding = r.apparent_encoding or "utf-8"
        html = r.text
        print("title:", (re.search(r"<title>(.*?)</title>", html, re.S) or [None, "?"])[1][:80])
        srcs = re.findall(r'<script[^>]+src="([^"]+)"', html)
        hrefs = re.findall(r'<link[^>]+href="([^"]+)"', html)
        print("scripts:", len(srcs), "styles:", len(hrefs))
        for s in srcs[:15]:
            print("  S", s)
        for s in hrefs[:10]:
            print("  L", s)
        if len(html) < 4000:
            print("HTML HEAD:", html[:1500].replace("\n", " "))
    except Exception as e:
        print("ERR", url, e)
