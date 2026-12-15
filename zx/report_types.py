"""学情报告的类型登记表。

手机 App 的「学情报告」有两个 tab，但**数据来源和详情布局按类型各不相同**：

考试报告 tab（数据源 ``report/getPageAllExamList``）
    - 手阅作业   examType=homework         逐题作答 + 原卷扫描 + 错题明细
    - 限时作业   examType=limitedTimeWork  同「手阅作业」，通常时长限制
    - 周考       examType=weeklyExam       同上，带班级/年级排名
    - 月考/期中/期末 examType=monthlyExam / midtermExam / terminalExam

作业报告 tab（数据源 ``migrate/homework/getHomeworkList``）
    - 智批作业   hwQueryType=sync_ai_hw        正确率 + 答题情况（五态），知识点常为空
    - 手阅作业   hwQueryType=102（默写/纸笔）  得分率 + 知识点，逐题以附件图为主
    - 写作       hwQueryType=writing_card      得分率 + 知识点（如「高中英语(默认)」），单题作文卡
    - 作文       hwQueryType=ai_hw_composition 作文 AI 点评（总评/润色/逐句），另有 topic 接口

注意：``写作`` 与 ``作文`` 是两类，前者是「写作卡」作业，后者带 AI 点评。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Dict, Optional


@dataclass(frozen=True)
class ReportKind:
    key: str
    label: str            # 本工具内部的细分类型名（导出文档里的「类型」）
    source: str           # exam / homework
    api: str              # 详情接口族
    score_label: str      # 「我的得分率」/「我的正确率」
    has_knowledge: bool
    has_topics: bool
    has_composition: bool
    layout: str           # 详情页主要区块（供文档与渲染分支用）
    badge: str = ""       # 手机 App 列表卡片左上角的徽标文字（实测截图：作业/写作/手阅作业/限时作业/周考）


KINDS: Dict[str, ReportKind] = {
    # ---- 考试报告 tab ----
    "handmark": ReportKind(
        "handmark", "手阅作业", "exam", "report/exam/getReportMain",
        "我的得分率", True, True, False,
        "成绩概览 → 逐题作答 → 错题明细 → 作答原卷",
    ),
    "timed": ReportKind(
        "timed", "限时作业", "exam", "report/exam/getReportMain",
        "我的得分率", True, True, False,
        "成绩概览（含用时）→ 逐题作答 → 错题明细 → 作答原卷",
    ),
    "weekly": ReportKind(
        "weekly", "周考", "exam", "report/exam/getReportMain",
        "我的得分率", True, True, False,
        "成绩概览（班级/年级排名）→ 逐题作答 → 错题明细 → 作答原卷",
    ),
    "monthly": ReportKind(
        "monthly", "月考", "exam", "report/exam/getReportMain",
        "我的得分率", True, True, False,
        "同上（月考/期中/期末共用）",
    ),
    # ---- 作业报告 tab ----
    "auto": ReportKind(
        "auto", "智批作业", "homework", "platform/wow/getHomeworkReportInfo",
        "我的正确率", False, True, False,
        "正确率 + 提交时间 → 答题情况（五态）→ 作答原卷",
        badge="作业",
    ),
    "paper": ReportKind(
        "paper", "手阅作业", "homework", "platform/wow/getHomeworkReportInfo",
        "我的得分率", True, True, False,
        "得分率 + 提交时间 → 知识点掌握 → 答题情况 → 作答原卷",
        badge="作业",
    ),
    "writing": ReportKind(
        "writing", "写作", "homework", "platform/wow/getHomeworkReportInfo",
        "我的得分率", True, True, False,
        "得分率 + 提交时间 → 知识点掌握 → 单题（作文卡）",
    ),
    "composition": ReportKind(
        "composition", "作文", "homework", "migrate/homework/getAiCompositionTopic",
        "我的得分率", True, False, True,
        "等级 + 分数 → 个性点评（内容/词汇语法/篇章结构/卷面）/ 作文原文 / 逐句批改 / 单句润色",
        badge="作业",
    ),
}

# 权威来源：api-parentreport/report/getsubject（手机 App「学情报告」筛选页同款列表）。
# 旧表把 04/05/06/07/08/09 猜成 物理/化学/生物/政治/历史/地理，与接口实际编码不符
# （接口里 05=物理、06=化学、09=美术、12=历史、13=生物学、14=地理、27=政治），
# 导致作业报告（只有 subjectCode 没有 subjectName）学科错位、目录树建错。
SUBJECT_NAMES = {
    "01": "语文",
    "02": "数学",
    "03": "英语",
    "05": "物理",
    "06": "化学",
    "09": "美术",
    "12": "历史",
    "13": "生物学",
    "14": "地理",
    "27": "政治",
    "90": "物理选修",
    "91": "化学选修",
    "92": "生物选修",
}


def subject_name(code: Any, fallback: str = "") -> str:
    text = str(code or "").strip()
    if len(text) == 1 and text.isdigit():
        text = text.zfill(2)
    return SUBJECT_NAMES.get(text, fallback or text)


EXAM_TYPE_MAP = {
    "homework": "handmark",
    "limitedTimeWork": "timed",
    "weeklyExam": "weekly",
    "monthlyExam": "monthly",
    "midtermExam": "monthly",
    "terminalExam": "monthly",
}

HW_QUERY_MAP = {
    "sync_ai_hw": "auto",
    "102": "paper",
    "writing_card": "writing",
    "ai_hw_composition": "composition",
}


def kind_of(item: Dict[str, Any], source: Optional[str] = None) -> str:
    """按数据来源判定类型；判定不出来返回空字符串。"""
    src = source or str(item.get("_source") or "")
    if src == "homework":
        return HW_QUERY_MAP.get(str(item.get("hwQueryType") or ""), "")
    if src == "exam":
        return EXAM_TYPE_MAP.get(str(item.get("examType") or ""), "")
    # 未标来源时按字段猜
    if item.get("hwQueryType") is not None:
        return HW_QUERY_MAP.get(str(item.get("hwQueryType") or ""), "")
    return EXAM_TYPE_MAP.get(str(item.get("examType") or ""), "")


def kind(key: str) -> Optional[ReportKind]:
    return KINDS.get(key)


def label(key: str) -> str:
    k = KINDS.get(key)
    return k.label if k else ""


def badge(key: str) -> str:
    """手机 App 列表徽标文字（作业报告 tab 实测只有「作业」与「写作」两种徽标）。"""
    k = KINDS.get(key)
    if not k:
        return ""
    return k.badge or k.label
