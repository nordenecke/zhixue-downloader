# -*- coding: utf-8 -*-
"""看 contextPolish 的 polishResults 全貌：哪些有 to、polishPara 是否出现过。"""
import json
import sys
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.stdout.reconfigure(encoding="utf-8", errors="replace")
d = json.loads((ROOT / "out" / "cn_probe" / "findStuReport_b8089831-c537-4b42-a2e6-eb719630b21f.json").read_text(encoding="utf-8"))["result"]
p = d["ppytSelfAnalysis"]
cop = p["contextPolish"]
print("paragraphs:", len(cop))
print("polishPara non-null:", sum(1 for x in cop if x.get("polishPara")))
ops = Counter()
for x in cop:
    for r in x.get("polishResults") or []:
        ops[r.get("operation")] += 1
print("ops:", ops)
for x in cop:
    for r in x.get("polishResults") or []:
        if r.get("to"):
            print("sample with to:", json.dumps(r, ensure_ascii=False))
            break
print("contextPolish keys sample:", [list(x.keys()) for x in cop[:2]])
print()
print("wordsCorrect ops:", Counter(w.get("type") for w in p["wordsCorrectResultList"]))
print("fragment labels:", Counter(c.get("labelCode") for f in p["fragmentCommentList"] for c in (f.get("commentDetailList") or [])))
print("polarity:", Counter(c.get("polarity") for f in p["fragmentCommentList"] for c in (f.get("commentDetailList") or [])))
print("has writingDirectionCommentList:", p.get("writingDirectionCommentList"))
print("writingDirectionCommentList type:", type(p.get("writingDirectionCommentList")))
