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
from .htmlmd import html_to_markdown
from .report import ReportClient, ReportError, ms_date
from . import report_patches as rp

SCORE_MODE_LABEL = {1: "我的得分率", 2: "我的正确率"}
HOMEWORK_REPORT_SCHEMA_VERSION = rp.REPORT_SCHEMA_VERSION
# 结构化 JSON 使用稳定英文枚举；中文展示仍由 Markdown/页面负责。
STRUCTURED_STATUS = {
    "正确": "correct",
    "错误": "wrong",
    "半对": "partial",
    "未交": "unsubmitted",
    "未批": "ungraded",
    "": "unknown",
}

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
                        viewer_cls = str((report.get("info") or {}).get("clazzId") or "")
                        report["composition_tabs"] = build_composition_tabs(
                            report["composition_analysis"], viewer_cls)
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
    report.update(build_homework_structured(report))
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

    # 逐题题目、作答（图片/文字）、参考答案与解析。旧版只渲染上面的答题统计表，
    # 导致智批作业的逐题扫描图、手阅作业的富文本题面/答案全部丢失。
    if _report_has_applied_patches(report) and report.get("questions"):
        lines += _render_effective_topic_sections(report, images)
    else:
        lines += _render_topic_sections(topics, images, has_answer_sheets=bool(sheets))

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

    # 补丁独立于原报告保存，导出时才合并。先合并再渲染/下载，保证试卷、答案、
    # 解析与补录图片都以 effective 为唯一内容源；原始平台字段保持不动。
    store = getattr(options, "patch_store", None)
    if store is None and getattr(options, "apply_patches", True):
        patches_root = getattr(options, "patches_dir", None)
        store = rp.PatchStore(patches_root) if patches_root is not None else rp.PatchStore()
    base_report = report
    old_questions = report.get("questions") or []
    if report.get("schema_version") != rp.REPORT_SCHEMA_VERSION or any(
        not isinstance(q, dict) or "original" not in q or "effective" not in q for q in old_questions
    ):
        # 兼容修复前落盘的旧报告：先由 raw topics 重建 v2，再合并补丁。
        base_report = dict(report)
        base_report.update(build_homework_structured(base_report))
    merged = rp.apply_report_patches(
        base_report,
        store=store,
        assets_dir=target / "paper.assets",
        assets_prefix="paper.assets",
    )

    md_text, images = render_homework_markdown(merged)
    target.mkdir(parents=True, exist_ok=True)

    downloaded: List[_Path] = []
    local_map: Dict[str, str] = {}
    failed: Dict[str, str] = {}
    all_urls = list(dict.fromkeys(
        [u for u in images if str(u).startswith(("http://", "https://"))]
        + [u for u in fmt.collect_payload_image_urls(merged) if str(u).startswith(("http://", "https://"))]
    ))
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
            merged = rp.mark_unavailable_images(merged, failed)
            md_text = fmt.replace_failed_images(md_text, failed)

    payload = fmt.localize_urls(merged, local_map) if local_map else merged
    if isinstance(payload, dict):
        payload = dict(payload)
        # questions 中已保存 original/effective/provenance；本地化只替换链接，
        # 不再重建结构（重建会丢掉补丁来源与 effective）。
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


def _grade_excellent_essay(
    analysis: Optional[Dict[str, Any]], viewer_class_id: str = ""
) -> Dict[str, Any]:
    """取「年级优秀作文」展板展示的那一篇（优先年级范文，其次优秀学生作文）。

    H5 的 ``excellentEssaySource`` 只取两个列表各自第一条；这里做同样的优先选择，
    但跳过 OCR 为空的占位项。返回空字典表示平台没有可展示的范文。
    """
    pool = (analysis or {}).get("reportExcellentStudentIds") or {}
    if isinstance(pool, str):
        try:
            pool = json.loads(pool)
        except ValueError:
            return {}
    if not isinstance(pool, dict):
        return {}
    for key in ("studentExcellentInfoList", "studentScoreInfoList"):
        for cand in pool.get(key) or []:
            if not isinstance(cand, dict):
                continue
            content = str(cand.get("ocr") or "").strip()
            if not content:
                continue
            class_id = str(cand.get("classId") or "").strip()
            viewer = str(viewer_class_id or "").strip()
            return {
                "label": "年级优秀作文",
                "content": content,
                "student_name": str(cand.get("studentName") or "").strip(),
                "class_name": str(cand.get("className") or "").strip(),
                "class_id": class_id,
                "is_current_class": bool(class_id and viewer and class_id == viewer),
                "score": cand.get("score"),
                "images": _split_urls(cand.get("answerImageUrl")),
            }
    return {}


