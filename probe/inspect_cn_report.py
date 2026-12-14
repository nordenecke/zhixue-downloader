# -*- coding: utf-8 -*-
"""解剖 findStuReport（语文作文点评）的返回结构，看四个页签的数据是否都在一个响应里。"""
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.stdout.reconfigure(encoding="utf-8", errors="replace")
fp = ROOT / "out" / "cn_probe" / "findStuReport_b8089831-c537-4b42-a2e6-eb719630b21f.json"
d = json.loads(fp.read_text(encoding="utf-8"))
res = d["result"]
print("top keys:", list(res.keys()))


def size(v):
    return len(json.dumps(v, ensure_ascii=False))


def walk(v, depth=0, maxdepth=3, prefix=""):
    if depth > maxdepth:
        return
    if isinstance(v, dict):
        for k, val in v.items():
            t = type(val).__name__
            extra = ""
            if isinstance(val, (str, int, float, bool)) or val is None:
                s = str(val).replace("\n", " ")
                extra = f" = {s[:80]!r}"
            print("  " * depth + f"{k} ({t}, {size(val)}){extra}")
            if isinstance(val, (dict, list)) and depth < maxdepth:
                walk(val, depth + 1, maxdepth)
    elif isinstance(v, list):
        print("  " * depth + f"[list len={len(v)}]")
        if v:
            walk(v[0], depth + 1, maxdepth)


walk(res, 0, 2)
