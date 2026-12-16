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
import json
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
    # 实测口径（App「答题情况」与得分率一致）：2=正确、1=错误、3=半对（答了但不全对）
    # 例：周练08 状态 2×13、1×3、未批×7 → 正确率 13/(23-7)=81.3%，与 App 一致
    if status in ("2",):
        return "正确"
    if status in ("1",):
        return "错误"
    if status in ("3",):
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
        say("  读取作业详情…")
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
                hw_id = str(item.get("homeworkId"))
                topic_id = str(infos[0].get("topicId"))
                try:
                    report["composition_analysis"] = client.composition_report(hw_id, topic_id)
                    if (report["composition_analysis"].get("writingAnalysisStu") or {}):
                        report["composition_tabs"] = build_composition_tabs(
                            report["composition_analysis"])
                except ReportError as exc:
                    report["notes"].append(f"作文点评不可用：{exc}")
                # 英语写作走 gece getPpytReport；语文作文（评批一体）走 ali-bg findStuReport
                if not report.get("composition_tabs"):
                    try:
                        cn = client.cn_composition_report(hw_id, topic_id)
                        if cn and (cn.get("ppytSelfAnalysis") or {}):
                            report["cn_composition_analysis"] = cn
                            report["composition_tabs"] = build_cn_composition_tabs(cn)
                    except ReportError as exc:
                        report["notes"].append(f"语文作文点评不可用：{exc}")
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
        (
            "学科",
            detail.get("subjectName")
            or item.get("subjectName")
            or rt.subject_name(item.get("subjectCode"), ""),
        ),
        ("提交时间", _time_text(info.get("submitTime") or detail.get("submitTime"))),
        (score_label, _ratio(rate)),
    ]
    # 智批作业（自动批改）手机端只展示「我的正确率」，没有总分口径；逐题得分(0/1) 不能当总分。
    if report.get("kind") != "auto":
        score_text = _score_text(report)
        if score_text:
            rows.append(("得分", score_text))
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
        lines.append("逐题明细为空：平台未返回逐题数据（详情接口不可用时也会为空，见上方提示）。")
        lines.append("")

    # 作文点评：英语写作走 getPpytReport，语文作文走 findStuReport
    if report.get("composition_analysis"):
        lines += _render_composition_analysis(report, images)
    elif report.get("cn_composition_analysis"):
        lines += _render_cn_composition_analysis(report, images)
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

    md = "\n".join(lines).strip() + "\n"
    failures = report.get("imageFailures") or []
    if failures:
        from . import formats as _fmt

        md = _fmt.replace_failed_images(
            md,
            {
                f.get("url"): f.get("reason") or "未知原因"
                for f in failures
                if isinstance(f, dict) and f.get("url")
            },
        )
    return md, images


def homework_folder(
    item: Dict[str, Any], root: Any, options: Any, detail: Optional[Dict[str, Any]] = None
) -> "Any":
    """计算一份作业报告的目标目录（与 export_homework 同规则，供跳过/续传预判）。"""
    from pathlib import Path as _Path

    from . import formats as fmt

    name = item.get("homeworkName") or "作业报告"
    when = _time_text(item.get("generateTime")) or _time_text(item.get("submitTime"))
    day = when.split(" ")[0] or ""
    folder = fmt.safe_part(f"{name}_{str(item.get('homeworkId') or '')[:8]}", 90) or "作业报告"
    base = _Path(root)
    if getattr(options, "tree", True):
        base = fmt.tree_dir(
            base,
            subject=(detail or {}).get("subjectName")
            or item.get("subjectName")
            or rt.subject_name(item.get("subjectCode"), ""),
            grade=getattr(options, "grade", "") or "",
            year=fmt.year_of(item.get("generateTime")),
            region=getattr(options, "region", "") or "",
        )
    return base / "作业报告" / day / folder if day else base / "作业报告" / folder


