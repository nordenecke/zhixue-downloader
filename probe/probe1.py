"""临时探针：验证 cookie/token 是否可用，并抓取作业列表结构。"""
import json
import re
import ssl
import sys
import time

import requests

requests.packages.urllib3.disable_warnings()

CFG = json.load(open(r"D:\workspace\zhixue-downloader\zhixue_config.json", encoding="utf-8"))
UID = CFG["uid"]
SESSION = CFG["tlsysSessionId"]
TOKEN = CFG["token"]


def show(name, obj, limit=3000):
    s = json.dumps(obj, ensure_ascii=False, indent=1)
    print(f"\n===== {name} =====\n{s[:limit]}")


H_WEB = {
    "Accept": "application/json, text/plain, */*",
    "Accept-Language": "zh-CN,zh;q=0.9",
    "Referer": "https://www.zhixue.com/middlehomework/web-student/views/",
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/132.0.0.0 Safari/537.36",
    "appName": "com.iflytek.zxzy.web.zx.stu",
    "Host": "www.zhixue.com",
    "Cookie": f"tlsysSessionId={SESSION}",
}
H_APP = {
    "Host": "www.zhixue.com",
    "sucOriginAppKey": "zhixue_student",
    "User-Agent": "zhixue_student/1.0.2026 (iPhone; iOS 16.2; Scale/3.00)",
    "appName": "com.zhixue.student",
    "Accept": "*/*",
    "sucUserToken": TOKEN,
}
H_MHW = {
    "Host": "mhw.zhixue.com",
    "Content-Type": "application/json",
    "Accept": "application/json, text/plain, */*",
    "appName": "com.zhixue.student",
    "sucOriginAppKey": "zhixue_student",
    "Origin": "https://mhw.zhixue.com",
    "User-Agent": "Mozilla/5.0 (iPhone; CPU iPhone OS 16_2 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko)",
    "Referer": "https://mhw.zhixue.com/zhixuestudent/views/homeworkReport/homework-report.html",
    "sucUserToken": TOKEN,
    "Authorization": TOKEN,
}

r = requests.get(f"https://www.zhixue.com/container/app/checkToken?token={TOKEN}", headers=H_WEB, verify=False, timeout=20)
print("checkToken status", r.status_code)
show("checkToken", r.json())


def api_post(path, params=None, new_token=True):
    if new_token:
        r0 = requests.get("https://www.zhixue.com/middleweb/newToken", headers=H_WEB, verify=False, timeout=20)
        tk = r0.json().get("result", {}).get("token")
        print("\nnewToken ok:", bool(tk), (tk or "")[:30])
        if tk:
            H_MHW["sucUserToken"] = tk
            H_MHW["Authorization"] = tk
        show("newToken raw", r0.json(), 500)
    body = {"base": {"appId": "APP"}, "params": params or {}}
    r = requests.post(f"https://mhw.zhixue.com{path}", headers=H_MHW, json=body, verify=False, timeout=20)
    print("POST", path, r.status_code)
    return r.json()


show("subjects", api_post("/hw/answer/homework/subjects"))

lst = requests.get(
    "https://mhw.zhixue.com/homework_middle_service/stuapp/getStudentHomeWorkList"
    f"?completeStatus=1&createTime={int(time.time()*1000)}&pageIndex=2&pageSize=3&subjectCode=-1&token={TOKEN}",
    headers={"Host": "mhw.zhixue.com", "sucOriginAppKey": "zhixue_student",
             "User-Agent": "zhixue_student/1.0.2026 (iPhone; iOS 16.2; Scale/3.00)",
             "appName": "com.zhixue.student", "Accept": "*/*", "sucUserToken": TOKEN},
    verify=False, timeout=20)
print("\nhw list status", lst.status_code)
j = lst.json()
print("code", j.get("code"), "keys", list(j.get("result", {}).keys()) if isinstance(j.get("result"), dict) else type(j.get("result")))
show("hw list", {k: v for k, v in j.items() if k != "result"}, 400)
res = j.get("result", {})
show("hw list result meta", {k: v for k, v in res.items() if k != "list"} if isinstance(res, dict) else res, 800)
if isinstance(res, dict) and res.get("list"):
    show("first hw", res["list"][0], 3000)
