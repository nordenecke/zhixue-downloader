"""探测：考试列表（全学年）、科目/试卷、错题本、原卷 checksheet。"""
import hashlib
import json
import time
import uuid

import requests

requests.packages.urllib3.disable_warnings()
CFG = json.load(open(r"D:\workspace\zhixue-downloader\zhixue_config.json", encoding="utf-8"))
UID, TOKEN = CFG["uid"].strip(), CFG["token"]
BASE = "https://www.zhixue.com"
UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) "
      "Chrome/132.0.0.0 Safari/537.36")


def session():
    s = requests.Session()
    s.trust_env = False
    s.headers.update({"User-Agent": UA, "Accept": "application/json, text/plain, */*",
                      "Accept-Language": "zh-CN,zh;q=0.9", "Referer": BASE + "/htm-vessel/"})
    s.cookies.set("tlsysSessionId", CFG["tlsysSessionId"], domain=".zhixue.com")
    s.cookies.set("ui", UID, domain=".zhixue.com")
    return s


def auth():
    s = session()
    g, ts = str(uuid.uuid4()), str(int(time.time() * 1000))
    s.headers.update({"authbizcode": "0001", "authguid": g, "authtimestamp": ts,
                      "authtoken": hashlib.md5((g + ts + "iflytek!@#123student").encode()).hexdigest(),
                      "XToken": TOKEN})
    return s


s = auth()

years = s.get(BASE + "/zhixuebao/base/common/academicYear", timeout=20).json()["result"]
print("学年:", [(y["code"], y["beginTime"], y["endTime"]) for y in years])

all_exams = []
for y in years:
    page = 1
    while True:
        j = s.get(BASE + "/zhixuebao/report/exam/getUserExamList",
                  params={"pageIndex": page, "pageSize": 20,
                          "startSchoolYear": y["beginTime"], "endSchoolYear": y["endTime"]},
                  timeout=30).json()
        res = j.get("result") or {}
        lst = res.get("examList") or []
        all_exams.extend(lst)
        print(f"  {y['code']} p{page}: {len(lst)} 条  hasNext={res.get('hasNextPage')}")
        if not res.get("hasNextPage") or page > 30:
            break
        page += 1

print(f"\n共 {len(all_exams)} 场考试")
if all_exams:
    print("第一条完整字段:", json.dumps(all_exams[0], ensure_ascii=False)[:1200])
    print("\n考试名样例:", [e.get("examName") for e in all_exams[:12]])
    print("examType 分布:", sorted({e.get("examType") for e in all_exams}))
    print("有报告 hasExamReport:", sum(1 for e in all_exams if e.get("hasExamReport")),
          "/", len(all_exams))

# 选一个有报告的考试
target = next((e for e in all_exams if e.get("hasExamReport")), all_exams[0])
print("\n### getReportMain", target["examId"], target.get("examName"))
j = s.get(BASE + "/zhixuebao/report/exam/getReportMain",
          params={"examId": target["examId"]}, timeout=30).json()
print("code=", j.get("errorCode"), "info=", j.get("errorInfo"))
res = j.get("result") or {}
print("顶层键:", list(res.keys()))
subs = res.get("paperList") or res.get("subjectList") or []
print("科目条数:", len(subs))
for sub in subs[:10]:
    print("  ", json.dumps(sub, ensure_ascii=False)[:300])
