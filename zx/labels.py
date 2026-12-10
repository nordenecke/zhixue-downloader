"""展示用的标签/年份/地区解析（GUI 与 CLI 共用，不依赖 tkinter）。"""

from __future__ import annotations

import re
from datetime import datetime
from typing import Any, Dict

EXAM_TYPE_LABELS = {
    "weeklyExam": "周测",
    "monthlyExam": "月考",
    "midExam": "期中",
    "midtermExam": "期中",
    "terminalExam": "期末",
    "unifiedExam": "统考",
    "jointExam": "联考",
    "finalExam": "期末",
    "schoolExam": "校考",
    "exercise": "练习",
    "practice": "练习",
    "exam": "考试",
    "other": "其他",
}
# 学籍号前两位＝省级区划代码，用来显示「地区」
PROVINCE_NAMES = {
    "11": "北京", "12": "天津", "13": "河北", "14": "山西", "15": "内蒙古",
    "21": "辽宁", "22": "吉林", "23": "黑龙江",
    "31": "上海", "32": "江苏", "33": "浙江", "34": "安徽", "35": "福建",
    "36": "江西", "37": "山东",
    "41": "河南", "42": "湖北", "43": "湖南", "44": "广东", "45": "广西",
    "46": "海南",
    "50": "重庆", "51": "四川", "52": "贵州", "53": "云南", "54": "西藏",
    "61": "陕西", "62": "甘肃", "63": "青海", "64": "宁夏", "65": "新疆",
}


GRADE_PATTERN = re.compile(r"((?:高|初)[一二三]|小学[一二三四五六])")


def grade_from_exam_name(name: str) -> str:
    """接不到学校画像时，从「2027届高三年级…」这类考试名里兜底取年级。"""
    found = GRADE_PATTERN.search(name or "")
    if not found:
        return "未知年级"
    text = found.group(1)
    if text.startswith("小学"):
        return f"{text}年级"
    return f"{text}年级"


def exam_type_label(exam: Dict[str, Any]) -> str:
    raw = str(exam.get("examType") or "").strip()
    if not raw:
        return "未标注"
    return EXAM_TYPE_LABELS.get(raw, raw)


def exam_year_label(exam: Dict[str, Any]) -> str:
    try:
        return str(datetime.fromtimestamp(int(exam.get("examCreateDateTime") or 0) / 1000).year)
    except (ValueError, OSError, TypeError):
        return "未知"


def region_label(school_code: str) -> str:
    code = "".join(ch for ch in (school_code or "") if ch.isdigit())
    if len(code) >= 2 and code[:2] in PROVINCE_NAMES:
        return PROVINCE_NAMES[code[:2]]
    return "未知地区"
