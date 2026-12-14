"""作业报告（作业报告 tab）的构建与渲染。

和考试报告（``report/exam/*``）不是一套东西：
- 列表来自 ``migrate/homework/getHomeworkList``，字段与考试完全不同；
- 详情来自 ``gece`` 域名的 ``api/platform/wow/getHomeworkReport*``，需要 **App 登录态**；
- 四类（智批作业 / 手阅作业[纸笔] / 写作 / 作文）的详情布局各不相同，这里按 ``scoreMode``
  与 ``hwQueryType`` 分支渲染，而不是套同一张模板。
"""

from __future__ import annotations

import datetime as dt
import html as html_lib
import re
from typing import Any, Dict, List, Optional, Tuple

from . import report_types as rt
from .config import Config
from .report import ReportClient, ReportError, ms_date

SCORE_MODE_LABEL = {1: "我的得分率", 2: "我的正确率"}

# 答题情况五态（手机图例：正确/半对/错误/未交/未批）
def _placeholder(x):  # noqa: D103
    return x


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


_IMG_SRC = re.compile(r'<img[^>]+src=["\']([^"\']+)["\']', re.I)
_TAG = re.compile(r"<[^>]+>")


def _html_text_images(html: str) -> Tuple[str, List[str]]:
    """把作文题干的富文本拆成「纯文本 + 图片地址」。"""
    html = re.sub(r"<(style|script)[^>]*>.*?</\1>", "", html or "", flags=re.S | re.I)
    text = _TAG.sub("\n", html)
    text = html_lib.unescape(text)
    text = re.sub(r"\n{3,}", "\n\n", text).strip()
    images = [u for u in _IMG_SRC.findall(html or "") if u.startswith("http")]
    return text, images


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

    if key == "composition" and report["topics"]:
        dto = (report["topics"][0].get("topicDTO") or {})
        text, imgs = _html_text_images(dto.get("topicContent") or "")
        if text or imgs:
            report["composition_prompt"] = {"text": text, "images": imgs,
                                            "topic_id": dto.get("topicId"),
                                            "knowledge": dto.get("knowledgeMap") or {}}

    if key in ("composition", "writing", "writing_card"):
        try:
            report["composition"] = client.composition_topics(str(item.get("homeworkId")))
            infos = report["composition"].get("compositionTopicInfoList") or []
            if not infos:
                report["notes"].append("作文 topic 为空：平台未返回本题作文信息")
            else:
                try:
                    report["composition_analysis"] = client.composition_report(
                        str(item.get("homeworkId")), str(infos[0].get("topicId")))
                except ReportError as exc:
                    report["notes"].append(f"作文点评不可用：{exc}")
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


def _score_text(report: Dict[str, Any]) -> str:
    """概览里的「得分 / 满分」：详情缺满分时退回题目的 standardScore 之和。"""
    detail = report.get("detail") or {}
    score = detail.get("score")
    if score is None:
        for topic in report.get("topics") or []:
            if topic.get("studentScore") is not None:
                score = topic.get("studentScore")
                break
    if score is None:
        return ""
    full = detail.get("standardScore")
    if full in (None, 0):
        total = sum(float(t.get("standardScore") or 0) for t in (report.get("topics") or []))
        full = round(total, 1) if total else None
    return f"{score} / {full}" if full else str(score)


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
        ("得分", _score_text(report)),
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

    # 作文点评（作文 + 写作两类共用 getPpytReport）
    if report.get("composition_analysis"):
        lines += _render_composition_analysis(report, images)
    elif report.get("report_kind") == "composition":
        prompt = report.get("composition_prompt") or {}
        lines += ["## 作文题面", ""]
        if (prompt.get("knowledge") or {}):
            lines.append("知识点：" + "、".join(prompt["knowledge"].values()))
            lines.append("")
        if prompt.get("text"):
            lines += [prompt["text"], ""]
        for url in prompt.get("images") or []:
            lines += [f"![作文题面]({url})", ""]
            images.append(url)
        if not prompt.get("text") and not prompt.get("images"):
            lines += ["（平台未返回作文题面）", ""]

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


def _render_composition_analysis(report: Dict[str, Any], images: List[str]) -> List[str]:
    """把 getPpytReport 的 AI 点评渲染成 md（四个页签 + 好词好句）。"""
    data = (report.get("composition_analysis") or {}).get("writingAnalysisStu") or {}
    if not data:
        return ["## 作文点评", "",
                "> ⚠ 点评数据未取到（接口返回为空）。", ""]

    out: List[str] = ["## 作文点评", "", "内容由平台 AI 生成，照原样收录。", ""]

    content = data.get("contentAnalysisDTO") or {}
    if content.get("content") or content.get("keypointsCoverage"):
        out += ["### 个性点评（内容）", ""]
        for line in str(content.get("content") or "").splitlines():
            if line.strip():
                out += [line.strip(), ""]
        if content.get("keypointsCoverage"):
            out += ["- 覆盖要点：" + "；".join(content["keypointsCoverage"]), ""]
        if content.get("notKeypointsCoverage"):
            out += ["- 未覆盖：" + "；".join(content["notKeypointsCoverage"]), ""]
        if content.get("wordGrammar"):
            out += ["#### 词汇语法", ""]
            for line in str(content["wordGrammar"]).splitlines():
                if line.strip():
                    out += [line.strip(), ""]

    ocr = data.get("imageAnswerToOCR")
    if ocr:
        out += ["### 作文原文（OCR）", "", ocr.strip(), ""]
    answer = data.get("imageAnswer")
    if answer:
        urls = [u for u in re.findall(r"https?://[^\"\\]+", str(answer))][:3]
        for index, url in enumerate(urls, start=1):
            out += [f"![作文原卷{index}]({url})", ""]
            images.append(url)

    retouch = ((data.get("chapterRetouchDiagnose") or {}).get("chapterRetouch") or "").strip()
    if retouch:
        out += ["### 全文润色", "", retouch, ""]

    sentences = data.get("sentenceCorrectDiagnoseList") or []
    if sentences:
        out += ["### 逐句批改", "", f"共 {len(sentences)} 句，下面列出前 8 句。", ""]
        for item in sentences[:8]:
            before = str(item.get("beforeSentenceContext") or "").strip()
            after = str(item.get("afterSentenceContext") or "").strip()
            errors = [c.get("errorName") for c in (item.get("commentsAtomEngine") or []) if c.get("errorName")]
            if not before and not after:
                continue
            out.append(f"- 原句：{before or '—'}")
            if after and after != before:
                out.append(f"  - 改句：{after}")
            if errors:
                out.append("  - 问题：" + "、".join(dict.fromkeys(errors)))
            out.append("")
        if len(sentences) > 8:
            out += [f"> 其余 {len(sentences) - 8} 句见 JSON 的 `sentenceCorrectDiagnoseList`。", ""]

    words = (data.get("wordsSentences") or {}).get("goodWords") or {}
    cats = [c for c in (words.get("categories") or []) if c.get("items")]
    if cats:
        out += ["### 好词好句", ""]
        for cat in cats[:6]:
            items = [i.get("word") or i.get("sentence") for i in (cat.get("items") or [])][:8]
            items = [i for i in items if i]
            if items:
                out.append(f"- {cat.get('categoryName') or '其他'}：{'、'.join(items)}")
        out.append("")

    return out
