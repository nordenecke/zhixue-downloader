"""全量学情报告导出核对：清点 out/full_export 与 out/list_all.json 是否一致，
统计各类报告的缺失情况（平台无数据 / 无解析 / 无逐题 / 无图），并给出抽查点。

用法: python probe/full_audit.py [root]   （默认 out/full_export）
"""
import collections
import glob
import io
import json
import os
import re
import sys

sys.stdout.reconfigure(encoding="utf-8")
ROOT = sys.argv[1] if len(sys.argv) > 1 else "out/full_export"
LIST = "out/list_all.json"
URL = re.compile(r'https?://[^"\s<>)\\]+')
MD_IMG = re.compile(r'!\[[^\]]*\]\(([^)]+)\)')
PLACEHOLDER = ("没有制作解析", "无法查看", "解析暂缺", "暂无解析")

listing = json.load(io.open(LIST, encoding="utf-8"))
expected = {x["examId"]: x for x in listing}
print(f"列表期望: {len(listing)} 条  {dict(collections.Counter(x['reportType'] for x in listing))}")
print(f"列表徽标: {dict(collections.Counter(x['kind'] for x in listing))}")

folder_re = re.compile(r"_([0-9a-f]{8})$")
exports = {}
md_count = 0
for p in sorted(glob.glob(os.path.join(ROOT, "**", "report.json"), recursive=True)):
    folder = os.path.dirname(p)
    try:
        d = json.load(io.open(p, encoding="utf-8"))
    except Exception as exc:  # noqa: BLE001
        print("!! JSON 解析失败", p, exc)
        continue
    src = "exam" if "exam" in d else ("homework" if "homework" in d else "?")
    eid = d.get("examId") if src == "exam" else (d.get("homework") or {}).get("homeworkId")
    exports[eid] = (folder, d, src, p)
    if os.path.exists(os.path.join(folder, "report.md")):
        md_count += 1

missing = [e for e in expected if e not in exports]
extra = [e for e in exports if e not in expected]
print(f"导出目录: report.json={len(exports)}  report.md={md_count}")
print(f"缺失: {len(missing)}  多余(不在列表): {len(extra)}")
for e in missing[:30]:
    print("  缺:", expected[e]["reportType"], expected[e]["kind"], expected[e]["date"], expected[e]["name"][:40], e[:8])
for e in extra[:30]:
    print("  多:", str(exports[e][1].get('examName') or (exports[e][1].get('homework') or {}).get('homeworkName'))[:40], str(e)[:8])

kind_stats = collections.defaultdict(lambda: collections.Counter())
# exam details
exam_empty = []
for eid, x in expected.items():
    if x["reportType"] != "exam":
        continue
    item = exports.get(eid)
    k = x["kind"]
    if not item:
        kind_stats[k]["missing"] += 1
        continue
    folder, d, _, _ = item
    q = kind_stats[k]
    q["total"] += 1
    if d.get("noReportData"):
        q["noReportData"] += 1
        exam_empty.append((x["date"], x["kind"], x["name"], eid[:8]))
    papers = d.get("papers") or []
    if not papers:
        q["noPapers"] += 1
    for pa in papers:
        q["papers"] += 1
        topics = pa.get("topics") or []
        q["topics"] += len(topics)
        if pa.get("noMainData"):
            q["paper_noMainData"] += 1
        if pa.get("analysisMissing"):
            q["paper_analysisMissing"] += 1
        for t in topics:
            ah = str(t.get("analysisHtml") or "") + str(t.get("answerHtml") or "")
            if not ah.strip() or any(ph in ah for ph in PLACEHOLDER):
                q["topic_placeholder"] += 1
            if not str(t.get("standardAnswer") or "").strip():
                q["topic_noStdAnswer"] += 1
        q["sheets"] += len(pa.get("sheets") or [])
        q["answers"] += len(pa.get("answerInfo") or {})

hw_stats = collections.defaultdict(collections.Counter)
for eid, x in expected.items():
    if x["reportType"] != "homework":
        continue
    item = exports.get(eid)
    k = x["kind"] + "/" + (x.get("subkind") or "")
    if not item:
        hw_stats[k]["missing"] += 1
        continue
    folder, d, _, _ = item
    q = hw_stats[k]
    q["total"] += 1
    info = d.get("info") or {}
    if info.get("myMasterRate") in (None, ""):
        q["no_rate"] += 1
    if not info.get("submitTime"):
        q["no_submitTime"] += 1
    topics = d.get("topics") or []
    q["topics"] += len(topics)
    q["no_topics"] += 1 if not topics else 0
    states = d.get("states") or {}
    if any(states.get(n) for n in ("正确", "半对", "错误")):
        q["with_states"] += 1
    if d.get("notes"):
        q["with_notes"] += 1
    if d.get("composition_tabs"):
        q["with_tabs"] += 1
        tabs = d["composition_tabs"]
        if tabs.get("engine") == "cn":
            q["cn_tabs"] += 1
    if d.get("composition"):
        q["with_composition"] += 1
    if not d.get("detail") and not d.get("composition"):
        q["no_detail"] += 1

print("\n== 考试报告 ==")
for k, q in sorted(kind_stats.items()):
    print(f"  {k}: {dict(q)}")
print("\n== 作业报告 ==")
for k, q in sorted(hw_stats.items()):
    print(f"  {k}: {dict(q)}")

print(f"\n无报告数据的考试({len(exam_empty)}):")
for row in exam_empty[:40]:
    print("  ", row)

# JSON 远程 URL 残留 / md 图片断链
remote_left = []
md_broken = []
img_total = 0
for eid, (folder, d, src, p) in exports.items():
    d2 = {k: v for k, v in d.items() if k != "markdown"}
    urls = sorted(set(URL.findall(json.dumps(d2, ensure_ascii=False))))
    if urls:
        remote_left.append((eid[:8], len(urls), urls[0][:100]))
    md_path = os.path.join(folder, "report.md")
    if os.path.exists(md_path):
        md = io.open(md_path, encoding="utf-8").read()
        for ref in MD_IMG.findall(md):
            if ref.startswith("http") or not os.path.exists(os.path.join(folder, ref)):
                md_broken.append((eid[:8], ref[:100]))
    for a in glob.glob(os.path.join(folder, "*.assets", "*")):
        img_total += 1
print(f"\nJSON 残留远程 URL: {len(remote_left)} 份")
for r in remote_left[:20]:
    print("  ", r)
print(f"md 图片断链: {len(md_broken)} 条  本地图片总数: {img_total}")
for r in md_broken[:20]:
    print("  ", r)

# 日志失败
failed = []
for log in sorted(glob.glob("out/w*.log")):
    for line in io.open(log, encoding="utf-8", errors="replace"):
        s = line.strip()
        if "失败" in s or "已停止" in s or "登录态已失效" in s:
            failed.append((os.path.basename(log), s[:160]))
print(f"\n工作日志中的失败/停止行: {len(failed)}")
for f in failed[:20]:
    print("  ", f)

out = {
    "expected": len(listing),
    "exported": len(exports),
    "missing": missing,
    "extra": extra,
    "exam_empty": exam_empty,
    "kind_stats": {k: dict(v) for k, v in kind_stats.items()},
    "hw_stats": {k: dict(v) for k, v in hw_stats.items()},
    "remote_left": remote_left,
    "md_broken": md_broken,
    "images": img_total,
    "failed": failed,
}
json.dump(out, io.open("out/full_audit.json", "w", encoding="utf-8"), ensure_ascii=False, indent=1)
print("\nwrote out/full_audit.json")
