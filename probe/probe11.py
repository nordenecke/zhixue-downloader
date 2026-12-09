"""错题本 3003 排查：token 位置排列组合。"""
import json

import requests

requests.packages.urllib3.disable_warnings()
CFG = json.load(open(r"D:\workspace\zhixue-downloader\zhixue_config.json", encoding="utf-8"))
TOKEN, SID = CFG["token"], CFG["tlsysSessionId"]
BASE = "https://mhw.zhixue.com"
PATH = "/homework_middle_service/wrongTopicBookService/getSelectConditions"
UA_M = ("Mozilla/5.0 (iPhone; CPU iPhone OS 16_2 like Mac OS X) AppleWebKit/605.1.15 "
        "(KHTML, like Gecko) Movil Safari/604.1")

s = requests.Session()
s.trust_env = False
s.cookies.set("tlsysSessionId", SID, domain=".zhixue.com")
s.cookies.set("token", TOKEN, domain=".zhixue.com")

BODY = {"base": {"appId": "APP", "extend": {}, "packageName": "", "sysType": "", "sysVersion": ""},
        "params": {}}

variants = {
    "hdr_only": ({}, {}),
    "hdr+query_token": ({}, {"token": TOKEN}),
    "hdr+query_suc": ({}, {"sucUserToken": TOKEN}),
    "hdr_appname": ({"appName": "com.zhixue.student", "sucOriginAppKey": "zhixue_student"}, {}),
    "hdr+XToken": ({"XToken": TOKEN}, {}),
    "body_token": ({}, {}),
}
for name, (extra, q) in variants.items():
    h = {"Content-Type": "application/json", "User-Agent": UA_M,
         "sucUserToken": TOKEN, "Authorization": TOKEN}
    h.update(extra)
    body = dict(BODY)
    if name == "body_token":
        body["token"] = TOKEN
    r = s.post(BASE + PATH, params=q or None, headers=h, json=body, timeout=30)
    try:
        j = r.json()
        print(f"{name:18s} http={r.status_code} code={j.get('code')} msg={j.get('message')} errorInfo={j.get('errorInfo')}")
    except Exception:
        print(f"{name:18s} http={r.status_code} nonjson {r.text[:120]}")

# 对照：已知可用的 POST /hw/answer/homework/subjects
r = s.post(BASE + "/hw/answer/homework/subjects",
           headers={"Content-Type": "application/json", "User-Agent": UA_M,
                    "sucUserToken": TOKEN, "Authorization": TOKEN},
           json={"base": {"appId": "APP"}, "params": {}}, timeout=30)
print("subjects:", r.status_code, r.text[:120])

# GET 变体
r = s.get(BASE + PATH, params={"token": TOKEN},
          headers={"User-Agent": UA_M, "sucUserToken": TOKEN}, timeout=30)
print("GET:", r.status_code, r.text[:160])
