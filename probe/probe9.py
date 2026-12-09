"""探测 mhw 错题本接口 wrongTopicBookService。"""
import json

import requests

requests.packages.urllib3.disable_warnings()
CFG = json.load(open(r"D:\workspace\zhixue-downloader\zhixue_config.json", encoding="utf-8"))
TOKEN = CFG["token"]
BASE = "https://mhw.zhixue.com"
UA = ("Mozilla/5.0 (Linux; Android 14; Pixel 8) AppleWebKit/537.36 (KHTML, like Gecko) "
      "Chrome/132.0.0.0 Mobile Safari/537.36")
s = requests.Session()
s.trust_env = False
s.headers.update({"User-Agent": UA, "Content-Type": "application/json",
                  "Authorization": TOKEN, "Accept": "*/*"})
s.cookies.set("tlsysSessionId", CFG["tlsysSessionId"], domain=".zhixue.com")

BASEBODY = {"base": {"appId": "APP", "extend": {}, "packageName": "", "sysType": "", "sysVersion": ""}}


def post(path, params):
    body = dict(BASEBODY)
    body["params"] = params
    r = s.post(BASE + path, json=body, timeout=30)
    try:
        j = r.json()
    except Exception:
        return f"{r.status_code} NONJSON {r.text[:150]}"
    return j


for path, params in [
    ("/homework_middle_service/wrongTopicBookService/getSelectConditions", {}),
    ("/homework_middle_service/wrongTopicBookService/getWrongTopicList2", {"pageIndex": 1, "pageSize": 10}),
    ("/homework_middle_service/wrongTopicBookService/getWrongTopicList", {"pageIndex": 1, "pageSize": 10}),
]:
    j = post(path, params)
    print("=" * 20, path, params)
    if isinstance(j, str):
        print(j)
        continue
    print("code=", j.get("code") or j.get("errorCode"), "msg=", j.get("message") or j.get("errorInfo"))
    res = j.get("result")
    print("result type:", type(res).__name__)
    print(json.dumps(res, ensure_ascii=False)[:1500])
