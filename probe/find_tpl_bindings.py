# -*- coding: utf-8 -*-
"""找语文作文详情页里四个页签组件各自拿到哪些 props。"""
import glob
import io
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.stdout.reconfigure(encoding="utf-8", errors="replace")
for f in glob.glob(str(ROOT / "out" / "h5" / "*.js")):
    s = io.open(f, encoding="utf-8", errors="ignore").read()
    for key in ("PpytOverallComment", "PpytPolishPanelHigh", "PpytOriginCommentHigh", "PpytWritingComment"):
        idx = 0
        while True:
            i = s.find(key, idx)
            if i < 0:
                break
            seg = s[i:i + 400]
            if "props" not in seg or "-" not in seg:
                pass
            if ("(" in seg[:30] or "ref:" in seg) or ("class" in seg):
                print("==", Path(f).name, key, "::", seg[:400].replace("\n", " "))
            idx = i + 1
            break
