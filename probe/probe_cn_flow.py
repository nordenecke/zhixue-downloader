# -*- coding: utf-8 -*-
"""验证语文作文在现有 homework_report 链路里的入口数据：homework_detail / composition_topics。"""
import json
import sys
import urllib.parse
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.stdout.reconfigure(encoding="utf-8", errors="replace")
sys.path.insert(0, str(ROOT))
from zx.report import ReportClient  # noqa: E402

auth = json.loads((ROOT / "probe" / "cap" / "20261214-224815" / "auth.json").read_text(encoding="utf-8"))
tok = urllib.parse.parse_qs(urllib.parse.urlparse(auth["urls"][0]["url"]).query)["token"][0]
c = ReportClient(token=tok, app_token=tok)
hid = "b8089831-c537-4b42-a2e6-eb719630b21f"
print("homework_info keys:", list(c.homework_info(hid).keys()))
d = c.homework_detail(hid)
topics = d.get("userHomeworkTopicDetailList") or []
print("detail topics:", len(topics))
if topics:
    print(" topic keys:", list(topics[0].keys())[:20])
    dto = topics[0].get("topicDTO") or {}
    print(" topicDTO keys:", list(dto.keys())[:30])
    print(" topicDTO.topicId:", dto.get("topicId"), "| topicContent:", str(dto.get("topicContent"))[:80])
ct = c.composition_topics(hid)
print("composition_topics:", json.dumps(ct, ensure_ascii=False)[:600])
rt = c.cn_composition_report(hid, (topics[0].get("topicDTO") or {}).get("topicId") or "")
print("cn_composition_report keys:", list(rt.keys())[:12], "ppytSelfAnalysis?",
      bool((rt or {}).get("ppytSelfAnalysis")))
