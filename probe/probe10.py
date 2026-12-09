"""探测 mhw 错题本接口（带完整 app 头）。"""
import json

import requests

requests.packages.urllib3.disable_warnings()
CFG = json.load(open(r"D:\workspace\zhixue-downloader\zhixue_config.json", encoding="utf-8"))
TOKEN, SID = CFG["token"], CFG["tlsysSessionId"]
BASE = "https://mhw.zhixue.com"
H = {
    "Host": "mhw.zhixue.com",
    "Content-Type": "application/json",
    "Accept": "application/json, text/plain, */*",
    "appName": "com.zhixue.student",
    "sucOriginAppKey": "zhixue_student",
    "Accept-Language": "zh-CN,zh-Hans;q=0.9",
    "Origin": "https://mhw.zhixue.com",
    "User-Agent": ("Mozilla/5.0 (iPhone; CPU iPhone OS 16_2 like Mac OS X) AppleWebKit/605.1.15 "
                   "(KHTML, like Gecko)"),
    "Referer": "https://mhw.zhixue.com/zhixuestudent/views/homeworkReport/homework-report.html",
    "sucUserToken": TOKEN,
    "Authorization": TOKEN,
    "Connection": "keep-alive",
}
s = requests.Session()
s.trust_env = False
s.headers.update(H)
s.cookies.set("tlsysSessionId", SID, domain=".zhixue.com")
s.cookies.set("token", TOKEN, domain=".zhixue.com")

BASEBODY = {"base": {"appId": "APP", "extend": {}, "packageName": "", "sysType": "", "sysVersion": ""}}


def post(path, params):
    body = dict(BASEBODY)
    body["params"] = params
    r = s.post(BASE + path, json=body, timeout=30)
    if r.status_code != 200:
        return {"_http": r.status_code, "_text": r.text[:200]}
    try:
        return r.json()
    except Exception:
        return {"_nonjson": r.text[:200]}


def show(path, params):
    j = post(path, params)
    print("=" * 18, path, json.dumps(params, ensure_ascii=False))
    if "_http" in j:
        print("  ", j)
        return j
    print("  code=", j.get("code"), "msg=", j.get("message"), "errorCode=", j.get("errorCode"))
    res = j.get("result")
    txt = json.dumps(res, ensure_ascii=False)
    print("  result len=", len(txt), txt[:900])
    return j


show("/homework_middle_service/wrongTopicBookService/getSelectConditions", {})
show("/homework_middle_service/wrongTopicBookService/getWrongTopicList2",
     {"pageIndex": 1, "pageSize": 5})
show("/homework_middle_service/wrongTopicBookService/getWrongTopicList",
     {"pageIndex": 1, "pageSize": 5})
