# -*- coding: utf-8 -*-
"""把第 9 节（语文作文验证）追加到 docs/学情报告-类型对照.md。"""
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
p = ROOT / "docs" / "学情报告-类型对照.md"
t = p.read_text(encoding="utf-8")
if "## 9. 语文作文" in t:
    print("already has section 9")
else:
    add = """

## 9. 语文作文（总评 / 全文润色 / 原文点评 / 写作点评）同样「一次请求全量返回」（2026-12-14 验证）

- 最新抓包 `probe/cap/20261214-224815`（22:48:15–22:49:18）里只有 1 条 flow：`GET ali-bg.zhixue.com/api-parentReport/taskCenter/obtainCreditByTask?...&taskType=viewReportTask`（22:48:57，200，`errorCode 80006 任务已完成`），**没有任何内容请求**。四个页签点了没有新请求 → 与英语作文一样是本地渲染。
- 语文作文的内容接口不在 gece 的 `getPpytReport`（对语文 topic 返回 `result:null`），而在 ali-bg 的「评批一体」接口（学情报告 H5 包 `htmHwReport/2.0.1343` 的 `chunk_79` / `chunk_91` / `chunk_54` 里找到）：
  `GET https://ali-bg.zhixue.com/api-parentReport/migrate/homework/findStuReport?examId=<hwId>&clazzId=<clazzId>&topicId=<topicId>&studentId=<studentId>&schoolId=<schoolId>&token=<App token>`
  （页面流程：`getCompositionBaseInfo` / `getAICompositionTopic`（ali-bg `getAiCompositionTopic`）取 topicId → `findStuReport` 一次拿全 → 四页签纯前端渲染，`visibleModules` 里按 feature 开关拼标签页，切 tab 只改 `activeTab`）。
- 用 224815 抓包里的 App token 实测三条语文作文（`probe/probe_cn_findstureport.py`）：
  - `高三作文训练12.8`（hw `b8089831…`、topic `727a6cbd…`）：**200，result 60,591 字符**
  - `高三作文训练（11.24）`（hw `df4d68b6…`、topic `47bcf864…`）：**200，result 51,394 字符**
  - `20261008作业--AI润色作文(便捷卡)`（hw `sp587698…`）：200，`result:null`（平台还没生成点评）
- 一条 `findStuReport` 响应里的 `result.ppytSelfAnalysis`（63,006 字符，`protocolVersion:v2`）就装下了全部页签：
  - **总评**：`overallResult.totalComment`（225 字总评）、`totalSuggestion`（建议），对应 H5 组件 `PpytOverallComment` 绑定 `overall-result`
  - **全文润色**：`contextPolish`（14 段，每段 `oriPara/polishPara/polishResults`）+ `fullTextSuggestions`（审题立意、思辨能力、行文逻辑、内容、表达 5 项），绑定 `PpytPolishPanelHigh`
  - **原文点评**：`article.paragraphs[].sentences`（原文分段分句）+ `fragmentCommentList`（9,219 字符片段点评）+ `wordsCorrectResultList`（6,369 字符字词纠错），绑定 `PpytOriginCommentHigh`
  - **写作点评**：`overallResult.writeComment` 按 `group=basic`（中心/内容/结构/表达/规范，各带 score/comment）与 `group=development`（深刻/丰富/文采/创意）拆给 `PpytWritingComment` 的 `basic-data` / `development-data`
  - **习作要求点评**：`writingDirectionCommentList`（本样本为空；v2 协议空数组时 `hasRequirementData` 为 false 不显示页签）
- 另：`articleAnalysis` / `ppytAnalysis` 在该响应里为 null，正文数据都在 `ppytSelfAnalysis`；原卷图在 `student.imageAnswer` / `cutImageAnswer`（OSS URL 列表），分数 `score 42.0 / standScore 60.0 / level 三类`，`student.orderPermissions=zhComposition`。
- 结论：**语文作文也是「一次请求全量返回、四页签本地渲染」**，与英语作文一致；区别只是接口从 gece `getPpytReport` 换成 ali-bg `findStuReport`，字段从 `writingAnalysisStu` 换成 `ppytSelfAnalysis`。抓包时抓不到它是因页面在开抓前已加载完（或 WebView 缓存），需要时直接按上面 URL 调即可。
"""
    p.write_text(t.rstrip("\n") + add, encoding="utf-8")
    print("doc appended", len(p.read_text(encoding="utf-8")))