def build_composition_tabs(
    analysis: Optional[Dict[str, Any]], viewer_class_id: str = ""
) -> Dict[str, Any]:
    """把 ``getPpytReport`` 的响应按手机「报告详情」的四个页签拆成结构化字典。

    字段 → 页签（英语写作，真实样本验证）：

    - 个性点评 ← ``writingAnalysisStu.contentAnalysisDTO``（内容 / 词汇语法 / 篇章结构 / 卷面）
    - 作文原文 ← ``imageAnswerToOCR`` + ``imageAnswer`` + ``wordsSentences``（好词 / 好句）；
      「年级优秀作文」来自 ``reportExcellentStudentIds``（与作文原文是同一响应里的两块数据）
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
        "grade_excellent_essay": _grade_excellent_essay(analysis, viewer_class_id),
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


_IMAGE_EXTS = {"jpg", "jpeg", "png", "gif", "webp", "bmp", "jfif"}
_HTML_TAG = re.compile(r"</?[A-Za-z][^>]*>")
# 纯文本答案里的公式特征：LaTeX 命令、下标/上标（CH_{3}Cl、v_0）等。
# 已包在 $…$ 里的内容不再重复包裹；普通英文下划线（如 ____ 填空）不会命中。
_MATH_SIGNAL = re.compile(
    r"\\[A-Za-z]+|\\[,;!%{}$#&_]|(?<!\\)[_^](?:\{|[A-Za-z0-9+\-])"
)


def _unique_urls(urls: List[str]) -> List[str]:
    return list(dict.fromkeys(u for u in urls if u))


def _add_image_refs(images: List[str], urls: List[str]) -> None:
    for url in _unique_urls(urls):
        if url not in images:
            images.append(url)


def _clean_markdown(text: Any) -> str:
    """清掉 HTML 转换结果里的 NBSP、行尾空白与连续空行，保留段落/公式分隔。"""
    raw = str(text or "").replace("\xa0", " ").replace("\r\n", "\n").replace("\r", "\n")
    lines: List[str] = []
    blank = False
    for line in raw.split("\n"):
        if not line.strip():
            if lines and not blank:
                lines.append("")
                blank = True
            continue
        lines.append(line.strip())
        blank = False
    while lines and not lines[-1]:
        lines.pop()
    return "\n".join(lines)


def _rich_markdown(value: Any, images: List[str]) -> str:
    """题面/答案/解析的富文本（含 Wiris 公式图）→ Markdown，并收集其中普通图片。"""
    if value in (None, "", [], {}):
        return ""
    found: List[str] = []
    text = html_to_markdown(str(value), collect_images=found)
    _add_image_refs(images, found)
    return _clean_markdown(text)


def _plain_answer_markdown(text: str) -> str:
    text = html_lib.unescape(text or "").replace("\xa0", " ").strip()
    if not text:
        return ""
    if "$" not in text and _MATH_SIGNAL.search(text):
        packed: List[str] = []
        for line in text.splitlines():
            line = line.strip()
            if not line:
                continue
            packed.append(line if "$" in line else f"${line}$")
        return "\n\n".join(packed)
    return _clean_markdown(text)


def _format_answer_value(value: Any, images: List[str]) -> str:
    if value is None:
        return ""
    if isinstance(value, dict):
        return _format_answer_value(value.get("value"), images) if "value" in value else ""
    if isinstance(value, list):
        parts = [_format_answer_value(v, images) for v in value]
        return "\n\n".join(p for p in parts if p)
    text = str(value).strip()
    if not text or text.lower() in ("null", "none"):
        return ""
    if _HTML_TAG.search(text) or text.startswith("<"):
        return _rich_markdown(text, images)
    return _plain_answer_markdown(text)


def _answer_to_markdown(raw: Any, images: List[str]) -> str:
    """逐题答案统一成 Markdown。

    平台同时存在三种真实形态：JSON 字符串/列表（智批，value 可以是纯文本、原始 LaTeX
    或含 ``<img data-latex>`` / ``<br/>`` 的 HTML 片段），以及手阅富文本的 HTML 字符串。
    """
    if raw is None:
        return ""
    if isinstance(raw, str):
        text = raw.strip()
        if not text:
            return ""
        if text[0] in "[{":
            try:
                parsed = json.loads(text)
            except ValueError:
                parsed = None
            if isinstance(parsed, (list, dict)):
                return _answer_to_markdown(parsed, images)
        return _format_answer_value(text, images)
    if isinstance(raw, list):
        parts = [_format_answer_value(v, images) for v in raw]
        return "\n\n".join(p for p in parts if p)
    if isinstance(raw, dict):
        if "value" in raw:
            return _format_answer_value(raw.get("value"), images)
        return ""
    return _format_answer_value(raw, images)


def _ref_entries(value: Any) -> List[Any]:
    if isinstance(value, list):
        return value
    if isinstance(value, str):
        text = value.strip()
        if not text:
            return []
        if text.startswith("["):
            try:
                parsed = json.loads(text)
            except ValueError:
                parsed = None
            if isinstance(parsed, list):
                return parsed
        return [text]
    return []


def _entry_url(entry: Any) -> str:
    if isinstance(entry, str):
        return entry.strip()
    if isinstance(entry, dict):
        for key in ("path", "url", "imgUrl", "imageUrl"):
            value = str(entry.get(key) or "").strip()
            if value:
                return value
    return ""


def _attachment_urls(topic: Dict[str, Any]) -> List[str]:
    """``attachments``：学生手写作答的扫描裁图（远端为 scanPicture）。"""
    out: List[str] = []
    for entry in _ref_entries(topic.get("attachments")):
        if isinstance(entry, dict):
            # 真实响应里的 extensionName 可能是 "jpg?x-oss-process=image/crop,..."。
            # 只看问号/井号前的扩展名，否则会把所有扫描裁图误当非图片丢掉。
            ext = str(entry.get("extensionName") or "").strip().lower().lstrip(".")
            ext = ext.split("?", 1)[0].split("#", 1)[0]
            if ext and ext not in _IMAGE_EXTS:
                continue
        url = _entry_url(entry)
        if url:
            out.append(url)
    return _unique_urls(out)


def _template_urls(topic: Dict[str, Any]) -> List[str]:
    """``topicDTO.topicImageList``：平台标注过的原题/答案整图或裁图。"""
    dto = topic.get("topicDTO") or {}
    return _unique_urls([u for u in (_entry_url(e) for e in _ref_entries(dto.get("topicImageList"))) if u])


def _group_topics_for_render(topics: List[Dict[str, Any]]) -> List[List[Dict[str, Any]]]:
    """富文本作业按 topicDTO.topicId 合并小问；智批一项一题（topicId 各不相同）。"""
    groups: List[List[Dict[str, Any]]] = []
    positions: Dict[str, int] = {}
    for topic in topics:
        dto = topic.get("topicDTO") or {}
        key = str(dto.get("topicId") or "").strip()
        if key and key in positions:
            groups[positions[key]].append(topic)
        else:
            if key:
                positions[key] = len(groups)
            groups.append([topic])
    return groups


def _topic_number(topic: Dict[str, Any]) -> str:
    return str(topic.get("topicNo") or topic.get("topicNumber") or "").strip()


def _collect_group_urls(members: List[Dict[str, Any]], getter: Any) -> List[str]:
    return _unique_urls([u for member in members for u in getter(member)])


def _detect_page_groups(groups: List[List[Dict[str, Any]]]) -> List[int]:
    """识别「很多小问共用同一页扫描图」的整页卷题组（返回组下标）。

    物理一道大题 3–4 个小问共用一张裁图很常见，不能误当整页；因此要求题组
    至少有 6 个小问，且学生作答页或平台标注页确实发生跨小问复用。
    """
    page_groups: List[int] = []
    for index, members in enumerate(groups):
        if len(members) < 6:
            continue
        original_refs = [u for member in members for u in _attachment_urls(member)]
        template_refs = [u for member in members for u in _template_urls(member)]
        if (original_refs and len(original_refs) > len(set(original_refs))) or (
            template_refs and len(template_refs) > len(set(template_refs))
        ):
            page_groups.append(index)
    return page_groups


def _markdown_to_text(markdown: str) -> str:
    """把渲染用 Markdown 转成便于检索/统计的纯文本（保留公式记号）。"""
    text = str(markdown or "")
    text = re.sub(r"!\[[^\]]*\]\([^)]*\)", "", text)
    text = re.sub(r"\[([^\]]+)\]\([^)]*\)", r"\1", text)
    text = re.sub(r"<br\s*/?>", "\n", text, flags=re.I)
    text = _HTML_TAG.sub("", text)
    text = re.sub(r"(?m)^\s{0,3}#{1,6}\s+", "", text)
    text = re.sub(r"(?m)^\s{0,3}\s*>\s?", "", text)
    text = re.sub(r"(?m)^\s*[-*+]\s+", "", text)
    text = re.sub(r"\*\*(.*?)\*\*", r"\1", text, flags=re.S)
    text = re.sub(r"__(.*?)__", r"\1", text, flags=re.S)
    text = re.sub(r"`([^`]+)`", r"\1", text)
    text = re.sub(r"[ \t]+\n", "\n", text)
    return re.sub(r"\n{3,}", "\n\n", text).strip()


def _structured_content(
    markdown: str, images: Optional[List[str]] = None, text: Optional[str] = None
) -> Dict[str, Any]:
    md = str(markdown or "").strip()
    return {
        "text": _markdown_to_text(md) if text is None else str(text),
        "markdown": md,
        "images": _unique_urls(list(images or [])),
    }


def _as_number(value: Any) -> Optional[float]:
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _as_bool(value: Any) -> bool:
    if isinstance(value, bool):
        return value
    return str(value or "").strip().lower() in ("true", "1", "yes", "y")


def _structured_question(
    topic: Dict[str, Any], index: int, group_index: int, group_size: int
) -> Dict[str, Any]:
    dto = topic.get("topicDTO") or {}
    knowledge = [str(k).strip() for k in (dto.get("knowledgeNameList") or []) if str(k).strip()]
    knowledge = list(dict.fromkeys(knowledge))

    question_images: List[str] = []
    question_md = _rich_markdown(dto.get("topicContent"), question_images)
    _add_image_refs(question_images, _template_urls(topic))
    is_rich = bool(question_md)

    answer_images: List[str] = []
    topic_answer = dto.get("topicAnswer")
    if is_rich and isinstance(topic_answer, str) and topic_answer.strip():
        answer_md = _rich_markdown(topic_answer, answer_images)
    else:
        answer_md = _answer_to_markdown(dto.get("answer"), answer_images)

    analysis_images: List[str] = []
    analysis_md = _rich_markdown(dto.get("topicAnalysis"), analysis_images)

    raw_mine = topic.get("myAnswer")
    mine = str(raw_mine if raw_mine is not None else "").strip()
    if mine.lower() in ("null", "none"):
        mine = ""

    raw_id = topic.get("questionId")
    status_label = state_of(topic)
    meta = {
        "index": index,
        "number": _topic_number(topic),
        "question_id": str(raw_id) if raw_id not in (None, "") else "",
        "topic_id": str(dto.get("topicId") or "").strip(),
        "group_index": group_index,
        "group_size": group_size,
        "question_type": str(dto.get("categoryName") or "").strip(),
        "is_objective": _as_bool(topic.get("isObjective")),
        "status": STRUCTURED_STATUS.get(status_label, "unknown"),
        "status_label": status_label,
        "score": {
            "student": _as_number(topic.get("studentScore")),
            "standard": _as_number(topic.get("standardScore")),
        },
    }
    original_fields = {
        "question": _structured_content(question_md, question_images),
        "my_answer": _structured_content(mine, _attachment_urls(topic), text=mine),
        "reference_answer": _structured_content(answer_md, answer_images),
        "analysis": _structured_content(analysis_md, analysis_images),
        "knowledge_points": knowledge,
    }
    # 智批报告只有带红笔/批注的扫描裁图，没有独立可读题干；这类图保留在
    # original.question.images 里，但平台完整性记 missing，补缺补丁才能生效。
    marked_only = () if is_rich else ("question",)
    return rp.make_question_v2(meta, original_fields, marked_only_fields=marked_only)


def _field_urls(value: Any) -> List[str]:
    return _unique_urls([u for u in (_entry_url(entry) for entry in _ref_entries(value)) if u])


def build_homework_structured(report: Dict[str, Any]) -> Dict[str, Any]:
    """生成可机读的作业正文（``report.json`` 顶层 ``questions`` / ``original_papers``）。

    与 ``markdown`` 的展示规则同源，但不依赖 Markdown 文本：

    - ``questions``：每个原始 topic 一条自包含记录（同一阅读材料/物理大题的小问各保留
      自己的题号、作答、状态、得分和图片；共同题面/参考答案按小问重复，方便下游逐题读取）。
      每条含 ``question``（题目）、``my_answer``（学生作答）、``reference_answer``
      （参考答案）、``analysis``（解析）四个内容对象，各含 ``text``（纯文本）、
      ``markdown``（保留公式/排版的渲染文本）和 ``images``（图片路径/URL 列表）；
      另含题号、题型、知识点、状态与分值。``status`` 为英文枚举（correct/wrong/partial/
      unsubmitted/ungraded/unknown），``status_label`` 为平台中文文案。空字段仍保留统一结构。
    - ``original_papers``：``answer_sheets`` 为答题卡原卷（detail.answerSheetImageList）；
      ``student_answer_pages`` 为从智批作答附件识别出的整页作答原卷；
      ``marked_answer_pages`` 为平台标注答案的整页原卷。非整页的裁切题目图/作答图保留在
      对应小题的 ``question.images`` / ``my_answer.images`` 中。
    - ``schema_version``：本结构版本，当前为 1。

    纯函数，不修改传入的 report；在 build 时写入，export 时按本地化后的数据重建。
    """
    topics = list(report.get("topics") or [])
    groups = _group_topics_for_render(topics)
    questions: List[Dict[str, Any]] = []
    index = 0
    for group_index, members in enumerate(groups, start=1):
        for topic in members:
            index += 1
            questions.append(_structured_question(topic, index, group_index, len(members)))

    page_groups = _detect_page_groups(groups)
    student_pages = _unique_urls(
        [u for i in page_groups for u in _collect_group_urls(groups[i], _attachment_urls)]
    )
    marked_pages = _unique_urls(
        [u for i in page_groups for u in _collect_group_urls(groups[i], _template_urls)]
    )
    detail = report.get("detail") or {}
    item = report.get("homework") or {}
    return {
        "schema_version": HOMEWORK_REPORT_SCHEMA_VERSION,
        "report_source": "homework",
        "report_id": str(
            report.get("report_id")
            or item.get("homeworkId")
            or (report.get("info") or {}).get("hwId")
            or detail.get("hwId")
            or ""
        ),
        "questions": questions,
        "original_papers": {
            "answer_sheets": _field_urls(detail.get("answerSheetImageList")),
            "student_answer_pages": student_pages,
            "marked_answer_pages": marked_pages,
        },
    }


def _report_has_applied_patches(report: Dict[str, Any]) -> bool:
    """只有真正生效的补丁才切到 effective 渲染；未改动报告沿用原排版。"""
    for q in report.get("questions") or []:
        if not isinstance(q, dict):
            continue
        for field in rp.FIELDS:
            prov = (q.get("provenance") or {}).get(field) or {}
            if prov.get("origin") == "patch":
                return True
    return False


def _effective_images_md(label: str, urls: List[str], existing_md: str, images: List[str]) -> List[str]:
    """追加尚未嵌在 Markdown 中的题图；已落盘的补丁图用相对路径，不再算远程下载源。"""
    out: List[str] = []
    for index, url in enumerate(_unique_urls([str(u) for u in urls if str(u).strip()]), start=1):
        if url in existing_md:
            continue
        alt = label if len(urls) == 1 else f"{label}{index}"
        out.append(f"![{alt}]({url})")
        if url.startswith(("http://", "https://")) and url not in images:
            images.append(url)
    return out


def _render_effective_topic_sections(report: Dict[str, Any], images: List[str]) -> List[str]:
    """按 questions[].effective 渲染；补丁生效的字段标注来源，Word/PDF 与 Markdown 同源。"""
    lines: List[str] = []
    papers = report.get("original_papers") or {}
    whole_pages = [
        ("student_answer_pages", "## 作答原卷（学生作答扫描）", "学生作答原卷第"),
        ("marked_answer_pages", "## 答案原卷（平台标注）", "平台标注原卷第"),
    ]
    for key, heading, alt in whole_pages:
        urls = _unique_urls([str(u) for u in (papers.get(key) or []) if str(u).strip()])
        if not urls:
            continue
        lines += [heading, ""]
        for index, url in enumerate(urls, start=1):
            lines += [f"![{alt}{index}页]({url})", ""]
            if url.startswith(("http://", "https://")) and url not in images:
                images.append(url)

    for q in report.get("questions") or []:
        if not isinstance(q, dict):
            continue
        effective = q.get("effective") or {}
        states = (q.get("completeness") or {}).get("effective") or {}
        provenance = q.get("provenance") or {}
        number = str(q.get("number") or q.get("index") or "").strip()
        qtype = str(q.get("question_type") or "").strip()
        title = f"### 第 {q.get('index')} 题 · 题号 {number}"
        if qtype:
            title += f" · {qtype}"
        lines += [title, ""]

        status_bits: List[str] = []
        status_label = str(q.get("status_label") or "").strip()
        if status_label:
            status_bits.append(f"状态：{status_label}")
        score = q.get("score") or {}
        if score.get("student") is not None or score.get("standard") is not None:
            def _show(v: Any) -> str:
                if isinstance(v, float) and v.is_integer():
                    return str(int(v))
                return "—" if v is None else str(v)
            status_bits.append(f"得分：{_show(score.get('student'))} / {_show(score.get('standard'))}")
        if status_bits:
            lines += ["　｜　".join(status_bits), ""]

        for field, label in (("question", "题目"), ("my_answer", "我的作答"),
                             ("reference_answer", "参考答案"), ("analysis", "解析")):
            value = effective.get(field) or {}
            state = states.get(field, "missing")
            prov = provenance.get(field) or {}
            tag = rp.provenance_label(prov)
            markdown = str(value.get("markdown") or "").strip()
            text = str(value.get("text") or "").strip()
            urls = [str(u) for u in (value.get("images") or []) if str(u).strip()]
            display_label = label
            if field == "question" and state == "missing" and prov.get("origin") != "patch" and urls:
                display_label = "题目原图（平台标注，非独立清晰题干）"
            shown_label = f"{display_label}（{tag}）" if tag else display_label
            body = markdown or text
            if state == "complete" or (tag and (body or urls)):
                lines += [f"**{shown_label}**", ""]
                if body:
                    lines += [body, ""]
                for img in _effective_images_md(label, urls, markdown, images):
                    lines += [img, ""]
            elif state == "default_only" and body:
                lines += [f"**{shown_label}**", "", body, ""]
            elif state == "unavailable":
                # 下载失败的平台图片已由导出流程替换为说明标记；这里不能重新
                # 输出失效链接，也不能把它误报成平台缺漏去诱导补录。
                lines += [f"**{shown_label}**：图片下载失败，暂不可用，请查看 imageFailures。", ""]
            elif field == "question" and urls:
                # 平台只提供标注答卷图：保留展示但不冒充清晰题干，也不参与补缺判定。
                lines += [f"**{shown_label}**", ""]
                for img in _effective_images_md("题目原图", urls, markdown, images):
                    lines += [img, ""]
            elif field != "knowledge_points":
                lines += [f"**{shown_label}**：平台未提供（可用补丁补录）", ""]

        kps = rp._normalize_kp_items(effective.get("knowledge_points"))
        prov = provenance.get("knowledge_points") or {}
        tag = rp.provenance_label(prov)
        if kps:
            names = "、".join(str(k.get("name") or "") for k in kps if k.get("name"))
            lines += [f"**知识点**{'（' + tag + '）' if tag else ''}：{names}", ""]
        elif tag:
            lines += [f"**知识点（{tag}）**：未填写", ""]
    return lines


def _render_topic_sections(
    topics: List[Dict[str, Any]], images: List[str], has_answer_sheets: bool = False
) -> List[str]:
    """逐题渲染「题目 + 我的作答（含扫描图） + 参考答案 + 解析 + 知识点」。

    智批作业的逐题数据是图片+JSON答案：``attachments`` 是学生作答扫描，
    ``topicDTO.topicImageList`` 是平台标注图。英语反馈卷等整页上传的作业，多个小问
    共用同一页扫描图，同页只展示一次；同一道大题下的小问各有自己的作答与参考答案，
    也必须逐条保留。物理/化学的多小问裁图虽然也可能共用 URL，但并不是整页原卷，
    不能因此把其它题目的逐题裁图全部收进顶部图册。

    手阅作业是富文本，按 topicId 合并同题材料后渲染一次。
    """
    if not topics:
        return []

    groups = _group_topics_for_render(topics)
    _group_refs = _collect_group_urls

    # 只有「很多小问共用同一张扫描图」才像整页卷（如英语反馈卷一页 50+ 个空）。
    # 物理一道大题 3–4 个小问共用一张裁图很常见，不能误当成整页。这样的整页图
    # 才放到顶部图册；其余图片一律跟随所在题目组展示并去重。
    page_groups = _detect_page_groups(groups)

    original_pages = _unique_urls(
        [u for i in page_groups for u in _group_refs(groups[i], _attachment_urls)]
    )
    template_pages = _unique_urls(
        [u for i in page_groups for u in _group_refs(groups[i], _template_urls)]
    )

    out: List[str] = []
    shown_refs: set = set()
    # 整页扫描：作答原卷（若顶层 answerSheetImageList 已提供则不重复）与平台标注原卷。
    if original_pages and not has_answer_sheets:
        out += ["## 作答原卷", "",
                "> 英语反馈卷等整页上传的作业：以下为作答原页，按页去重。", ""]
        for index, url in enumerate(original_pages, start=1):
            out += [f"![作答原卷第{index}页]({url})", ""]
        _add_image_refs(images, original_pages)
        shown_refs.update(original_pages)
    if template_pages:
        out += ["## 答案原卷（平台标注图）", "",
                "> 以下为平台标注答案的整页扫描图；同一页被多个小问共用，已按页去重。", ""]
        for index, url in enumerate(template_pages, start=1):
            out += [f"![答案原卷第{index}页]({url})", ""]
        _add_image_refs(images, template_pages)
        shown_refs.update(template_pages)

    out += ["## 题目与答案解析", ""]

    for group_index, members in enumerate(groups, start=1):
        first = members[0]
        dto = first.get("topicDTO") or {}
        numbers = [_topic_number(t) for t in members]
        numbers = [n for n in numbers if n]
        category = str(dto.get("categoryName") or "").strip()
        if len(members) > 1:
            heading = f"### 第 {group_index} 组"
            if numbers:
                heading += f" · 题号 {numbers[0]}–{numbers[-1]}（{len(members)} 小题）"
        else:
            heading = f"### 第 {group_index} 题"
            if numbers:
                heading += f" · 题号 {numbers[0]}"
        if category:
            heading += f" · {category}"
        out += [heading, ""]

        content_md = _rich_markdown(dto.get("topicContent"), images)
        is_rich = bool(content_md)
        if is_rich:
            out += ["**题目**", "", content_md, ""]
            topic_answer = dto.get("topicAnswer")
            if isinstance(topic_answer, str) and topic_answer.strip():
                answer_md = _rich_markdown(topic_answer, images)
            else:
                answer_md = _answer_to_markdown(dto.get("answer"), images)
            if answer_md:
                out += ["**参考答案**", "", answer_md, ""]
            analysis_md = _rich_markdown(dto.get("topicAnalysis"), images)
            if analysis_md:
                out += ["**题目解析**", "", analysis_md, ""]
            knowledge = [str(k).strip() for k in (dto.get("knowledgeNameList") or []) if str(k).strip()]
            knowledge = list(dict.fromkeys(knowledge))
            if knowledge:
                out += [f"**知识点**：{'、'.join(knowledge)}", ""]
            continue

        # 智批作业：图片只是题目/作答的一部分，答案文字仍来自 topicDTO.answer。
        # 同一组的小问共用扫描图，组内按 URL 去重；已在顶部图册展示的页不重复。
        template_refs = [u for u in _group_refs(members, _template_urls) if u not in shown_refs]
        if template_refs:
            out += ["**题目原图（平台标注）**", ""]
            for index, url in enumerate(template_refs, start=1):
                alt = f"第{numbers[0] if numbers else group_index}题题目原图"
                if len(template_refs) > 1:
                    alt += f"（{index}）"
                out += [f"![{alt}]({url})", ""]
            _add_image_refs(images, template_refs)
        original_refs = [u for u in _group_refs(members, _attachment_urls) if u not in shown_refs]
        # 已有顶层作答原卷时，不把同一批扫描件再按题贴一遍。
        if has_answer_sheets and group_index - 1 in page_groups:
            original_refs = []
        if original_refs:
            out += ["**我的作答原图**", ""]
            for index, url in enumerate(original_refs, start=1):
                alt = f"第{numbers[0] if numbers else group_index}题作答原图"
                if len(original_refs) > 1:
                    alt += f"（{index}）"
                out += [f"![{alt}]({url})", ""]
            _add_image_refs(images, original_refs)

        def _mine(topic: Dict[str, Any]) -> str:
            raw = topic.get("myAnswer")
            text = str(raw if raw is not None else "").strip()
            if text.lower() in ("null", "none"):
                return ""
            return text

        if len(members) == 1:
            my_answer = _mine(first)
            out += [f"**我的答案**：{my_answer or '未作答'}", ""]
            state = state_of(first)
            if state:
                out += [f"**状态**：{state}", ""]
            reference_md = _answer_to_markdown(dto.get("answer"), images)
            if reference_md:
                out += ["**参考答案**", "", reference_md, ""]
            continue

        # 多个小问共用一组图：每个小问的作答和状态都不能丢。英语一卷几十个空，
        # 每个空的正确答案各不相同，必须全部列出；物理同一道大题的参考答案在
        # 每个小问记录里是重复的一份，只展示一次即可。
        references = [
            _answer_to_markdown((member.get("topicDTO") or {}).get("answer"), images)
            for member in members
        ]
        same_reference = all(ref == references[0] for ref in references)
        out += ["**各小题作答**" if same_reference else "**各小题作答与参考答案**", ""]
        for member, reference in zip(members, references):
            number = _topic_number(member) or "—"
            mine = re.sub(r"\s+", " ", _mine(member)).strip() or "未作答"
            line = f"- **{number}**　我的答案：{mine}"
            state = state_of(member)
            if state:
                line += f"　｜　状态：{state}"
            if not same_reference and reference:
                compact_ref = re.sub(r"\s+", " ", reference).strip()
                line += f"　｜　参考答案：{compact_ref}"
            out.append(line)
        out.append("")
        if same_reference and references[0]:
            out += ["**参考答案**", "", references[0], ""]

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
    viewer_cls = str((report.get("info") or {}).get("clazzId") or "")
    tabs = report.get("composition_tabs") or build_composition_tabs(analysis, viewer_cls)
    original = tabs.get("original") or {}
    # 兼容修复前保存的报告：composition_tabs 里还没有优秀作文字段，但原始响应仍在。
    if not original.get("grade_excellent_essay"):
        excellent = _grade_excellent_essay(analysis, viewer_cls)
        if excellent:
            tabs = dict(tabs)
            original = dict(original)
            original["grade_excellent_essay"] = excellent
            tabs["original"] = original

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

    excellent = original.get("grade_excellent_essay") or {}
    if isinstance(excellent, str):
        excellent = {"content": excellent}
    essay_text = str(excellent.get("content") or excellent.get("ocr") or "").strip()
    if essay_text:
        out += ["#### 年级优秀作文", ""]
        out += _md_paragraphs(essay_text)
        name = str(excellent.get("student_name") or "").strip()
        class_name = str(excellent.get("class_name") or "").strip()
        prefix = "" if excellent.get("is_current_class") else class_name
        author = f"{prefix}{name}".strip()
        if author:
            out += [f"——（{author}）", ""]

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
