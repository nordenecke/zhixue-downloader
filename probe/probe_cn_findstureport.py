# -*- coding: utf-8 -*-
"""试新发现的语文作文接口 findStuReport / getCompositionBaseInfo。"""
import json
import sys
import urllib.parse
from pathlib import Path

import requests

ROOT = Path(__file__).resolve().parent.parent
sys.stdout.reconfigure(encoding="utf-8", errors="replace")
sys.path.insert(0, str(ROOT))
from zx.report import ReportClient, GECE_BASE, GECE_AUTH, HW_BASE  # noqa: E402

auth = json.loads((ROOT / "probe" / "cap" / "20261214-224815" / "auth.json").read_text(encoding="utf-8"))
tok = urllib.parse.parse_qs(urllib.parse.urlparse(auth["urls"][0]["url"]).query)["token"][0]
c = ReportClient(token=tok, app_token=tok)
s = requests.Session()
s.trust_env = False
s.headers.update({"User-Agent": "Mozilla/5.0 (iPhone; CPU iPhone OS 16_0 like Mac OS X)"})

OUT = ROOT / "out" / "cn_probe"
OUT.mkdir(parents=True, exist_ok=True)
hws = {
    "b8089831-c537-4b42-a2e6-eb719630b21f": "727a6cbd-b49c-41ba-b0e0-40638082b0ea",  # 高三作文训练12.8
    "df4d68b6-58d8-41e8-a9f9-a59e2db9b0ea": "47bcf864-0726-4f88-adae-f123d1be30dc",  # 高三作文训练（11.24）
    "sp58769846f296f140e6a770fd4792c9e6ba": "5aa0afc9-c064-4db4-a9b7-1424ada91a6e",  # 20261008作业--AI润色作文(便捷卡)
}
for hid, tid in hws.items():
    print("=" * 30, hid, tid)
    for name, base, path, params in (
        ("findStuReport", HW_BASE, "/migrate/homework/findStuReport",
         dict(examId=hid, clazzId=c.clazz_id, topicId=tid, studentId=c.student_id, schoolId=c.school_id, token=tok)),
        ("findStuReport-http", "https://www.zhixue.com", "/api-parentReport/migrate/homework/findStuReport",
         dict(examId=hid, clazzId=c.clazz_id, topicId=tid, studentId=c.student_id, schoolId=c.school_id, token=tok)),
        ("getCompositionBaseInfo", GECE_BASE, "/api/platform/wow/getCompositionBaseInfo",
         dict(examId=hid, clazzId=c.clazz_id, topicId=tid, studentId=c.student_id, schoolId=c.school_id, token=c.gece_token())),
    ):
        try:
            r = s.get(base + path, params=params, headers=GECE_AUTH if base == GECE_BASE else None, timeout=30)
            txt = r.text
            print(f"  [{name}] {r.status_code} {len(txt)} :: {txt[:260]}")
            if r.status_code == 200 and len(txt) > 50:
                (OUT / f"{name}_{hid}.json").write_text(txt, encoding="utf-8")
        except Exception as exc:  # noqa: BLE001
            print(f"  [{name}] ERR {exc}")
