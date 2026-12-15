"""把已导出的作业报告目录迁到修正后的学科目录下（仅移动目录，不改内容）。

背景：subjectCode 编码表修正前导出的作业报告被放到错误学科目录（05 物理被放进化学、
06 化学被放进生物）。本脚本读取每份 report.json 的 detail.subjectName / homework.subjectCode，
用最新映射算出应有的学科目录，若与当前顶层目录不同则整目录移动。

用法: python probe/fix_homework_paths.py [root]   （默认 out/full_export）
"""
import glob
import io
import json
import os
import shutil
import sys

sys.path.insert(0, ".")
sys.stdout.reconfigure(encoding="utf-8")

from zx import report_types as rt  # noqa: E402

root = sys.argv[1] if len(sys.argv) > 1 else "out/full_export"
moved = 0
errs = []
for p in sorted(glob.glob(os.path.join(root, "**", "report.json"), recursive=True)):
    try:
        d = json.load(io.open(p, encoding="utf-8"))
    except Exception as exc:  # noqa: BLE001
        errs.append((p, str(exc)[:80]))
        continue
    if "homework" not in d:
        continue
    folder = os.path.dirname(p)
    rel = os.path.relpath(folder, root).split(os.sep)
    hw = d.get("homework") or {}
    detail = d.get("detail") or {}
    subj = detail.get("subjectName") or hw.get("subjectName") or rt.subject_name(hw.get("subjectCode"))
    if not subj or rel[0] == subj:
        continue
    new_rel = [subj] + rel[1:]
    new_folder = os.path.join(root, *new_rel)
    if os.path.exists(new_folder):
        errs.append((new_folder, "target exists"))
        continue
    os.makedirs(os.path.dirname(new_folder), exist_ok=True)
    shutil.move(folder, new_folder)
    moved += 1
    print(f"move {rel[0]} -> {subj} | {rel[-1][:50]}")
print(f"moved {moved}, errors {len(errs)}")
for e in errs[:10]:
    print("  ERR", e)
