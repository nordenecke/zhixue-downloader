"""继续探测 www 报告接口：认证方式与参数（学年/最近考试/考试列表）。"""
import hashlib
import json
import time
import uuid

import requests

requests.packages.urllib3.disable_warnings()
CFG = json.load(open(r"D:\workspace\zhixue-downloader\zhixue_config.json", encoding="utf-8"))
UID, SESSION, TOKEN = CFG["uid"].strip(), CFG["tlsysSessionId"], CFG["token"]
BASE = "https://www.zhixue.com"
UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) "
      "Chrome/132.0.0.0 Safari/537.36")


def mk_session():
    s = requests.Session()
    s.trust_env = False
    s.headers.update({"User-Agent": UA, "Accept": "application/json, text/plain, */*",
                      "Accept-Language": "zh-CN,zh;q=0.9",
                      "Referer": BASE + "/htm-vessel/"})
    s.cookies.set("tlsysSessionId", SESSION, domain=".zhixue.com")
    s.cookies.set("ui", UID, domain=".zhixue.com")
    return s


def auth_base():
    g = str(uuid.uuid4())
    ts = str(int(time.time() * 1000))
    return {"authbizcode": "0001", "authguid": g, "authtimestamp": ts,
            "authtoken": hashlib.md5((g + ts + "iflytek!@#123student").encode()).hexdigest()}


MODES = {
    "noauth": lambda s: {},
    "jwt_as_xtoken": lambda s: {**auth_base(), "XToken": TOKEN},
    "jwt_as_suctoken": lambda s: {**auth_base(), "sucUserToken": TOKEN, "Authorization": TOKEN},
    "both": lambda s: {**auth_base(), "XToken": TOKEN, "sucUserToken": TOKEN, "Authorization": TOKEN},
}


def call(mode, path, params=None):
    s = mk_session()
    h = MODES[mode](s)
    try:
        r = s.get(BASE + path, params=params, headers=h, timeout=20)
    except Exception as e:
        return f"ERR {e}"
    try:
        j = r.json()
    except Exception:
        return f"{r.status_code} NONJSON {r.text[:120]}"
    code = j.get("errorCode", j.get("status"))
    info = j.get("errorInfo") or j.get("message") or ""
    res = j.get("result")
    brief = json.dumps(res, ensure_ascii=False)[:260] if res not in (None, "", []) else repr(res)
    return f"{r.status_code} code={code} info={str(info)[:60]} result={brief}"


print("### academicYear")
for m in MODES:
    print(f"{m:16s}", call(m, "/zhixuebao/base/common/academicYear"))

print("\n### getRecentExam")
for m in MODES:
    print(f"{m:16s}", call(m, "/zhixuebao/report/exam/getRecentExam"))

print("\n### getUserExamList 年份格式试探")
variants = [
    {"pageIndex": 1, "pageSize": 5, "startSchoolYear": "2025", "endSchoolYear": "2026"},
    {"pageIndex": 1, "pageSize": 5, "startSchoolYear": "2025-09-01", "endSchoolYear": "2026-08-31"},
    {"pageIndex": 1, "pageSize": 5, "startSchoolYear": "2025-09-01 00:00:00",
     "endSchoolYear": "2026-08-31 23:59:59"},
    {"pageIndex": 1, "pageSize": 5, "startSchoolYear": 1756656000000, "endSchoolYear": 1788191999000},
    {"pageIndex": 1, "pageSize": 5, "startSchoolYear": "2024", "endSchoolYear": "2025"},
]
for p in variants:
    print(json.dumps(p, ensure_ascii=False)[:80])
    for m in ["jwt_as_xtoken", "jwt_as_suctoken"]:
        print("   ", m, call(m, "/zhixuebao/report/exam/getUserExamList", p))
