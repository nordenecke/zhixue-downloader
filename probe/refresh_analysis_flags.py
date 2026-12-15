"""按最新解析缺失判定，刷新已导出考试报告 JSON 里的 analysisMissing / missingTopics 字段。

用法: python probe/refresh_analysis_flags.py [root]
"""
import glob
import io
import json
import os
import sys

sys.path.insert(0, ".")
sys.stdout.reconfigure(encoding="utf-8")

from zx.report import _has_analysis  # noqa: E402

root = sys.argv[1] if len(sys.argv) > 1 else "out/full_export"
files = sorted(glob.glob(os.path.join(root, "**", "report.json"), recursive=True))
changed = 0
for p in files:
    d = json.load(io.open(p, encoding="utf-8"))
    if "homework" in d or not isinstance(d.get("papers"), list):
        continue
    diff = False
    for paper in d["papers"]:
        topics = paper.get("topics") or []
        if topics:
            missing = sum(1 for t in topics if not _has_analysis(t))
            analysis_missing = missing > 0
        else:
            extra = paper.get("answerInfo") or {}
            missing = len(extra) if isinstance(extra, dict) else 0
            analysis_missing = True
        if paper.get("missingTopics") != missing or paper.get("analysisMissing") != analysis_missing:
            paper["missingTopics"] = missing
            paper["analysisMissing"] = analysis_missing
            diff = True
    if diff:
        changed += 1
        with io.open(p, "w", encoding="utf-8", newline="\n") as fh:
            json.dump(d, fh, ensure_ascii=False, indent=2)
print("refresh analysis flags:", len(files), "changed", changed)
