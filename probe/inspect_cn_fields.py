# -*- coding: utf-8 -*-
"""细看语文作文 findStuReport 的各个子结构，为 build_cn_composition_tabs 定字段。"""
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.stdout.reconfigure(encoding="utf-8", errors="replace")
fp = ROOT / "out" / "cn_probe" / "findStuReport_b8089831-c537-4b42-a2e6-eb719630b21f.json"
d = json.loads(fp.read_text(encoding="utf-8"))["result"]
p = d["ppytSelfAnalysis"]


def show(name, v, limit=900):
    s = json.dumps(v, ensure_ascii=False)
    print(f"### {name} ({len(s)} chars)")
    print(s[:limit])
    print()


show("fullTextSuggestions[0]", p["fullTextSuggestions"][0])
show("fullTextSuggestions[1]", p["fullTextSuggestions"][1])
show("contextPolish[1]", p["contextPolish"][1], 1200)
show("contextPolish[2]", p["contextPolish"][2], 1200)
show("wordsCorrectResultList[0]", p["wordsCorrectResultList"][0])
show("fragmentCommentList[0]", p["fragmentCommentList"][0], 1400)
show("article.paragraphs[1]", p["article"]["paragraphs"][1], 900)
show("student.imageAnswer", d["student"].get("imageAnswer"))
show("student keys", {k: (str(v)[:100] if not isinstance(v, (dict, list)) else type(v).__name__) for k, v in d["student"].items()})
