"""作业报告（作业报告 tab）的构建与渲染。

和考试报告（``report/exam/*``）不是一套东西：
- 列表来自 ``migrate/homework/getHomeworkList``，字段与考试完全不同；
- 详情来自 ``gece`` 域名的 ``api/platform/wow/getHomeworkReport*``，需要 **App 登录态**；
- 四类（智批作业 / 手阅作业[纸笔] / 写作 / 作文）的详情布局各不相同，这里按 ``scoreMode``
  与 ``hwQueryType`` 分支渲染，而不是套同一张模板。
"""

from __future__ import annotations

import datetime as dt
from typing import Any, Dict, List, Optional, Tuple

from . import report_types as rt
from .config import Config
from .report import ReportClient, ReportError, ms_date

SCORE_MODE_LABEL = {1: "我的得分率", 2: "我的正确率"}

# 答题情况五态（手机图例：正确/半对/错误/未交/未批）
STATE_ORDER = ["正确", "半对", "错误", "未交", "未批"]


def _ratio(value: Any) -> str:
    try:
        num = float(value)
    except (TypeError, ValueError):
        return ""
    if num <= 1.0:
        num *= 100
    return f"{num:.1f}%"


def _time_text(value: Any) -> str:
    if not value:
        return ""
    if isinstance(value, (int, float)) and value > 1e12:
        return ms_date(value)
    return str(value)


def state_of(topic: Dict[str, Any]) -> str:
    """把 scoreStatus / 答案情况映射成手机上的五态。"""
    status = str(topic.get("scoreStatus") or "")
    answer = topic.get("myAnswer")
    if status == "5":
        return "未批"
    if answer in (None, "", "null") and topic.get("studentScore") in (None, ""):
        return "未交"
    if status in ("1",):
        return "正确"
    if status in ("3",):
        return "错误"
    if status in ("2",):
        return "半对"
    # 兜底：按分数判断
    try:
        got = float(topic.get("studentScore"))
        full = float(topic.get("standardScore") or 0)
    except (TypeError, ValueError):
        return ""
    if full and got >= full:
        return "正确"
    if got <= 0:
        return "错误"
    return "半对"


def build_homework_report(
    client: ReportClient,
    item: Dict[str, Any],
    with_detail: bool = True,
    log: Optional[Any] = None,
) -> Dict[str, Any]:
    """把一条作业列表项扩成一份可渲染的报告。"""

    def say(msg: str) -> None:
        if log:
            log(msg)

    key = rt.kind_of(item, "homework")
    kind = rt.kind(key)
    report: Dict[str, Any] = {
        "kind": "homework",
        "report_kind": key,
        "kind_label": kind.label if kind else "作业报告",
        "score_label": kind.score_label if kind else "我的得分率",
        "layout": kind.layout if kind else "",
        "homework": item,
        "info": {},
        "detail": {},
        "topics": [],
        "states": {},
        "notes": [],
    }

    if with_detail:
        try:
            report["info"] = client.homework_info(str(item.get("homeworkId")))
        except ReportError as exc:
            report["notes"].append(str(exc))
            say(f"  详情不可用：{exc}")
        if report["info"]:
            try:
                detail = client.homework_detail(str(item.get("homeworkId")))
                report["detail"] = detail
                report["topics"] = detail.get("userHomeworkTopicDetailList") or []
            except ReportError as exc:
                report["notes"].append(str(exc))
                say(f"  逐题不可用：{exc}")

    if key == "composition":
        try:
            report["composition"] = client.composition_topics(str(item.get("homeworkId")))
            if not (report["composition"].get("compositionTopicInfoList") or []):
                report["notes"].append("作文 topic 为空：平台未返回本题作文信息")
        except ReportError as exc:
            report["notes"].append(str(exc))

    counts: Dict[str, int] = {name: 0 for name in STATE_ORDER}
    for topic in report["topics"]:
        state = state_of(topic)
        if state in counts:
            counts[state] += 1
    report["states"] = counts
    return report


def _kv_table(rows: List[Tuple[str, str]]) -> List[str]:
    out = ["| 项目 | 内容 |", "| --- | --- |"]
    for key, value in rows:
        out.append(f"| {key} | {value or '—'} |")
    return out