def export_homework(
    report: Dict[str, Any],
    root: Any,
    options: Any,
    log: Optional[Any] = None,
    downloader: Optional[Any] = None,
) -> Any:
    """落盘：目录与格式跟随其它报告的选项（目录树 / md / json / docx / pdf）。"""
    from pathlib import Path as _Path

    from . import formats as fmt
    from .export import ImageDownloader

    item = report.get("homework") or {}
    name = item.get("homeworkName") or "作业报告"
    target = homework_folder(item, root, options, report.get("detail") or {})
    if (getattr(options, "duplicate", "overwrite") or "overwrite") == "skip" and target.is_dir() and any(target.iterdir()):
        if log:
            log(f"  跳过（已存在）：{target}")
        return target, []

    md_text, images = render_homework_markdown(report)
    target.mkdir(parents=True, exist_ok=True)

    downloaded: List[_Path] = []
    local_map: Dict[str, str] = {}
    failed: Dict[str, str] = {}
    all_urls = list(dict.fromkeys(list(images) + fmt.collect_payload_image_urls(report)))
    if getattr(options, "images", True) and all_urls:
        pool = downloader or ImageDownloader(
            log=log or (lambda *_: None), threads=getattr(options, "threads", 6)
        )
        assets = target / "paper.assets"
        assets.mkdir(parents=True, exist_ok=True)
        mapping = pool.download(all_urls, assets)
        failed = fmt.parse_download_failures(pool.failed)
        allowed = set(all_urls)
        failed = {url: reason for url, reason in failed.items() if url in allowed}
        for url, path in mapping.items():
            md_text = md_text.replace(url, f"paper.assets/{path.name}")
            local_map[url] = f"paper.assets/{path.name}"
            downloaded.append(path)
        if failed:
            md_text = fmt.replace_failed_images(md_text, failed)

    payload = fmt.localize_urls(report, local_map) if local_map else report
    if isinstance(payload, dict):
        payload = dict(payload)
        payload["markdown"] = md_text
        if failed:
            payload["imageFailures"] = [{"url": u, "reason": r} for u, r in failed.items()]
    files = fmt.write_outputs(
        target,
        stem="report",
        formats=tuple(getattr(options, "formats", ("json", "md"))),
        title=name,
        md_text=md_text,
        payload=payload,
        images=[Path(str(src)) for src in []],
        log=log,
    )
    return target, files


def _level(value: Any) -> Optional[int]:
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _split_urls(value: Any) -> List[str]:
    """``imageAnswer`` 是 JSON 字符串数组（或已是列表），统一拆成 URL 列表。"""
    if not value:
        return []
    items = value
    if isinstance(value, str):
        try:
            items = json.loads(value)
        except ValueError:
            items = re.findall(r"https?://[^\"'\\]+", value)
    urls: List[str] = []
    if isinstance(items, list):
        for item in items:
            if isinstance(item, dict):
                item = item.get("url") or item.get("imgUrl") or ""
            urls.extend(re.findall(r"https?://[^\"'\\]+", str(item or "")))
    return list(dict.fromkeys(urls))


