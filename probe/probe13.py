"""批量探测：各考试各科错题本可用性 + showAnalysis 标记。"""
import hashlib
import json
import time
import uuid
from collections import Counter

import requests

requests.packages.urllib3.disable_warnings()
CFG = json.load(open(r"D:\workspace\zhixue-downloader\zhixue_config.json", encoding="utf-8"))
TOKEN, SID, UID = CFG["token"], CFG["tlsysSessionId"], CFG["uid"].strip()
BASE = "https://www.zhixue.com"
UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) "
      "Chrome/132.0.0.0 Safari/537.36")
s = requests.Session()
s.trust_env = False
s.headers.update({"User-Agent": UA, "Accept": "application/json, text/plain, */*",
                  "Referer": BASE + "/htm-vessel/"})
s.cookies.set("tlsysSessionId", SID, domain=".zhixue.com")
s.cookies.set("ui", UID, domain=".zhixue.com")
g, ts = str(uuid.uuid4()), str(int(time.time() * 1000))
s.headers.update({"authbizcode": "0001", "authguid": g, "authtimestamp": ts,
                  "authtoken": hashlib.md5((g + ts + "iflytek!@#123student").encode()).hexdigest(),
                  "XToken": TOKEN})


def jget(path, params):
    r = s.get(BASE + path, params=params, timeout=30)
    try:
        return r.json()
    except Exception:
        return {"_http": r.status_code, "_t": r.text[:100]}


years = jget("/zhixuebao/base/common/academicYear", {})["result"]
exams = []
for y in years[:2]:
    p = 1
    while True:
        d = jget("/zhixuebao/report/exam/getUserExamList",
                 {"pageIndex": p, "pageSize": 20, "startSchoolYear": y["beginTime"],
                  "endSchoolYear": y["endTime"]}).get("result") or {}
        exams += d.get("examList") or []
        if not d.get("hasNextPage") or p > 30:
            break
        p += 1
print("考试数:", len(exams), "时间范围:", time.strftime("%Y-%m-%d", time.localtime(exams[0]["examCreateDateTime"] / 1000)),
      "->", time.strftime("%Y-%m-%d", time.localtime(exams[-1]["examCreateDateTime"] / 1000)))

codes = Counter()
ok = []
for e in exams:
    main = jget("/zhixuebao/report/exam/getReportMain", {"examId": e["examId"]}).get("result") or {}
    show_analysis = main.get("showAnalysis")
    for p in main.get("paperList") or []:
        j = jget("/zhixuebao/report/paper/getLostTopicAndAnalysis",
                 {"examId": e["examId"], "paperId": p["paperId"]})
        c = j.get("errorCode")
        codes[c] += 1
        if c == 0:
            tl = ((j.get("result") or {}).get("wrongTopicAnalysis") or {}).get("topicList") or []
            ok.append((e["examName"], p["subjectName"], len(tl)))
        else:
            print(f"  [{c}] {e['examName'][:24]} / {p['subjectName']} showAnalysis={show_analysis}")
print("\n结果码分布:", codes)
print("有错题本:", ok[:10], "共", len(ok))
