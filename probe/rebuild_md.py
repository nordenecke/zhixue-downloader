"""按最新渲染逻辑，用已落盘的 report.json 重建 report.md（并回写 json 的 markdown 字段）。

- 只重写 Markdown（不重新下载图片、不重新请求接口）；图片已经是本地相对路径。
- 用于修复渲染规则后批量刷新全量导出（如：成绩概览列序、解析占位符判定、学科表修正等）。

用法: python probe/rebuild_md.py [root]   （默认 out/full_export）
"""
import glob
import io
import json
import os
import sys

sys.path.insert(0, ".")
sys.stdout.reconfigure(encoding="utf-8")

from zx.homework_report import render_homework_markdown  # noqa: E402
from zx.report import render_markdown  # noqa: E402

root = sys.argv[1] if len(sys.argv) > 1 else "out/full_export"
total = 0
changed = 0
errors = []
for p in sorted(glob.glob(os.path.join(root, "**", "report.json"), recursive=True)):
    folder = os.path.dirname(p)
    try:
        d = json.load(io.open(p, encoding="utf-8"))
        old = d.get("markdown") or ""
        if "homework" in d:
            md, _ = render_homework_markdown(d)
        else:
            md, _ = render_markdown(d)
    except Exception as exc:  # noqa: BLE001
        errors.append((p, str(exc)[:120]))
        continue
    io.open(os.path.join(folder, "report.md"), "w", encoding="utf-8", newline="\n").write(md)
    if md != old:
        changed += 1
        d["markdown"] = md
        json.dump(d, io.open(p, "w", encoding="utf-8", newline="\n"), ensure_ascii=False, indent=2)
    total += 1

print(f"rebuilt {total} reports, changed {changed}, errors {len(errors)}")
for e in errors[:10]:
    print("  ERR", e)
