"""探测 checksheet 结构 + 有试题的考试（6 科）的错题本。"""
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
j = s.get(BASE + "/zhixuebao/report/checksheet/",
          params={"examId": EXAM, "paperId": PAPER}, timeout=60).json()
res = j["result"]
print("### checksheet result 键与类型")
for k, v in res.items():
    t = type(v).__name__
    sv = json.dumps(v, ensure_ascii=False) if not isinstance(v, str) else v
    print(f"  {k:24s} {t:6s} len={len(sv):6d}  {sv[:150]}")

print("\nsheetImgs 结构:", json.dumps(res.get("sheetImgs") or res.get("paperImgs"), ensure_ascii=False)[:600])

print("\n### 找一个 6 科考试，测语文错题本")
years = s.get(BASE + "/zhixuebao/base/common/academicYear", timeout=20).json()["result"]
exams = []
for y in years[:2]:
    p = 1
    while True:
        d = s.get(BASE + "/zhixuebao/report/exam/getUserExamList",
                  params={"pageIndex": p, "pageSize": 20, "startSchoolYear": y["beginTime"],
                          "endSchoolYear": y["endTime"]}, timeout=30).json().get("result") or {}
        exams += d.get("examList") or []
        if not d.get("hasNextPage") or p > 30:
            break
        p += 1
e = next(x for x in exams if "2027届高三年级期初学情检测" == x["examName"])
main = s.get(BASE + "/zhixuebao/report/exam/getReportMain", params={"examId": e["examId"]},
             timeout=30).json()["result"]
print("考试:", e["examName"], "showDownload=", main.get("showDownload"))
for p in main["paperList"]:
    if p["subjectCode"] != "01":
        continue
    print("语文 paperId=", p["paperId"])
    for name in ("getLostTopicAndAnalysis",):
        j2 = s.get(BASE + f"/zhixuebao/report/paper/{name}",
                   params={"examId": e["examId"], "paperId": p["paperId"]}, timeout=30).json()
        print(" ", name, "code=", j2.get("errorCode"), j2.get("errorInfo"))
        r2 = j2.get("result") or {}
        wta = r2.get("wrongTopicAnalysis") or {}
        tl = wta.get("topicList") or []
        print("  题目数:", len(tl), "wrongTopicAnalysis键:", list(wta.keys()))
        if tl:
            print("  题目字段:", list(tl[0].keys()))
            print("  sample:", json.dumps(tl[0], ensure_ascii=False)[:700])
            print("  HTML长度:", [(k, len(str(tl[0].get(k) or ''))) for k in
                                  ("contentHtml", "answerHtml", "analysisHtml")])
    j3 = s.get(BASE + "/zhixuebao/report/checksheet/",
               params={"examId": e["examId"], "paperId": p["paperId"]}, timeout=60).json()
    r3 = j3.get("result") or {}
    print("  checksheet code=", j3.get("errorCode"), "键数=", len(r3),
          "sheetImgs=", json.dumps(r3.get("sheetImgs"), ensure_ascii=False)[:300])
