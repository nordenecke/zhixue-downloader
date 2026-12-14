# -*- coding: utf-8 -*-
"""看 CnPpytCampusDetail 页面模板：四个页签分别绑定哪些数据、何时发起请求。"""
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
t = (ROOT / "out" / "h5" / "chunk_54.js").read_text(encoding="utf-8", errors="ignore")
# 页签区块
i = t.find("ref:\"summaryRef\"")
print("--- summaryRef 区块 ---")
print(t[i - 800:i + 1800].replace("\n", " "))
print()
for kw in ("getCnCompositionAnalysis", "getAICompositionTopic", "findStuReport", "reportData"):
    print(kw, "count in chunk_54:", t.count(kw))
# 其他 chunk 里谁调用了 getCnCompositionAnalysis / findStuReport
for fp in sorted((ROOT / "out" / "h5").glob("chunk_*.js")):
    s = fp.read_text(encoding="utf-8", errors="ignore")
    for kw in ("getCnCompositionAnalysis", "findStuReport", "getAICompositionTopic"):
        if kw in s:
            print(fp.name, kw, s.count(kw))
