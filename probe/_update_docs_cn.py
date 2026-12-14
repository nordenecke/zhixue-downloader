# -*- coding: utf-8 -*-
"""把语文作文点评接入的说明补进 README 与 学情报告-类型对照。"""
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

p = ROOT / "README.md"
t = p.read_text(encoding="utf-8")
old = (
    "> 英语写作/作文报告：`getPpytReport` 一次返回全部点评内容，`report.md` 按手机四个页签展开\n"
    "> （一、个性点评（内容/词汇语法/篇章结构/卷面+等级）→ 二、作文原文（OCR/原卷图/好词/好句）→ 三、逐句批改\n"
    "> → 四、单句润色（写作阶段/结构润色/语言润色）→ 全文润色）；`report.json` 顶层带 `composition_tabs` 结构化字段\n"
    "> （personality / original / sentence_correction / sentence_polish / full_polish，外加 score/student）。"
)
new = (
    old
    + "\n> 语文作文（`ai_hw_composition`）走 ali-bg `findStuReport`，`report.md` 按手机页签展开：\n"
    "> 一、总评（+ 写作建议）→ 二、全文润色（全文建议 5 项 + 逐段原文/润色对照）→ 三、原文点评（原卷图 + OCR 原文\n"
    "> + 片段点评：标题/开头/未满足要求/佳句/结尾 + 字词纠错）→ 四、写作点评（基础等级/发展等级）；\n"
    "> `report.json` 顶层 `composition_tabs` 的 `engine` 为 `cn`，字段为 overall / full_polish / original / writing / requirement；\n"
    "> 原始响应另存 `cn_composition_analysis`。"
)
if old in t and "ali-bg `findStuReport`" not in t:
    p.write_text(t.replace(old, new, 1), encoding="utf-8")
    print("README updated")
else:
    print("README skip")

d = ROOT / "docs" / "学情报告-类型对照.md"
s = d.read_text(encoding="utf-8")
if "## 10. 语文作文点评已接入导出" not in s:
    s = s.rstrip() + """

## 10. 语文作文点评已接入导出（2026-12-14 实测）

- `zx/report.py` 新增 `cn_composition_report(homework_id, topic_id)` → `GET ali-bg .../migrate/homework/findStuReport`（App token）。
- `zx/homework_report.py`：
  - `build_homework_report()` 作文分支：先按英语走 `getPpytReport`（`writingAnalysisStu` 非空即用 `build_composition_tabs`）；
    为空时（语文作文）再调 `findStuReport`，把 `ppytSelfAnalysis` 非空的响应存到 `report["cn_composition_analysis"]`，
    并生成 `report["composition_tabs"] = build_cn_composition_tabs(...)`。
  - `build_cn_composition_tabs()` 输出（engine="cn"）：`score`{score,standardScore,scoreRate,level,scoreGrade}、`student`{name,id}、
    `overall`{text=totalComment, suggestion=totalSuggestion}、
    `full_polish`{suggestions[5]{name,summary,comment,suggestion,instances}, paragraphs[7]{original,polished,changes[operation,from,to]}}、
    `original`{ocr, images, paragraphs[{index,content,sentences}], fragments[{paragraph,content,comments[{label,polarity,brief,comment,suggestion}]}], word_corrections[{paragraph,type,from,to}]}、
    `writing`{basic[5], development[4]}、`requirement`{items}。
  - `_render_cn_composition_analysis()` 生成「## 作文点评」四页签 Markdown：一、总评（+ 写作建议）→ 二、全文润色（全文建议 + 逐段对照）→
    三、原文点评（作文原卷图、OCR 原文编号列表、片段点评、字词纠错）→ 四、写作点评（基础等级 / 发展等级）。
- 真实数据验证（`export-reports --type homework --keyword 高三作文训练12.8|作文训练 --formats md json --root out/cn_export`）：
  2 份语文作文（高三作文训练12.8 → b8089831；高三作文训练（11.24） → df4d68b6）均成功导出，
  md 含四个页签（总评 223 字 + 建议 126 字 / 全文建议 5 项 / 逐段对照 7 段 / 片段点评 9 条 / 字词纠错 29 处 /
  写作点评 基础 5 项 + 发展 4 项），json `composition_tabs` 齐全；英语写作（汇编五卷2应用文…）回归导出仍为原有四页签
  （个性点评 / 作文原文 / 逐句批改 / 单句润色）不受影响。
- 未改变：`composition_tabs` 的英语结构保持原样（键名不变），语文只在 `composition_tabs.engine="cn"` 下用新结构。
"""
    d.write_text(s, encoding="utf-8")
    print("doc updated")
else:
    print("doc skip")
