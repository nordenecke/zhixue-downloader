"""验证 www.zhixue.com 报告类接口（XToken 认证）：学年、考试列表、试卷、错题本、原卷。"""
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
S = requests.Session()
S.trust_env = False
S.headers.update({"User-Agent": UA, "Accept": "application/json, text/plain, */*",
                  "Accept-Language": "zh-CN,zh;q=0.9", "Referer": "https://www.zhixue.com/"})
S.cookies.set("tlsysSessionId", SESSION)
S.cookies.set("ui", UID)


def auth_headers():
    guid = str(uuid.uuid4())
    ts = str(int(time.time() * 1000))
    tok = hashlib.md5((guid + ts + "iflytek!@#123student").encode()).hexdigest()
    return {"authbizcode": "0001", "authguid": guid, "authtimestamp": ts, "authtoken": tok}


h = auth_headers()
r = S.get(f"{BASE}/container/app/token/getToken", headers=h, timeout=20)
print("getToken", r.status_code, r.text[:200])
xtoken = r.json().get("result")
print("xtoken:", (xtoken or "NONE")[:60])

HH = {**auth_headers(), "XToken": xtoken or ""}


def getj(path, params=None, label=""):
    r = S.get(BASE + path, params=params, headers=HH, timeout=30)
    try:
        j = r.json()
    except Exception:
        print(label or path, r.status_code, "NOT JSON", r.text[:200])
        return None
    code = j.get("errorCode", j.get("code"))
    print(f"{label or path}: {r.status_code} code={code} keys={list(j.keys())}")
    if code not in (0, 200, "000000", None):
        print("   info:", str(j.get("errorInfo") or j.get("info"))[:120])
    return j


j = getj("/zhixuebao/base/common/academicYear", label="academicYear")
years = (j or {}).get("result") or []
print("years:", [(y.get("name"), y.get("beginTime"), y.get("endTime")) for y in years])
y0 = years[0] if years else {}
params = {"pageIndex": 1, "pageSize": 10,
          "startSchoolYear": y0.get("beginTime", ""), "endSchoolYear": y0.get("endTime", "")}
j = getj("/zhixuebao/report/exam/getUserExamList", params, label="examList")
res = (j or {}).get("result") or {}
exams = res.get("examList") or []
print("exam keys:", list(exams[0].keys()) if exams else None)
print("hasNext:", res.get("hasNextPage"), "count:", len(exams))
for e in exams[:6]:
    print("  EXAM", e.get("examId"), e.get("examName"), e.get("examCreateDateTime"))
if exams:
    eid = exams[0]["examId"]
    j = getj("/zhixuebao/report/exam/getReportMain", {"examId": eid}, label="reportMain")
    rm = (j or {}).get("result") or {}
    print("reportMain keys:", list(rm.keys())[:20])
    subjects = rm.get("subjectList") or rm.get("subjects") or []
    print("subject count:", len(subjects))
    if subjects:
        print("subject[0]:", json.dumps({k: v for k, v in subjects[0].items() if k not in ("topicList",)}, ensure_ascii=False)[:600])
        paper_id = subjects[0].get("paperId") or subjects[0].get("topicSetId")
        print("paperId:", paper_id)
        if paper_id:
            j = getj("/zhixuebao/report/paper/getLostTopicAndAnalysis",
                     {"examId": eid, "paperId": paper_id}, label="errorbook")
            eb = (j or {}).get("result") or {}
            print("errorbook result keys:", list(eb.keys())[:10])
            tl = (eb.get("wrongTopicAnalysis") or {}).get("topicList") or []
            print("wrong topics:", len(tl))
            if tl:
                t = tl[0]
                print("topic keys:", list(t.keys()))
                print("topic[0] sample:", json.dumps(t, ensure_ascii=False)[:900])
            j = getj("/zhixuebao/report/checksheet/", {"examId": eid, "paperId": paper_id}, label="checksheet")
            print("checksheet result:", json.dumps((j or {}).get("result"), ensure_ascii=False)[:400])
