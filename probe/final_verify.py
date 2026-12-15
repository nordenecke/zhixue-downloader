"""全量学情报告导出核对脚本：对照 list 清单逐份检查缺失、图片引用、远程 URL 残留、结构要素。

用法: python probe/final_verify.py [root] [list_all.json]
  root 默认 out/full_export  （也可传 MB/JSON 拆分后的任意一份，例如 MD）
"""
import collections
import glob
import io
import json
import os
import re
import sys

sys.path.insert(0, ".")
sys.stdout.reconfigure(encoding="utf-8")

from zx import formats as fmt  # noqa: E402
from zx import report_types as rt  # noqa: E402

root = sys.argv[1] if len(sys.argv) > 1 else "out/full_export"
list_path = sys.argv[2] if len(sys.argv) > 2 else "out/list_all.json"

rows = json.load(io.open(list_path, encoding="utf-8"))
ids = {}
for r in rows:
    ids[r["examId"]] = r

dirs_by_suffix = {}
problems = []
warns = collections.Counter()
stats = collections.Counter()
subjects = collections.Counter()
hw_kinds = collections.Counter()
exam_papers = collections.Counter()
example_warn = {}

IMG_RE = re.compile(r"!\[[^\]]*\]\(([^)]+)\)")
HTML_IMG_RE = re.compile(r"<img[^>]+src=\"([^\"]+)\"")


def warn(key, sample=None):
    warns[key] += 1
    if key not in example_warn and sample:
        example_warn[key] = sample


all_json = sorted(glob.glob(os.path.join(root, "**", "report.json"), recursive=True))
for jp in all_json:
    folder = os.path.dirname(jp)
    name = os.path.basename(folder)
    suf = name.rsplit("_", 1)[-1] if "_" in name else ""
    if len(suf) == 8 and re.fullmatch(r"[0-9a-f]{8}", suf):
        dirs_by_suffix.setdefault(suf, []).append(jp)
    else:
        warn("dir_without_id_suffix", jp)

found_ids = set()
for jp in all_json:
    folder = os.path.dirname(jp)
    name = os.path.basename(folder)
    suf = name.rsplit("_", 1)[-1]
    match = [rid for rid in ids if rid.startswith(suf)] if len(suf) == 8 else []
    if len(match) == 1:
        found_ids.add(match[0])
    elif len(match) == 0:
        warn("id_not_in_list", name)
    else:
        warn("ambiguous_id", name)

missing = [rid for rid in ids if rid not in found_ids]
if missing:
    problems.append(f"list 有但未导出 {len(missing)} 份: {missing[:5]}")

