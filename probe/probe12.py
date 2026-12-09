"""探测 www 容器路由/菜单接口：/container/router/index 与 getCurrentUser。"""
import hashlib
import json
import time
import uuid

import requests

requests.packages.urllib3.disable_warnings()
CFG = json.load(open(r"D:\workspace\zhixue-downloader\zhixue_config.json", encoding="utf-8"))
TOKEN, SID, UID = CFG["token"], CFG["tlsysSessionId"], CFG["uid"].strip()
BASE = "https://www.zhixue.com"
UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) "
      "Chrome/132.0.0.0 Safari/537.36")


def sess(xtoken=True):
    s = requests.Session()
    s.trust_env = False
    s.headers.update({"User-Agent": UA, "Accept": "application/json, text/plain, */*",
                      "Referer": BASE + "/htm-vessel/", "appName": "com.iflytek.zxzy.web.zx.stu"})
    s.cookies.set("tlsysSessionId", SID, domain=".zhixue.com")
    s.cookies.set("ui", UID, domain=".zhixue.com")
    g, ts = str(uuid.uuid4()), str(int(time.time() * 1000))
    s.headers.update({"authbizcode": "0001", "authguid": g, "authtimestamp": ts,
                      "authtoken": hashlib.md5((g + ts + "iflytek!@#123student").encode()).hexdigest()})
    if xtoken:
        s.headers["XToken"] = TOKEN
    return s


def hit(s, path, params=None, method="GET"):
    r = s.request(method, BASE + path, params=params, timeout=30)
    ct = r.headers.get("Content-Type", "")
    body = r.text[:400]
    try:
        j = r.json()
        return r.status_code, j.get("errorCode", j.get("code")), j.get("errorInfo") or j.get("message"), j
    except Exception:
        return r.status_code, None, ct, body


for xt in (True, False):
    s = sess(xt)
    for path, params in [("/container/router/index", None),
                         ("/container/router/index", {"role": "student"}),
                         ("/container/getCurrentUser", None)]:
        st, code, info, body = hit(s, path, params)
        print(f"xtoken={xt} {path} {params} -> {st} code={code} info={str(info)[:40]}")
        if isinstance(body, dict):
            print("   keys:", list(body.keys()), "result keys:",
                  list((body.get("result") or {}).keys()) if isinstance(body.get("result"), dict) else type(body.get("result")).__name__)
            print("   ", json.dumps(body.get("result"), ensure_ascii=False)[:800])
        else:
            print("   ", str(body)[:200])
    print()