def build_composition_tabs(analysis: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    """把 ``getPpytReport`` 的响应按手机「报告详情」的四个页签拆成结构化字典。

    字段 → 页签（英语写作，真实样本验证）：

    - 个性点评 ← ``writingAnalysisStu.contentAnalysisDTO``（内容 / 词汇语法 / 篇章结构 / 卷面）
    - 作文原文 ← ``imageAnswerToOCR`` + ``imageAnswer`` + ``wordsSentences``（好词 / 好句）
    - 逐句批改 ← ``sentenceCorrectDiagnoseList``（原句 / 改句 / 原子批改 / 点评）
    - 单句润色 ← ``sentenceCorrectDiagnoseInfo``（写作阶段阶梯 + 结构润色 + 语言润色）
    - 全文润色 ← ``chapterRetouchDiagnose.chapterRetouch``

    注：``contentTranslation.cn`` 与主字段、``sentenceCommentTranslation.cn[*]`` 与
    ``explainComment`` 在真实样本里逐字相同，属于多语言副本，这里不重复收录。
    """
    analysis = analysis or {}
    data = analysis.get("writingAnalysisStu") or {}
    student = analysis.get("student") or {}
    content = data.get("contentAnalysisDTO") or {}

    dimensions: Dict[str, Any] = {}
    for name, text_key, level_key in (
        ("内容", "content", "contentLevel"),
        ("词汇语法", "wordGrammar", "wordGrammarLevel"),
        ("篇章结构", "chapter", "chapterLevel"),
        ("卷面", "wordNum", "wordNumLevel"),
    ):
        dim: Dict[str, Any] = {
            "text": str(content.get(text_key) or "").strip(),
            "level": _level(content.get(level_key)),
        }
        if name == "内容":
            dim["keypointsCoverage"] = list(content.get("keypointsCoverage") or [])
            dim["notKeypointsCoverage"] = list(content.get("notKeypointsCoverage") or [])
        dimensions[name] = dim

    ws = data.get("wordsSentences") or {}

    def _good_words(block: Dict[str, Any]) -> List[Dict[str, Any]]:
        out: List[Dict[str, Any]] = []
        for cat in block.get("categories") or []:
            items = [
                {k: it.get(k) for k in ("word", "wordType", "partOfSpeech", "meaning",
                                        "examples", "replacedWord", "frequency")}
                for it in (cat.get("items") or [])
            ]
            if items:
                out.append({"category": cat.get("categoryName") or "", "items": items})
        return out

    def _good_sentences(block: Dict[str, Any]) -> List[Dict[str, Any]]:
        out: List[Dict[str, Any]] = []
        for cat in block.get("categories") or []:
            items = [
                {k: it.get(k) for k in ("sentence", "oriSentence", "patterns", "studentName")}
                for it in (cat.get("items") or [])
            ]
            if items:
                out.append({"category": cat.get("categoryName") or "", "items": items})
        return out

    original = {
        "label": "作文原文",
        "ocr": str(data.get("imageAnswerToOCR") or "").strip(),
        "images": _split_urls(data.get("imageAnswer")),
        "good_words": _good_words(ws.get("goodWords") or {}),
        "good_sentences": _good_sentences(ws.get("goodSentences") or {}),
    }

    sentences: List[Dict[str, Any]] = []
    for idx, item in enumerate(data.get("sentenceCorrectDiagnoseList") or [], start=1):
        atoms = [
            {
                "errorName": a.get("errorName") or "",
                "from": a.get("from") or "",
                "to": a.get("to") or "",
                "operation": a.get("operation") or "",
                "explainComment": a.get("explainComment") or "",
            }
            for a in (item.get("commentsAtomEngine") or [])
        ]
        sentences.append({
            "index": item.get("sentenceIndex", idx),
            "before": str(item.get("beforeSentenceContext") or "").strip(),
            "after": str(item.get("afterSentenceContext") or "").strip(),
            "comment": item.get("explainComment") or "",
            "atoms": atoms,
        })

    info = data.get("sentenceCorrectDiagnoseInfo") or {}
    stages = [
        {
            "index": p.get("index"),
            "name": p.get("current") or "",
            "content": p.get("content") or "",
            "range": [p.get("startRange"), p.get("endRange")],
        }
        for p in (info.get("polishDiagnoseList") or [])
    ]

    def _refines(items: Any) -> List[Dict[str, Any]]:
        out: List[Dict[str, Any]] = []
        for group in items or []:
            suggestions = [
                {
                    "name": c.get("name") or "",
                    "comment": c.get("comment") or "",
                    "refine": c.get("refineFragment") or "",
                }
                for c in (group.get("comments") or [])
            ]
            if group.get("oriFragment") or suggestions:
                out.append({"oriFragment": group.get("oriFragment") or "",
                            "suggestions": suggestions})
        return out

    polish = {
        "label": "单句润色",
        "stageIndex": info.get("polishDiagnoseIndex"),
        "stages": stages,
        "structure": _refines(info.get("ppytContentStructureSentenceRefine")),
        "language": _refines(info.get("ppytLanguageExpressionSentenceRefine")),
    }

    retouch = str((data.get("chapterRetouchDiagnose") or {}).get("chapterRetouch") or "").strip()

    return {
        "score": {
            "score": student.get("score"),
            "standardScore": student.get("standardScore"),
            "scoreRate": student.get("scoreRate"),
            "scoreGrade": student.get("scoreGrade"),
        },
        "student": {
            "name": student.get("studentName") or "",
            "id": student.get("studentId") or "",
        },
        "personality": {"label": "个性点评", "dimensions": dimensions},
        "original": original,
        "sentence_correction": {"label": "逐句批改", "sentences": sentences},
        "sentence_polish": polish,
        "full_polish": {"label": "全文润色", "text": retouch},
    }


def build_cn_composition_tabs(analysis: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    """把 ``findStuReport`` 的响应按手机「报告详情」的页签拆成结构化字典（语文作文）。

    字段 → 页签（真实样本「高三作文训练12.8」验证）：

    - 总评 ← ``ppytSelfAnalysis.overallResult``（totalComment / totalSuggestion）
    - 全文润色 ← ``fullTextSuggestions``（审题立意 / 思辨能力 / 行文逻辑 / 内容 / 表达）
               + ``contextPolish``（前半为原段 + 改动清单，后半为润色后整段，一一对应）
    - 原文点评 ← ``article.paragraphs``（OCR 原文）+ ``fragmentCommentList``（片段点评）
               + ``wordsCorrectResultList``（字词纠错）+ ``student.imageAnswer``（原卷）
    - 写作点评 ← ``overallResult.writeComment`` 中 group 为 basic / development 的评分项
    - 习作要求点评 ← ``writingDirectionCommentList``（平台没给时为空）
    """
    analysis = analysis or {}
    data = analysis.get("ppytSelfAnalysis") or {}
    student = analysis.get("student") or {}
    overall = data.get("overallResult") or {}

    def _write_items(group: str) -> List[Dict[str, Any]]:
        out: List[Dict[str, Any]] = []
        for item in overall.get("writeComment") or []:
            if str(item.get("group") or "") != group:
                continue
            out.append({
                "name": item.get("name") or "",
                "score": item.get("score"),
                "comment": item.get("comment") or "",
            })
        return out

    # 全文润色：contextPolish 前半（oriPara）与后半（polishPara）按顺序一一对应
    polish = data.get("contextPolish") or []
    pairs: List[Dict[str, Any]] = []
    half = len(polish) // 2
    paired = (
        half > 0
        and len(polish) % 2 == 0
        and all(x.get("oriPara") and not x.get("polishPara") for x in polish[:half])
        and all(x.get("polishPara") and not x.get("oriPara") for x in polish[half:])
    )
    if paired:
        for ori, pol in zip(polish[:half], polish[half:]):
            pairs.append({
                "original": str(ori.get("oriPara") or ""),
                "polished": str(pol.get("polishPara") or ""),
                "changes": [
                    {"operation": op.get("operation") or "", "from": op.get("from") or "",
                     "to": op.get("to") or ""}
                    for op in (ori.get("polishResults") or [])
                ],
            })
    else:
        for item in polish:
            if item.get("oriPara") and item.get("polishPara"):
                pairs.append({
                    "original": str(item.get("oriPara") or ""),
                    "polished": str(item.get("polishPara") or ""),
                    "changes": [
                        {"operation": op.get("operation") or "", "from": op.get("from") or "",
                         "to": op.get("to") or ""}
                        for op in (item.get("polishResults") or [])
                    ],
                })

    suggestions: List[Dict[str, Any]] = []
    for item in data.get("fullTextSuggestions") or []:
        suggestions.append({
            "name": item.get("name") or "",
            "summary": item.get("summary") or "",
            "comment": item.get("comment") or "",
            "suggestion": item.get("suggestion") or "",
            "instances": [
                {"instance": x.get("instance") or "", "suggestion": x.get("suggestion") or ""}
                for x in (item.get("suggestionAndInstances") or [])
                if isinstance(x, dict) and (x.get("instance") or x.get("suggestion"))
            ],
        })

    paragraphs: List[Dict[str, Any]] = []
    for index, para in enumerate((data.get("article") or {}).get("paragraphs") or []):
        paragraphs.append({
            "index": index,
            "content": str(para.get("content") or ""),
            "sentences": [str(s.get("content") or "") for s in (para.get("sentences") or [])],
        })

    fragments: List[Dict[str, Any]] = []
    for frag in data.get("fragmentCommentList") or []:
        comments = [
            {
                "label": c.get("labelCode") or "",
                "polarity": c.get("polarity") or "",
                "brief": c.get("briefComment") or "",
                "comment": c.get("comment") or "",
                "suggestion": c.get("suggestion") or "",
            }
            for c in (frag.get("commentDetailList") or [])
        ]
        fragments.append({
            "paragraph": frag.get("graphIndex"),
            "content": str(frag.get("fragmentContent") or ""),
            "comments": comments,
        })

    words = [
        {
            "paragraph": w.get("graphIndex"),
            "type": w.get("type") or "",
            "from": w.get("from") or "",
            "to": w.get("to") or "",
        }
        for w in (data.get("wordsCorrectResultList") or [])
    ]

    return {
        "engine": "cn",
        "score": {
            "score": analysis.get("score", student.get("score")),
            "standardScore": analysis.get("standScore", student.get("standardScore")),
            "scoreRate": analysis.get("scoreRate", student.get("scoreRate")),
            "level": analysis.get("level") or "",
            "scoreGrade": student.get("scoreGrade"),
        },
        "student": {"name": student.get("studentName") or "", "id": student.get("studentId") or ""},
        "overall": {
            "label": "总评",
            "text": overall.get("totalComment") or "",
            "suggestion": overall.get("totalSuggestion") or "",
        },
        "full_polish": {"label": "全文润色", "suggestions": suggestions, "paragraphs": pairs},
        "original": {
            "label": "原文点评",
            "ocr": "\n".join(p["content"] for p in paragraphs if p["content"]),
            "images": _split_urls(student.get("imageAnswer")),
            "paragraphs": paragraphs,
            "fragments": fragments,
            "word_corrections": words,
        },
        "writing": {
            "label": "写作点评",
            "basic": _write_items("basic"),
            "development": _write_items("development"),
        },
        "requirement": {
            "label": "习作要求点评",
            "items": list(data.get("writingDirectionCommentList") or []),
        },
    }


def _md_paragraphs(text: Any) -> List[str]:
    out: List[str] = []
    for line in str(text or "").splitlines():
        if line.strip():
            out += [line.strip(), ""]
    return out


def _render_cn_composition_analysis(report: Dict[str, Any], images: List[str]) -> List[str]:
    """把语文作文 findStuReport 的 AI 点评渲染成 md（四页签：总评 / 全文润色 / 原文点评 / 写作点评）。"""
    analysis = report.get("cn_composition_analysis") or {}
    data = analysis.get("ppytSelfAnalysis") or {}
    if not data:
        return ["## 作文点评", "", "> ⚠ 点评数据未取到（接口返回为空）。", ""]
    tabs = report.get("composition_tabs") or build_cn_composition_tabs(analysis)

    out: List[str] = ["## 作文点评", "", "内容由平台 AI 生成，照原样收录。", ""]

    score = tabs.get("score") or {}
    if score.get("score") is not None and score.get("standardScore"):
        grade = f"（等级 {score['level']}）" if score.get("level") else ""
        out += [f"> 得分：{score.get('score')} / {score.get('standardScore')}{grade}　·　"
                "以下四个页签与「全文润色」都来自同一次 findStuReport 响应。", ""]

    # 一、总评
    overall = tabs.get("overall") or {}
    out += ["### 一、总评", ""]
    if overall.get("text"):
        out += _md_paragraphs(overall["text"])
    if overall.get("suggestion"):
        out += ["**写作建议**", ""] + _md_paragraphs(overall["suggestion"])
    if not overall.get("text") and not overall.get("suggestion"):
        out += ["> 平台未返回总评。", ""]

    # 二、全文润色（全文建议 + 逐段对照）
    full = tabs.get("full_polish") or {}
    out += ["### 二、全文润色", ""]
    suggestions = full.get("suggestions") or []
    if suggestions:
        out += ["#### 全文建议", ""]
        for sug in suggestions:
            head = f"**{sug.get('name') or '建议'}**"
            if sug.get("summary"):
                head += f"：{sug['summary']}"
            out += [head, ""]
            if sug.get("comment"):
                out += _md_paragraphs(sug["comment"])
            if sug.get("suggestion"):
                out += [f"- 建议：{sug['suggestion']}", ""]
            for inst in sug.get("instances") or []:
                if inst.get("instance"):
                    out += [f"  - 例：「{inst['instance']}」", ""]
    pairs = full.get("paragraphs") or []
    if pairs:
        out += ["#### 逐段对照", ""]
        for number, pair in enumerate(pairs, start=1):
            changes = pair.get("changes") or []
            out += [f"**第 {number} 段**", "",
                    f"- 原文：{pair.get('original') or '—'}",
                    f"- 润色：{pair.get('polished') or '—'}"]
            if changes:
                out.append(f"- 改动：共 {len(changes)} 处（替换 / 增补 / 删除）")
            out.append("")
    if not suggestions and not pairs:
        out += ["> 平台未返回全文润色数据。", ""]

    # 三、原文点评（原卷 + OCR 原文 + 片段点评 + 字词纠错）
    original = tabs.get("original") or {}
    out += ["### 三、原文点评", ""]
    for index, url in enumerate(original.get("images") or [], start=1):
        out += [f"![作文原卷{index}]({url})", ""]
        images.append(url)
    paragraphs = original.get("paragraphs") or []
    if paragraphs:
        out += ["**原文（OCR）**", ""]
        for number, para in enumerate(paragraphs, start=1):
            out += [f"{number}. {para.get('content') or '—'}", ""]
    fragments = original.get("fragments") or []
    if fragments:
        out += ["#### 片段点评", ""]
        for frag in fragments:
            para_no = frag.get("paragraph")
            where = f"（第 {para_no + 1} 段）" if isinstance(para_no, int) else ""
            out += [f"- **片段{where}**：「{frag.get('content') or '—'}」"]
            for c in frag.get("comments") or []:
                label = c.get("label") or "点评"
                polarity = {"positive": "亮点", "negative": "待改进"}.get(c.get("polarity") or "", "")
                tag = f"（{polarity}）" if polarity else ""
                body = c.get("comment") or c.get("brief") or ""
                out.append(f"  - **{label}**{tag}：{body}" if body else f"  - **{label}**{tag}")
                if c.get("brief") and c.get("comment"):
                    out.append(f"    - 简评：{c['brief']}")
                if c.get("suggestion"):
                    out.append(f"    - 建议：{c['suggestion']}")
            out.append("")
    else:
        out += ["> 平台未返回片段点评数据。", ""]
    words = original.get("word_corrections") or []
    if words:
        out += ["#### 字词纠错", ""]
        for w in words:
            para_no = w.get("paragraph")
            where = f"第 {para_no + 1} 段" if isinstance(para_no, int) else ""
            kind = w.get("type")
            if kind == "insert":
                change = f"增补「{w.get('to') or ''}」"
            elif kind == "delete":
                change = f"删除「{w.get('from') or ''}」"
            else:
                change = f"「{w.get('from') or ''}」→「{w.get('to') or ''}」"
            out.append(f"- {where}：{change}" if where else f"- {change}")
        out.append("")

    # 四、写作点评（基础等级 + 发展等级）
    writing = tabs.get("writing") or {}
    out += ["### 四、写作点评", ""]
    basic = writing.get("basic") or []
    development = writing.get("development") or []
    for title, items in (("基础等级", basic), ("发展等级", development)):
        if not items:
            continue
        out += [f"#### {title}", ""]
        for item in items:
            score_text = f"（{item.get('score')} 分）" if item.get("score") is not None else ""
            out.append(f"- **{item.get('name') or '—'}**{score_text}：{item.get('comment') or ''}")
        out.append("")
    if not basic and not development:
        out += ["> 平台未返回写作点评。", ""]

    requirement = (tabs.get("requirement") or {}).get("items") or []
    if requirement:
        out += ["### 习作要求点评", ""]
        for item in requirement:
            if isinstance(item, dict):
                text = (item.get("comment") or item.get("content") or item.get("name")
                        or json.dumps(item, ensure_ascii=False))
            else:
                text = str(item)
            out.append(f"- {text}")
        out.append("")

    return out


def _render_composition_analysis(report: Dict[str, Any], images: List[str]) -> List[str]:
    """把 getPpytReport 的 AI 点评渲染成 md（四页签：个性点评 / 作文原文 / 逐句批改 / 单句润色 + 全文润色）。"""
    analysis = report.get("composition_analysis") or {}
    data = analysis.get("writingAnalysisStu") or {}
    if not data:
        return ["## 作文点评", "",
                "> ⚠ 点评数据未取到（接口返回为空）。", ""]
    tabs = report.get("composition_tabs") or build_composition_tabs(analysis)

    out: List[str] = ["## 作文点评", "", "内容由平台 AI 生成，照原样收录。", ""]

    score = tabs.get("score") or {}
    if score.get("score") is not None and score.get("standardScore"):
        grade = f"（等级 {score['scoreGrade']}）" if score.get("scoreGrade") not in (None, "") else ""
        out += [f"> 得分：{score.get('score')} / {score.get('standardScore')}{grade}　·　"
                "以下四个页签与全文润色均来自同一次 getPpytReport 响应。", ""]

    # 一、个性点评
    out += ["### 一、个性点评", ""]
    dims = (tabs.get("personality") or {}).get("dimensions") or {}
    for name in ("内容", "词汇语法", "篇章结构", "卷面"):
        dim = dims.get(name) or {}
        text = str(dim.get("text") or "").strip()
        if not text and not dim.get("keypointsCoverage"):
            continue
        title = f"#### {name}"
        if dim.get("level") is not None:
            title += f"　（等级 {dim['level']}）"
        out += [title, ""]
        out += _md_paragraphs(text)
        if dim.get("keypointsCoverage"):
            out += ["- 覆盖要点：" + "；".join(dim["keypointsCoverage"]), ""]
        if dim.get("notKeypointsCoverage"):
            out += ["- 未覆盖要点：" + "；".join(dim["notKeypointsCoverage"]), ""]

    # 二、作文原文（OCR + 原卷图 + 好词好句）
    original = tabs.get("original") or {}
    out += ["### 二、作文原文", ""]
    if original.get("ocr"):
        out += ["**原文（OCR）**", "", original["ocr"], ""]
    for index, url in enumerate(original.get("images") or [], start=1):
        out += [f"![作文原卷{index}]({url})", ""]
        images.append(url)
    good_words = original.get("good_words") or []
    if good_words:
        out += ["#### 好词", ""]
        for cat in good_words:
            names: List[str] = []
            for it in cat.get("items") or []:
                word = it.get("word") or ""
                meaning = (it.get("meaning") or "").strip()
                if not word:
                    continue
                names.append(f"{word}（{meaning}）" if meaning else word)
            if names:
                out.append(f"- **{cat.get('category') or '其他'}**：{'、'.join(names)}")
        out.append("")
    good_sentences = original.get("good_sentences") or []
    if good_sentences:
        out += ["#### 好句", ""]
        for cat in good_sentences:
            items = [i for i in (cat.get("items") or []) if i.get("sentence")]
            if not items:
                continue
            out.append(f"- **{cat.get('category') or '其他'}**：")
            for it in items:
                out.append(f"  - {it.get('sentence')}")
            out.append("")

    # 三、逐句批改
    sentences = (tabs.get("sentence_correction") or {}).get("sentences") or []
    out += ["### 三、逐句批改", ""]
    if not sentences:
        out += ["> 平台未返回逐句批改数据。", ""]
    else:
        out += [f"共 {len(sentences)} 句。", ""]
        op_label = {"insert": "增补", "delete": "删除", "replace": "替换"}
        for number, sent in enumerate(sentences, start=1):
            out += [f"#### 第 {number} 句", "", f"- 原句：{sent.get('before') or '—'}"]
            if sent.get("after") and sent.get("after") != sent.get("before"):
                out.append(f"- 改句：{sent['after']}")
            atoms = sent.get("atoms") or []
            if atoms:
                out.append("- 批改：")
                for atom in atoms:
                    name = atom.get("errorName") or "问题"
                    src, dst = atom.get("from") or "", atom.get("to") or ""
                    op = op_label.get(str(atom.get("operation") or ""), str(atom.get("operation") or ""))
                    change = f"「{src}」→「{dst}」" if (src or dst) else ""
                    line = f"  - {name}"
                    if change:
                        line += f"：{change}"
                    if op:
                        line += f"（{op}）"
                    out.append(line)
                    if atom.get("explainComment"):
                        out.append(f"    - {atom['explainComment']}")
            if sent.get("comment"):
                out.append(f"- 点评：{sent['comment']}")
            out.append("")

    # 四、单句润色（写作阶段 + 结构润色 + 语言润色）
    polish = tabs.get("sentence_polish") or {}
    out += ["### 四、单句润色", ""]
    stages = polish.get("stages") or []
    if stages:
        out += ["#### 写作阶段", ""]
        stage_index = polish.get("stageIndex")
        for stage in stages:
            mark = "　← 当前阶段" if stage.get("index") == stage_index else ""
            out.append(f"- **{stage.get('name') or '—'}**{mark}")
            if stage.get("content"):
                out.append(f"  - {stage['content']}")
        out.append("")

    def _render_refines(title: str, groups: List[Dict[str, Any]]) -> None:
        if not groups:
            return
        out.extend([f"#### {title}", ""])
        for group in groups:
            out.append(f"- 原句：{group.get('oriFragment') or '—'}")
            for sug in group.get("suggestions") or []:
                out.append(f"  - **{sug.get('name') or '润色'}**：{sug.get('refine') or '—'}")
                if sug.get("comment"):
                    out.append(f"    - 说明：{sug['comment']}")
        out.append("")

    _render_refines("结构润色", polish.get("structure") or [])
    _render_refines("语言润色", polish.get("language") or [])
    if not stages and not polish.get("structure") and not polish.get("language"):
        out += ["> 平台未返回单句润色数据。", ""]

    # 全文润色
    full = (tabs.get("full_polish") or {}).get("text") or ""
    if full:
        out += ["### 全文润色", ""]
        out += _md_paragraphs(full)

    return out