for jp in all_json:
    folder = os.path.dirname(jp)
    try:
        d = json.load(io.open(jp, encoding="utf-8"))
    except Exception as exc:  # noqa: BLE001
        problems.append(f"JSON 解析失败 {jp}: {exc}")
        continue
    md_path = os.path.join(folder, "report.md")
    if not os.path.isfile(md_path) or os.path.getsize(md_path) == 0:
        problems.append(f"缺少/空 report.md: {folder}")
    md = io.open(md_path, encoding="utf-8").read() if os.path.isfile(md_path) else ""
    if d.get("markdown") and d["markdown"].strip() != md.strip():
        warn("json_markdown_differs_from_md", folder)
    # 远程 URL 残留（已记录在 imageFailures 的平台不可用图片不算缺失）
    failures = {x.get("url") for x in (d.get("imageFailures") or []) if isinstance(x, dict)}
    if failures:
        stats["imageFailures_reports"] += 1
        stats["imageFailures_urls"] += len(failures)
    rem = [u for u in fmt.collect_payload_image_urls(d) if u not in failures]
    if rem:
        problems.append(f"JSON 残留远程图片 URL {len(rem)} 条: {folder} :: {rem[0][:120]}")
    # md 图片引用存在性
    refs = set(IMG_RE.findall(md)) | set(HTML_IMG_RE.findall(md))
    for ref in refs:
        if ref.startswith("http"):
            problems.append(f"md 残留远程图片 {ref[:120]} @ {folder}")
            continue
        fp = os.path.normpath(os.path.join(folder, ref))
        if not os.path.isfile(fp) or os.path.getsize(fp) == 0:
            problems.append(f"md 图片缺失 {ref} @ {folder}")
    if "homework" in d:
        stats["homework"] += 1
        hw = d.get("homework") or {}
        detail = d.get("detail") or {}
        info = d.get("info") or {}
        hw_kinds[d.get("kind_label") or hw.get("hwQueryType")] += 1
        subj = detail.get("subjectName") or hw.get("subjectName") or rt.subject_name(hw.get("subjectCode"))
        subjects[subj] += 1
        rel0 = os.path.relpath(folder, root).split(os.sep)[0]
        if rel0 != subj:
            problems.append(f"作业报告学科目录不符: 目录={rel0} 应为={subj} :: {os.path.basename(folder)[:60]}")
        qtype = hw.get("hwQueryType")
        if qtype in ("writing_card", "ai_hw_composition"):
            tabs = d.get("composition_tabs")
            if not tabs:
                warn(f"作业_{qtype}_无composition_tabs", os.path.basename(folder)[:70])
            elif qtype == "ai_hw_composition":
                # 语文作文四页签：总评 overall / 全文润色 full_polish / 原文点评 original / 写作点评 writing
                for k in ("overall", "full_polish", "original", "writing"):
                    if not tabs.get(k):
                        warn(f"composition_tabs_{k}_空", os.path.basename(folder)[:70])
            else:
                # 英语写作页签：个性点评 personality / 作文原文 original / 逐句批改 / 单句润色 / 全文润色
                for k in ("score", "student", "personality", "original"):
                    if not tabs.get(k):
                        warn(f"composition_tabs_{k}_空", os.path.basename(folder)[:70])
        else:
            topics = d.get("topics") or []
            if not topics:
                warn(f"作业_{qtype}_无逐题明细", os.path.basename(folder)[:70] + f" notes={str(d.get('notes'))[:80]}")
            if not info.get("myMasterRate") and not info.get("correctStatus"):
                warn(f"作业_{qtype}_无得分率/状态", os.path.basename(folder)[:70])
        if d.get("notes"):
            warn(f"作业notes:{str(d['notes'])[:60]}", os.path.basename(folder)[:60])
    else:
        stats["exam"] += 1
        if d.get("noReportData"):
            warn("考试_无报告数据(noReportData)", os.path.basename(folder)[:70])
            continue
        papers = d.get("papers") or []
        if not papers:
            problems.append(f"考试报告无 papers: {folder}")
            continue
        for p in papers:
            if p.get("noMainData"):
                warn("试卷_noMainData", os.path.basename(folder)[:60] + "/" + str(p.get("subjectName")))
                continue
            tps = p.get("topics") or []
            if not tps:
                warn("试卷_无逐题(topics空)", os.path.basename(folder)[:60] + "/" + str(p.get("subjectName")))
            exam_papers["total"] += 1
            if p.get("analysisMissing"):
                exam_papers["analysisMissing"] += 1
                warn("试卷_解析缺失", os.path.basename(folder)[:60] + "/" + str(p.get("subjectName")) + f" missing={p.get('missingTopics')}")
            if not p.get("sheets"):
                warn("试卷_无原卷sheets", os.path.basename(folder)[:60] + "/" + str(p.get("subjectName")))
            exam_papers["topics"] += len(tps)

print("==== 核对结果 ====")
print("list:", len(rows), "| report.json:", len(all_json), "| 导出命中 id:", len(found_ids), "| 缺失:", len(missing))
print("exam:", stats["exam"], "homework:", stats["homework"])
print("homework kinds:", dict(hw_kinds))
print("homework subject:", dict(subjects))
print("exam papers:", dict(exam_papers))
print("imageFailures:", stats["imageFailures_reports"], "份 /", stats["imageFailures_urls"], "张平台侧不可用图片")
print("warnings:", sum(warns.values()))
for k, v in warns.most_common():
    print(f"  {v:4d}  {k}   e.g. {example_warn.get(k,'')}")
print("problems:", len(problems))
for x in problems[:60]:
    print("  !", x[:400])
