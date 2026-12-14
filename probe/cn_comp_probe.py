# -*- coding: utf-8 -*-
"""验证：用 224815 抓包里的 app_token 查语文作文（AI 作文）的接口返回结构。"""
import json
import sys
import urllib.parse
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from zx.report import ReportClient  # noqa: E402

auth = json.loads((ROOT / "probe" / "cap" / "20261214-224815" / "auth.json").read_text(encoding="utf-8"))
tok = urllib.parse.parse_qs(urllib.parse.urlparse(auth["urls"][0]["url"]).query)["token"][0]
c = ReportClient(token=tok, app_token=tok)

hw = c.homework_list(years=1)
print("homework:", len(hw))
cn = [h for h in hw if "作文" in str(h.get("homeworkName", "")) or "语文" in str(h.get("subjectName", ""))]
print("语文/作文 candidates:", len(cn))
for h in cn[:25]:
    print(" ", h.get("homeworkId"), "|", h.get("subjectName"), "|", h.get("homeworkName"), "|", h.get("homeworkType"), "|", h.get("examType"))

# 找几个明确的语文作文作业（高三作文训练）
targets = [h for h in cn if "作文训练" in str(h.get("homeworkName", "")) or "作文" in str(h.get("homeworkName", ""))]
print("\n尝试 composition_topics + getPpytReport:")
for h in targets[:6]:
    hid = h.get("homeworkId")
    print("=" * 60)
    print("HW:", hid, h.get("homeworkName"))
    try:
        topics = c.composition_topics(hid)
    except Exception as exc:  # noqa: BLE001
        print("  topics error:", exc)
        continue
    print("  topics keys:", list((topics or {}).keys())[:10])
    tl = (topics or {}).get("topicDTO") or (topics or {}).get("topicDto") or []
    if isinstance(tl, dict):
        tl = [tl]
    for t in tl[:3]:
        tid = t.get("topicId") or t.get("id")
        print("   topic:", tid, "| keys", sorted(t.keys())[:14])
        if not tid:
            continue
        try:
            rep = c.composition_report(hid, tid)
        except Exception as exc:  # noqa: BLE001
            print("    report error:", exc)
            continue
        res = (rep or {}).get("result") if isinstance(rep, dict) else None
        if res is None and isinstance(rep, dict):
            res = rep
        keys = sorted((res or {}).keys())[:30] if isinstance(res, dict) else type(res).__name__
        print("    report keys:", keys)
        if isinstance(res, dict):
            was = res.get("writingAnalysisStu")
            print("    writingAnalysisStu:", "empty" if not was else f"len={len(json.dumps(was, ensure_ascii=False))}")
            out = ROOT / "out" / "cn_probe"
            out.mkdir(parents=True, exist_ok=True)
            (out / f"report_{hid}_{tid}.json").write_text(json.dumps(rep, ensure_ascii=False), encoding="utf-8")
            (out / f"topics_{hid}.json").write_text(json.dumps(topics, ensure_ascii=False), encoding="utf-8")