def render_homework_markdown(report: Dict[str, Any]) -> Tuple[str, List[str]]:
    """渲染成 md；返回 (正文, 远程图片列表)。"""

    item = report.get("homework") or {}
    info = report.get("info") or {}
    detail = report.get("detail") or {}
    kind_label = report.get("kind_label") or "作业报告"
    score_label = report.get("score_label") or "我的得分率"
    name = item.get("homeworkName") or info.get("title") or "未命名作业"
    images: List[str] = []

    lines: List[str] = [f"# {name}", ""]
    if report.get("notes"):
        lines.append("> ⚠ " + "；".join(report["notes"]))
        lines.append("")

    rate = info.get("myMasterRate")
    if rate is None:
        rate = detail.get("scoreRate")
    rows: List[Tuple[str, str]] = [
        ("类型", kind_label),
        ("学科", rt.subject_name(item.get("subjectCode"), item.get("subjectName") or "")),
        ("提交时间", _time_text(info.get("submitTime") or detail.get("submitTime"))),
        (score_label, _ratio(rate)),
        ("得分", f"{detail.get('score')} / {detail.get('standardScore')}" if detail.get("score") is not None else ""),
    ]
    lines += ["## 概览", ""] + _kv_table(rows) + [""]

    # 知识点（智批作业通常为空）
    kps = info.get("knowledgePointDetailList") or []
    lines += ["## 知识点掌握情况", ""]
    if kps:
        lines += ["| 知识点 | 掌握率 |", "| --- | --- |"]
        for kp in kps:
            lines.append(f"| {kp.get('knowledgePointName') or '—'} | {_ratio(kp.get('knowledgePointMasterRate'))} |")
    else:
        lines.append("暂无知识点数据（平台未给本条作业挂知识点，手机端同样显示为空）。")
    lines.append("")

    # 答题情况
    states = report.get("states") or {}
    topics = report.get("topics") or []
    lines += ["## 答题情况", ""]
    if states:
        lines.append("正确 %d · 半对 %d · 错误 %d · 未交 %d · 未批 %d"
                     % (states.get("正确", 0), states.get("半对", 0), states.get("错误", 0),
                        states.get("未交", 0), states.get("未批", 0)))
        lines.append("")
    if topics:
        lines += ["| 题号 | 我的答案 | 得分 | 状态 |", "| --- | --- | --- | --- |"]
        for topic in topics:
            no = topic.get("topicNo") or topic.get("topicNumber") or ""
            answer = str(topic.get("myAnswer") or "").replace("\n", " ")[:40]
            score = f"{topic.get('studentScore')} / {topic.get('standardScore')}"
            lines.append(f"| {no} | {answer or '—'} | {score} | {state_of(topic)} |")
        lines.append("")
    else:
        lines.append("逐题明细未取到：作业详情接口需要 App 登录态（app_token）。")
        lines.append("")

    # 作文专属
    if report.get("report_kind") == "composition" or detail.get("composition"):
        lines += ["## 作文点评", "", "手机端此页为「个性点评 / 作文原文 / 逐句批改 / 单句润色」四段 AI 内容；"]
        lines.append("点评正文接口尚未抓到，当前版本只标注入口，不臆造内容。")
        lines.append("")

    # 原卷
    sheets = detail.get("answerSheetImageList") or []
    if sheets:
        lines += ["## 作答原卷", ""]
        for index, url in enumerate(sheets, start=1):
            lines.append(f"![原卷第{index}页]({url})")
            lines.append("")
            images.append(url)

    return "\n".join(lines).strip() + "\n", images


def export_homework(
    report: Dict[str, Any],
    root: Any,
    options: Any,
    log: Optional[Any] = None,
) -> Any:
    """落盘：目录与格式跟随其它报告的选项（目录树 / md / json / docx / pdf）。"""
    from pathlib import Path as _Path

    from . import formats as fmt
    from .export import ImageDownloader

    md_text, images = render_homework_markdown(report)
    item = report.get("homework") or {}
    name = item.get("homeworkName") or "作业报告"
    when = _time_text(item.get("generateTime")) or _time_text(item.get("submitTime"))
    day = when.split(" ")[0] or ""
    folder = fmt.safe_part(f"{name}_{str(item.get('homeworkId') or '')[:8]}", 90) or "作业报告"

    base = _Path(root)
    if getattr(options, "tree", True):
        base = fmt.tree_dir(
            base,
            subject=rt.subject_name(item.get("subjectCode"), item.get("subjectName") or ""),
            grade=getattr(options, "grade", "") or "",
            year=fmt.year_of(item.get("generateTime")),
            region=getattr(options, "region", "") or "",
        )
    target = base / "作业报告" / day / folder if day else base / "作业报告" / folder
    target.mkdir(parents=True, exist_ok=True)

    downloaded: List[_Path] = []
    if getattr(options, "images", True) and images:
        pool = ImageDownloader(log=log or (lambda *_: None), threads=getattr(options, "threads", 6))
        assets = target / "paper.assets"
        assets.mkdir(parents=True, exist_ok=True)
        mapping = pool.download(images, assets)
        for url, path in mapping.items():
            md_text = md_text.replace(url, f"paper.assets/{path.name}")
            downloaded.append(path)

    files = fmt.write_outputs(
        target,
        stem="report",
        formats=tuple(getattr(options, "formats", ("json", "md"))),
        title=name,
        md_text=md_text,
        payload=report,
        images=[Path(str(src)) for src in []],
        log=log,
    )
    return target, files
