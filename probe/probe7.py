"""探测：错题本题目结构、原卷 checksheet 下载、其他考试科目覆盖。"""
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
s = requests.Session()
s.trust_env = False
s.headers.update({"User-Agent": UA, "Accept": "application/json, text/plain, */*",
                  "Accept-Language": "zh-CN,zh;q=0.9", "Referer": BASE + "/htm-vessel/"})
s.cookies.set("tlsysSessionId", CFG["tlsysSessionId"], domain=".zhixue.com")
s.cookies.set("ui", UID, domain=".zhixue.com")
g, ts = str(uuid.uuid4()), str(int(time.time() * 1000))
s.headers.update({"authbizcode": "0001", "authguid": g, "authtimestamp": ts,
                  "authtoken": hashlib.md5((g + ts + "iflytek!@#123student").encode()).hexdigest(),
                  "XToken": TOKEN})

EXAM = "88bd480f-82ba-4c90-ab6a-f17c74dc14cc"
PAPER = "5e83deae-0d39-44ec-bdec-419ae21e3d7c"

print("### getLostTopicAndAnalysis 错题本")
j = s.get(BASE + "/zhixuebao/report/paper/getLostTopicAndAnalysis",
          params={"examId": EXAM, "paperId": PAPER}, timeout=30).json()
print("code=", j.get("errorCode"), "info=", j.get("errorInfo"))
res = j.get("result") or {}
print("顶层键:", list(res.keys()))
wta = res.get("wrongTopicAnalysis") or {}
print("wrongTopicAnalysis 键:", list(wta.keys()))
topic_list = wta.get("topicList") or []
print("题目数:", len(topic_list))
for k in ("totalCount", "correctRate", "score", "fullScore"):
    if k in wta:
        print(" ", k, "=", wta[k])
if topic_list:
    t = topic_list[0]
    print("\n题目字段:", list(t.keys()))
    for k, v in t.items():
        sv = str(v)
        print(f"  {k}: {sv[:180]}")
    print("\nHTML 长度统计:", [(len(str(t.get(k) or ''))) for k in
                              ("contentHtml", "answerHtml", "analysisHtml", "standardAnswer")])

print("\n### checksheet 原卷")
r = s.get(BASE + "/zhixuebao/report/checksheet/", params={"examId": EXAM, "paperId": PAPER},
          timeout=60)
print("status", r.status_code, "content-type", r.headers.get("Content-Type"),
      "len", len(r.content), "url", r.url)
print("head bytes:", r.content[:200])

print("\n### 多场考试科目覆盖")
years = s.get(BASE + "/zhixuebao/base/common/academicYear", timeout=20).json()["result"]
exams = []
for y in years[:3]:
    p = 1
    while True:
        d = s.get(BASE + "/zhixuebao/report/exam/getUserExamList",
                  params={"pageIndex": p, "pageSize": 20, "startSchoolYear": y["beginTime"],
                          "endSchoolYear": y["endTime"]}, timeout=30).json().get("result") or {}
        exams += d.get("examList") or []
        if not d.get("hasNextPage") or p > 30:
            break
        p += 1
# 更多年份
y = years[1]
print("2025-2026 考试:", sum(1 for e in exams if True))
subject_counter = {}
paper_total = 0
for e in exams[:12]:
    j = s.get(BASE + "/zhixuebao/report/exam/getReportMain", params={"examId": e["examId"]},
              timeout=30).json()
    pl = (j.get("result") or {}).get("paperList") or []
    paper_total += len(pl)
    names = [f"{p.get('subjectName')}/{p.get('paperName')}" for p in pl]
    print(f"  {e['examName'][:28]:30s} 科目{len(pl)}: {names}")
    for p in pl:
        subject_counter[p.get("subjectCode")] = subject_counter.get(p.get("subjectCode"), 0) + 1
print("试卷总数(前12场):", paper_total, "学科分布:", subject_counter)
